"""Appendix A.5 call: the LLM chooses and explains inside the computed budget.

The deterministic core (:mod:`app.ext.planner.selection`) already produced every
slot with its minutes, strand and candidate activities. This module hands those
slots to the canonical ``content/prompts/planner.txt`` prompt through
``llm_router.structured`` and validates the answer with three rules:

1. every ``slot_id`` must belong to the draft and appear at most once;
2. ``option_id`` must be one of the options the core built for that slot — the
   LLM cannot invent an activity, change its minutes or move it to another strand;
3. the Portuguese ``why_pt`` is bounded by the ``activity.why_pt`` contract
   (10–400 characters) and must not be generic praise (P8/anti-sycophancy).

Anything that fails is dropped slot by slot; when no slot survives — or the
provider fails — the caller keeps the deterministic plan. A failed LLM call never
fails the day and never costs the learner a fake item.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from app.ext.insights.llm import default_router, message
from app.ext.planner.config import PLANNER_PROFILE, planner_prompt
from app.ext.planner.contracts import PlanDraft, PlanItem
from app.ext.planner.selection import TITLE_LIMIT, WHY_LIMIT, pick

logger = logging.getLogger(__name__)

#: Structured-output schema name (OpenRouter structured output).
SCHEMA_NAME = "daily_plan_selection"

#: Shortest accepted "why" — a one-sentence justification, not a word.
MIN_WHY = 15

#: Words the planner must never use (generic praise, ROADMAP P8 / T3.1 guard).
PRAISE_MARKERS: tuple[str, ...] = (
    "excelente",
    "parabéns",
    "ótimo trabalho",
    "muito bem",
    "arrasou",
    "perfeito",
)

#: Weekday names used in the prompt payload (PT).
WEEKDAY_PT: tuple[str, ...] = (
    "segunda-feira",
    "terça-feira",
    "quarta-feira",
    "quinta-feira",
    "sexta-feira",
    "sábado",
    "domingo",
)

#: Instruction appended after the canonical prompt; it only restates the schema.
INSTRUCTION = (
    "Select exactly one option per slot of the payload below and answer with the JSON "
    "object only. `slot_id` and `option_id` must be copied verbatim from the payload. "
    "The `why_pt` is one Portuguese sentence that links the item to its source error, "
    "pending activity, due card, word bank or the human-friction calendar — no generic "
    "praise. Never change minutes, activity type or strand: those are fixed by the code."
)


@dataclass(frozen=True, slots=True)
class Choice:
    """One validated choice of the LLM for one slot."""

    option_id: str
    why_pt: str | None = None


@dataclass(frozen=True, slots=True)
class Selection:
    """The validated LLM answer, ready to be applied over the draft."""

    choices: dict[str, Choice]
    model: str
    prompt_sha256: str
    attempts: int = 1
    usage: Any | None = None


def selection_schema() -> dict[str, Any]:
    """JSON Schema of the Appendix A.5 answer (structured output)."""
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["items"],
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["slot_id", "option_id"],
                    "properties": {
                        "slot_id": {"type": "string", "minLength": 1, "maxLength": 64},
                        "option_id": {"type": "string", "minLength": 1, "maxLength": 120},
                        "why_pt": {"type": "string", "minLength": 10, "maxLength": 400},
                    },
                },
            }
        },
    }


def _prompt_payload(draft: PlanDraft) -> dict[str, Any]:
    """The user turn: budget, protocol state and the candidate options."""
    return {
        "day": draft.day.isoformat(),
        "weekday_pt": WEEKDAY_PT[draft.day.weekday()],
        "minutes": draft.minutes,
        "tolerance_pp": draft.tolerance_pp,
        "human_friction_day": draft.human_day,
        "slots": [
            {
                "slot_id": slot.slot_id,
                "strand": slot.strand,
                "minutes": slot.minutes,
                "options": [
                    {
                        "option_id": option.option_id,
                        "activity": option.activity,
                        "title": option.title,
                        "why_pt": option.why_pt,
                        "source": option.source.model_dump(mode="json"),
                    }
                    for option in slot.options
                ],
            }
            for slot in draft.slots
        ],
    }


def build_messages(draft: PlanDraft, *, prompt: str | None = None) -> list[Any]:
    """Canonical A.5 system prompt plus the budgeted slots as the user turn."""
    system = planner_prompt() if prompt is None else prompt
    if not system.strip():
        raise ValueError("the planner prompt is empty")
    payload = _prompt_payload(draft)
    content = f"{INSTRUCTION}\n\nPAYLOAD (JSON):\n{json.dumps(payload, ensure_ascii=False)}"
    return [message("system", system), message("user", content)]


def prompt_fingerprint(messages: Sequence[Any]) -> str:
    """SHA-256 of the system prompt (traceability of the A.5 revision used)."""
    system = str(getattr(messages[0], "content", "")) if messages else ""
    return hashlib.sha256(system.encode("utf-8")).hexdigest()


def _clean_why(value: Any) -> str | None:
    """Normalise and validate the Portuguese "why"; ``None`` means "keep the default"."""
    if not isinstance(value, str):
        return None
    clean = " ".join(value.split())
    if not MIN_WHY <= len(clean) <= WHY_LIMIT:
        return None
    lowered = clean.lower()
    if any(marker in lowered for marker in PRAISE_MARKERS):
        return None
    return clean


def parse_choices(draft: PlanDraft, data: Any) -> dict[str, Choice]:
    """Keep only the choices that belong to a slot and name one of its options."""
    if not isinstance(data, dict):
        return {}
    raw_items = data.get("items")
    if not isinstance(raw_items, list):
        return {}
    choices: dict[str, Choice] = {}
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        slot_id = str(raw.get("slot_id") or "")
        option_id = str(raw.get("option_id") or "")
        if not slot_id or not option_id or slot_id in choices:
            continue
        allowed = {option.option_id for option in draft.options(slot_id)}
        if option_id not in allowed:
            logger.debug("planner: ignoring option %r unknown to slot %r", option_id, slot_id)
            continue
        choices[slot_id] = Choice(option_id=option_id, why_pt=_clean_why(raw.get("why_pt")))
    return choices


async def _record_usage(usage: Any, *, draft: PlanDraft, prompt_sha256: str, session: Any) -> None:
    """Write the ``ep.provider_usage`` rows of the call (T2.3), best effort."""
    if session is None:
        return
    try:
        from app.ext.telemetry.usage import usage_from_completion

        await usage_from_completion(
            usage,
            profile=PLANNER_PROFILE,
            meta={"day": draft.day.isoformat(), "prompt_sha256": prompt_sha256},
            session=session,
        )
    except Exception:  # noqa: BLE001 - telemetry never breaks planning
        logger.warning("could not record the planner usage row", exc_info=True)


async def choose(
    draft: PlanDraft,
    *,
    router: Any | None = None,
    session: Any = None,
    prompt: str | None = None,
) -> Selection | None:
    """Ask A.5 to choose/explain; ``None`` when the answer cannot be used."""
    try:
        messages = build_messages(draft, prompt=prompt)
        fingerprint = prompt_fingerprint(messages)
        result = await (router or default_router()).structured(
            PLANNER_PROFILE,
            messages,
            selection_schema(),
            schema_name=SCHEMA_NAME,
            session_id=f"planner:{draft.day.isoformat()}",
            max_retries=1,
        )
    except Exception as error:  # noqa: BLE001 - the deterministic plan is the fallback
        logger.warning("planner: the %s call failed (%s); using the code-only plan", PLANNER_PROFILE, error)
        return None
    choices = parse_choices(draft, getattr(result, "data", None))
    usage = getattr(result, "usage", None)
    await _record_usage(usage, draft=draft, prompt_sha256=fingerprint, session=session)
    if not choices:
        logger.warning("planner: the A.5 answer selected none of the computed options")
        return None
    return Selection(
        choices=choices,
        model=str(getattr(usage, "model", "") or ""),
        prompt_sha256=fingerprint,
        attempts=int(getattr(result, "attempts", 1) or 1),
        usage=usage,
    )


def selected_items(draft: PlanDraft, selection: Selection | None) -> list[PlanItem]:
    """Turn the draft (plus the optional LLM choices) into persisted plan items."""
    items: list[PlanItem] = []
    for slot in draft.slots:
        choice = selection.choices.get(slot.slot_id) if selection is not None else None
        option = None
        if choice is not None:
            option = next(
                (item for item in slot.options if item.option_id == choice.option_id),
                None,
            )
        if option is None:
            option = pick(slot.options, _EMPTY_HISTORY)
        why = choice.why_pt if choice is not None and choice.why_pt else option.why_pt
        items.append(
            PlanItem(
                slot_id=slot.slot_id,
                strand=slot.strand,
                activity=option.activity,
                key=option.key,
                title=option.title[:TITLE_LIMIT],
                minutes=slot.minutes,
                why_pt=why[:WHY_LIMIT],
                source=option.source,
                error_node_id=option.error_node_id,
                activity_id=option.activity_id,
                topic=option.topic,
                mode=option.mode,
            )
        )
    return items


class _EmptyHistory:
    """History stub that repeats nothing (the draft already picked its default)."""

    def repeated_key(self, key: str) -> bool:  # noqa: ARG002 - protocol stub
        return False

    def repeated_type(self, activity: str) -> bool:  # noqa: ARG002 - protocol stub
        return False


_EMPTY_HISTORY = _EmptyHistory()


__all__ = [
    "Choice",
    "INSTRUCTION",
    "MIN_WHY",
    "PLANNER_PROFILE",
    "PRAISE_MARKERS",
    "SCHEMA_NAME",
    "Selection",
    "WEEKDAY_PT",
    "build_messages",
    "choose",
    "parse_choices",
    "prompt_fingerprint",
    "selected_items",
    "selection_schema",
]

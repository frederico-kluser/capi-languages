"""The 2–3 corrections between the first and the second delivery (ROADMAP T5.3).

Canonical decision (``content/protocols/four_three_two.yaml``, ``corrections``):

* between round 1 and round 2 only (``between_rounds: [1, 2]``);
* **2 or 3** corrections, never more — more becomes a lesson in the middle of the
  task and drops the fluency the third round is supposed to measure;
* always a **self-repair prompt**, never a silent recast (K1 §1 Feedback
  Corretivo Oral, P2 of the ROADMAP);
* every correction comes from the **verbatim** of round 1 (T4.2), never from the
  dialogue STT (P4): the model only *verbalises* what the literal transcript
  contains, and a quote that is not in that transcript is discarded here.

The model call goes through the same ``llm_router`` hop as the tutor
(:class:`voice_engine.llm.LLM`, T2.1) — the profile is injected by the caller, no
model id is hardcoded — and a provider failure returns no correction instead of
stopping the protocol: a missed feedback is better than a failed session.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from voice_engine.context import Message
from voice_engine.llm import LLM

logger = logging.getLogger(__name__)

#: At most 3 corrections between the rounds (canonical ``corrections.max``).
CORRECTION_MAX = 3

#: The target of the protocol: 2 or 3 corrections (canonical ``corrections.min``).
CORRECTION_TARGET = 2

#: A correction question is a short prompt, never an essay.
QUESTION_MAX_CHARS = 240

#: Prompt of the correction picker (A.3-adjacent: it verbalises the verbatim).
PROMPT_TEMPLATE = """You prepare the feedback of a 4/3/2 speaking protocol.

The protocol says: {minimum} to {maximum} corrections between the first and the
second delivery, always as SELF-REPAIR PROMPTS, never as recasts. A recast repeats
the learner's sentence correctly; a prompt makes the learner repair it. Every
correction must quote words that appear in the verbatim below.

VERBATIM OF ROUND 1:
{verbatim}

Return ONLY a JSON object of this shape, with {minimum} to {maximum} items:
{{"corrections": [{{"quote": "exact words from the verbatim",
                   "question": "one short self-repair question in English",
                   "taxonomy": "taxonomy key of content/taxonomy/keys.yaml"}}]}}
"""

_JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)


class CorrectionError(ValueError):
    """The correction list cannot be trusted (not JSON, empty quote, too long)."""


@dataclass(frozen=True, slots=True)
class Correction:
    """One correction of the between-rounds feedback."""

    quote: str
    question: str
    taxonomy: str = ""

    def as_payload(self) -> dict[str, str]:
        return {"quote": self.quote, "question": self.question, "taxonomy": self.taxonomy}


def build_prompt(
    verbatim: str,
    *,
    minimum: int = CORRECTION_TARGET,
    maximum: int = CORRECTION_MAX,
) -> str:
    """The picker prompt with the literal round-1 transcript embedded."""
    return PROMPT_TEMPLATE.format(minimum=minimum, maximum=maximum, verbatim=verbatim.strip())


def _clean_quote(value: Any) -> str:
    """A quote is a non-empty fragment of the verbatim (trimmed, ≤ 200 chars)."""
    if not isinstance(value, str):
        raise CorrectionError("the correction quote must be a string")
    quote = " ".join(value.split())
    if not quote:
        raise CorrectionError("the correction quote is empty")
    if len(quote) > 200:
        raise CorrectionError(f"the correction quote is too long: {len(quote)} characters")
    return quote


def _clean_question(value: Any) -> str:
    """A question is a short self-repair prompt."""
    if not isinstance(value, str):
        raise CorrectionError("the correction question must be a string")
    question = " ".join(value.split())
    if not question:
        raise CorrectionError("the correction question is empty")
    if len(question) > QUESTION_MAX_CHARS:
        raise CorrectionError(
            f"the correction question is too long: {len(question)} characters"
        )
    return question


def _normalise_for_match(text: str) -> str:
    """Case/punctuation-insensitive surface used to prove a quote is verbatim."""
    lowered = str(text or "").lower()
    return " ".join(re.sub(r"[^0-9a-zà-ÿ']+", " ", lowered).split())


def quote_in_verbatim(quote: str, verbatim: str) -> bool:
    """True when ``quote`` appears literally in ``verbatim`` (light normalisation)."""
    needle = _normalise_for_match(quote)
    if not needle:
        return False
    return needle in _normalise_for_match(verbatim)


def parse_corrections(text: str) -> tuple[Correction, ...]:
    """Read the model answer as corrections (``{"corrections": [...]}``).

    Tolerates a fenced code block or prose around the JSON object, which the
    providers do emit despite ``response_format``.  Raises :class:`CorrectionError`
    when the payload is not an object with a list of corrections.
    """
    match = _JSON_OBJECT.search(str(text or ""))
    if match is None:
        raise CorrectionError("the correction answer has no JSON object")
    try:
        payload = json.loads(match.group(0))
    except ValueError as error:
        raise CorrectionError(f"the correction answer is not JSON: {error}") from error
    items = payload.get("corrections") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        raise CorrectionError("the correction answer has no 'corrections' list")
    corrections: list[Correction] = []
    for item in items:
        if not isinstance(item, dict):
            raise CorrectionError("a correction must be a JSON object")
        corrections.append(
            Correction(
                quote=_clean_quote(item.get("quote")),
                question=_clean_question(item.get("question")),
                taxonomy=" ".join(str(item.get("taxonomy", "")).split())[:64],
            )
        )
    return tuple(corrections)


def select_corrections(
    candidates: Sequence[Correction],
    verbatim: str,
    *,
    maximum: int = CORRECTION_MAX,
) -> tuple[Correction, ...]:
    """Keep only corrections quoting the verbatim, deduplicate, cap at ``maximum``.

    The cap is the acceptance criterion: no matter how many the model returned,
    the protocol never shows more than three (two is the target).
    """
    limit = max(int(maximum), 0)
    selected: list[Correction] = []
    seen: set[str] = set()
    for correction in candidates:
        if not quote_in_verbatim(correction.quote, verbatim):
            logger.info("dropping correction not found in the verbatim: %r", correction.quote)
            continue
        key = _normalise_for_match(correction.quote)
        if key in seen:
            continue
        seen.add(key)
        selected.append(correction)
        if len(selected) >= limit:
            break
    return tuple(selected)


async def _collect(stream: AsyncIterator[str]) -> str:
    parts: list[str] = []
    async for delta in stream:
        parts.append(delta)
    return "".join(parts)


async def pick_corrections(
    llm: LLM,
    *,
    verbatim: str,
    session_id: str | None = None,
    maximum: int = CORRECTION_MAX,
) -> tuple[Correction, ...]:
    """Ask the LLM for corrections and keep only the verbatim-backed ones.

    Returns ``()`` on any provider or parsing failure: the protocol continues with
    the round 2 and the failure is logged, never raised to the learner.
    """
    text = (verbatim or "").strip()
    if not text:
        return ()
    messages = [Message("user", build_prompt(text, maximum=maximum))]
    try:
        answer = await _collect(llm.stream(messages, session_id=session_id))
        candidates = parse_corrections(answer)
    except Exception:  # noqa: BLE001 - feedback is optional, the session is not
        logger.warning("could not pick the 4/3/2 corrections", exc_info=True)
        return ()
    return select_corrections(candidates, text, maximum=maximum)[:maximum]


@runtime_checkable
class CorrectionsProvider(Protocol):
    """Where the between-rounds feedback comes from (real: :class:`LLMCorrections`)."""

    async def pick(self, *, verbatim: str, session_id: str) -> tuple[Correction, ...]: ...


@dataclass(frozen=True, slots=True)
class LLMCorrections:
    """The production provider: the ``llm_router`` hop of the tutor (T2.1/T2.4).

    The profile is the one the backend resolved for the session (``voice_fast`` /
    ``voice_nuance``); nothing here hardcodes a model id.
    """

    llm: LLM
    maximum: int = CORRECTION_MAX

    async def pick(self, *, verbatim: str, session_id: str) -> tuple[Correction, ...]:
        return await pick_corrections(
            self.llm, verbatim=verbatim, session_id=session_id, maximum=self.maximum
        )


__all__ = [
    "CORRECTION_MAX",
    "CORRECTION_TARGET",
    "PROMPT_TEMPLATE",
    "QUESTION_MAX_CHARS",
    "Correction",
    "CorrectionError",
    "CorrectionsProvider",
    "LLMCorrections",
    "build_prompt",
    "parse_corrections",
    "pick_corrections",
    "quote_in_verbatim",
    "select_corrections",
]

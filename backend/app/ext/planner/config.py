"""Canonical knobs of the daily planner (ROADMAP §3.6, §4.4, §7 T7.1).

Everything the planner treats as a number comes from an existing canonical file:

* the day budget, the Four Strands distribution and the weekly tolerance are
  ``config/flags.yaml['daily_plan']`` (already in the block generated from §3.6);
* the daily protocol — blocks, weekly human-friction calendar and the alternates
  of the study block — is ``content/protocols/daily_plan.yaml`` (T0.4);
* the thresholds borrowed from other tasks are read through their owners
  (``app.ext.insights.mastery.mastered_threshold`` for ``ewma_mastery``).

The two planner heuristics that have no canonical knob yet (the fluency floors
used to theme a weak-fluency day) are module constants with a ``flags.yaml``
proposal in the task notes; they are never used as a silent threshold on the UI.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from app.ext.core import config as ext_config
from app.ext.insights.mastery import mastered_threshold
from app.ext.planner.contracts import STRANDS
from app.ext.planner.errors import PlannerConfigError

logger = logging.getLogger(__name__)

#: Canonical files quoted by every configuration error (rule 5 of the preamble).
FLAGS_PATH = "config/flags.yaml"
PROTOCOL_PATH = "content/protocols/daily_plan.yaml"
PROMPT_NAME = "planner.txt"

#: Provider profile of the Appendix A.5 call. Planning is a cheap selection with a
#: short structured answer, so it runs on the fast profile of ``providers.yaml``
#: (the same one the tutor uses per turn). Proposal: a dedicated ``planner``
#: profile in §3.6 — until then this is an existing id, never a hardcoded model.
PLANNER_PROFILE = "voice_fast"

#: Fallback day budget of §4.4 when ``flags.yaml`` lacks the block.
DEFAULT_MINUTES = 60
DEFAULT_SHARES: dict[str, float] = {strand: 0.25 for strand in STRANDS}
DEFAULT_TOLERANCE_PP = 5.0

#: Floors of the fluency heuristic (proposal: move them to ``flags.yaml``).
DEFAULT_WPM_FLOOR = 110.0
DEFAULT_FILLER_CEILING = 3.0

#: Weekday keys of ``content_protocol.json`` (``$defs.day``), Monday first.
DAY_KEYS: tuple[str, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

#: Markers that classify a ``weekly_pattern`` entry as human friction (§8 H3/H4).
HUMAN_MARKERS: tuple[str, ...] = (
    "episoden",
    "toastmasters",
    "italki",
    "tutor",
    "professor",
    "persona real",
)


@dataclass(frozen=True, slots=True)
class PlanConfig:
    """The daily budget plus the human-friction calendar of the week."""

    minutes: int
    shares: dict[str, float]
    tolerance_pp: float
    mastered_threshold: float
    wpm_floor: float = DEFAULT_WPM_FLOOR
    filler_ceiling: float = DEFAULT_FILLER_CEILING
    #: weekday (Monday = 0) -> focus text of the protocol, human days only
    human_focus: dict[int, str] = field(default_factory=dict)

    def is_human_day(self, weekday: int) -> bool:
        return weekday in self.human_focus

    def focus_for(self, weekday: int) -> str | None:
        return self.human_focus.get(weekday)


def _as_mapping(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise PlannerConfigError(f"{where} must be a mapping")
    return dict(value)


def _as_minutes(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PlannerConfigError(
            f"{FLAGS_PATH}['daily_plan']['minutes'] must be an integer, got {value!r}"
        )
    if not 10 <= value <= 240:
        raise PlannerConfigError(
            f"{FLAGS_PATH}['daily_plan']['minutes'] must be within 10..240, got {value}"
        )
    return value


def _as_shares(raw: Any) -> dict[str, float]:
    shares = _as_mapping(raw, f"{FLAGS_PATH}['daily_plan']['strands']")
    missing = [strand for strand in STRANDS if strand not in shares]
    if missing:
        raise PlannerConfigError(
            f"{FLAGS_PATH}['daily_plan']['strands'] must name every strand; missing {missing}"
        )
    parsed: dict[str, float] = {}
    for strand in STRANDS:
        value = shares[strand]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise PlannerConfigError(
                f"{FLAGS_PATH}['daily_plan']['strands'][{strand!r}] must be a number, "
                f"got {value!r}"
            )
        if not 0 < float(value) <= 1:
            raise PlannerConfigError(
                f"{FLAGS_PATH}['daily_plan']['strands'][{strand!r}] must be in (0, 1], "
                f"got {value!r}"
            )
        parsed[strand] = float(value)
    total = sum(parsed.values())
    if not 0.99 <= total <= 1.01:
        raise PlannerConfigError(
            f"{FLAGS_PATH}['daily_plan']['strands'] must sum to 1.0, got {total:.3f}"
        )
    return parsed


def _as_tolerance(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PlannerConfigError(
            f"{FLAGS_PATH}['daily_plan']['tolerance_pp'] must be a number, got {value!r}"
        )
    if not 0 <= float(value) <= 25:
        raise PlannerConfigError(
            f"{FLAGS_PATH}['daily_plan']['tolerance_pp'] must be within 0..25, got {value}"
        )
    return float(value)


def human_focus_days(protocol: dict[str, Any]) -> dict[int, str]:
    """Weekday -> focus text for the human-friction days of ``weekly_pattern``.

    The protocol is the calendar of §8/H3/H4: the entries whose focus is a real
    interlocutor (Episoden, Toastmasters, tutor) are the human days. The reader
    is deliberately loose because the sentence lives in the content file; an
    entry without a human marker stays an AI day.
    """
    entries = protocol.get("weekly_pattern")
    if not isinstance(entries, list):
        return {}
    focus: dict[int, str] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        text = str(entry.get("focus_pt") or "").strip()
        days = entry.get("days")
        if not text or not isinstance(days, list):
            continue
        if not any(marker in text.lower() for marker in HUMAN_MARKERS):
            continue
        for key in days:
            if key in DAY_KEYS:
                focus[DAY_KEYS.index(str(key))] = text
    return focus


def load_plan_config(
    flags_data: dict[str, Any] | None = None,
    protocol_data: dict[str, Any] | None = None,
) -> PlanConfig:
    """Read ``flags.yaml['daily_plan']`` plus the protocol's weekly calendar."""
    data = ext_config.flags() if flags_data is None else flags_data
    protocol = (
        ext_config.read_yaml(PROTOCOL_PATH) if protocol_data is None else protocol_data
    )
    block = data.get("daily_plan")
    if block is not None:
        if not isinstance(block, dict):
            raise PlannerConfigError(f"{FLAGS_PATH}['daily_plan'] must be a mapping")
        minutes = _as_minutes(block.get("minutes", DEFAULT_MINUTES))
        shares = _as_shares(block.get("strands", DEFAULT_SHARES))
        tolerance = _as_tolerance(block.get("tolerance_pp", DEFAULT_TOLERANCE_PP))
    else:
        logger.warning("%s has no 'daily_plan' block; using the §4.4 defaults", FLAGS_PATH)
        minutes = DEFAULT_MINUTES
        shares = dict(DEFAULT_SHARES)
        tolerance = DEFAULT_TOLERANCE_PP
    return PlanConfig(
        minutes=minutes,
        shares=shares,
        tolerance_pp=tolerance,
        mastered_threshold=mastered_threshold(data),
        human_focus=human_focus_days(protocol),
    )


def planner_prompt() -> str:
    """The canonical Appendix A.5 prompt (``content/prompts/planner.txt``)."""
    text = ext_config.read_prompt(PROMPT_NAME)
    if not text.strip():
        raise PlannerConfigError(f"content/prompts/{PROMPT_NAME} is empty")
    return text


__all__ = [
    "DAY_KEYS",
    "DEFAULT_MINUTES",
    "DEFAULT_SHARES",
    "DEFAULT_TOLERANCE_PP",
    "FLAGS_PATH",
    "HUMAN_MARKERS",
    "PLANNER_PROFILE",
    "PROMPT_NAME",
    "PROTOCOL_PATH",
    "PlanConfig",
    "human_focus_days",
    "load_plan_config",
    "planner_prompt",
]

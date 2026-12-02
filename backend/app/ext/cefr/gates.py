"""Mastery gates of the curriculum (ROADMAP §7 T7.2).

Advancing a unit (a competency becoming *mastered*) or a CEFR level (the level
test recommending ``advance``) requires **N consistent demonstrations**, not one
good lesson.  The concept comes from Sotto; this implementation is original (no
Sotto code was copied — it is PolyForm-NC and only a conceptual reference,
ROADMAP §2.2/§7.2 rule 7).

Definitions
-----------
* a **demonstration** is one measured performance of the unit/level with a score
  in ``0..1``: the mean of the scored exercises of one completed lesson
  (``lessons``/``exercises``) and, for the level, the end-of-level test score;
* *consistent* means the last ``min_demonstrations`` demonstrations are all at or
  above ``threshold`` — one failure resets the streak;
* the gate does not create evidence: a unit with fewer than
  ``min_demonstrations`` completed/scored lessons is **not** allowed to advance.

Configuration (``flags.yaml['cefr']['gates']``, fallback below).  With
``enabled: false`` — the default — the upstream behaviour is untouched:

.. code-block:: yaml

    cefr:
      gates:
        enabled: true
        unit:  {min_demonstrations: 3, threshold: 0.80}
        level: {min_demonstrations: 3, threshold: 0.75}

The fallback thresholds mirror the upstream rules they gate
(``progress_service`` marks a competency mastered at ``score >= 0.80`` and the
level test recommends ``advance`` at ``score >= 0.75``); the gate only adds the
consistency requirement.

The two seams are additive and import the extension lazily
(:mod:`app.ext.cefr` is optional in the upstream application):

* :func:`apply_unit_mastery_gate` — called by
  ``app.services.progress_service.upsert_unit_competency`` after the EWMA update;
  it withdraws ``mastered`` while the gate is not satisfied (the score keeps
  moving, so the next demonstration can satisfy it);
* :func:`apply_level_mastery_gate` — called by
  ``app.routers.assessment.submit_level_test`` after the score-based
  recommendation; it withholds ``advance`` until the gate is satisfied.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core import config as ext_config
from app.ext.core.clock import utcnow

logger = logging.getLogger(__name__)

#: ``flags.yaml['cefr']['gates']`` block backed by these documented fallbacks.
DEFAULT_GATES_ENABLED = False
DEFAULT_UNIT_MIN_DEMONSTRATIONS = 3
DEFAULT_UNIT_THRESHOLD = 0.80
DEFAULT_LEVEL_MIN_DEMONSTRATIONS = 3
DEFAULT_LEVEL_THRESHOLD = 0.75

#: Highest number of demonstrations a gate reads (and the query cap).
MAX_DEMONSTRATIONS = 50

#: The recommendation the level test persists when the gate withholds the advance.
LEVEL_BLOCKED_RECOMMENDATION = "extend"


class GateConfigError(ValueError):
    """``flags.yaml['cefr']['gates']`` is malformed."""


def _upstream(module_name: str, attribute: str) -> Any:
    """Resolve one name of the upstream application lazily (the seam is optional).

    The import is dynamic on purpose: the extension must not statically depend on
    the upstream model layer (``mypy`` would follow the import and the CI gate
    would start reporting upstream errors the extension does not own).
    """
    return getattr(importlib.import_module(module_name), attribute)


@dataclass(frozen=True, slots=True)
class GatePolicy:
    """One gate: how many consistent demonstrations and at which threshold."""

    min_demonstrations: int = DEFAULT_UNIT_MIN_DEMONSTRATIONS
    threshold: float = DEFAULT_UNIT_THRESHOLD

    def __post_init__(self) -> None:
        if isinstance(self.min_demonstrations, bool) or not isinstance(
            self.min_demonstrations, int
        ):
            raise GateConfigError(
                f"min_demonstrations must be an integer, got {self.min_demonstrations!r}"
            )
        if not 1 <= self.min_demonstrations <= MAX_DEMONSTRATIONS:
            raise GateConfigError(
                f"min_demonstrations must be within 1..{MAX_DEMONSTRATIONS}, "
                f"got {self.min_demonstrations}"
            )
        value = self.threshold
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise GateConfigError(f"threshold must be a number in (0, 1), got {value!r}")
        if not 0.0 < float(value) < 1.0:
            raise GateConfigError(f"threshold must be in (0, 1), got {value}")


@dataclass(frozen=True, slots=True)
class GateConfig:
    """The whole gate configuration (kill switch plus one policy per scope)."""

    enabled: bool = DEFAULT_GATES_ENABLED
    unit: GatePolicy = GatePolicy()
    level: GatePolicy = GatePolicy(
        min_demonstrations=DEFAULT_LEVEL_MIN_DEMONSTRATIONS,
        threshold=DEFAULT_LEVEL_THRESHOLD,
    )


@dataclass(frozen=True, slots=True)
class Demonstration:
    """One measured performance the gate can count."""

    score: float
    kind: str = ""
    ref: str = ""
    at: datetime | None = None

    def as_dict(self) -> dict[str, Any]:
        start = self.at.isoformat() if self.at is not None else None
        return {"score": round(float(self.score), 4), "kind": self.kind, "ref": self.ref, "at": start}


@dataclass(frozen=True, slots=True)
class GateResult:
    """What the gate decided, with the evidence that produced the decision."""

    allowed: bool
    scope: str
    demonstrations: int
    passing_streak: int
    needed: int
    threshold: float
    reason: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "scope": self.scope,
            "demonstrations": self.demonstrations,
            "passing_streak": self.passing_streak,
            "needed": self.needed,
            "threshold": self.threshold,
            "reason": self.reason,
        }


def _parse_policy(raw: Any, *, where: str, fallback: GatePolicy) -> GatePolicy:
    if raw is None:
        return fallback
    if not isinstance(raw, Mapping):
        raise GateConfigError(f"{where} must be a mapping, got {raw!r}")
    demonstrations = raw.get("min_demonstrations", fallback.min_demonstrations)
    threshold = raw.get("threshold", fallback.threshold)
    return GatePolicy(min_demonstrations=demonstrations, threshold=threshold)


def load_gate_config(flags_data: Mapping[str, Any] | None = None) -> GateConfig:
    """Read ``flags.yaml['cefr']['gates']`` with the documented fallbacks."""
    data = flags_data if flags_data is not None else ext_config.flags()
    block = data.get("cefr")
    gates = block.get("gates") if isinstance(block, Mapping) else None
    if gates is None:
        return GateConfig()
    if not isinstance(gates, Mapping):
        raise GateConfigError(f"flags.yaml['cefr']['gates'] must be a mapping, got {gates!r}")
    enabled = gates.get("enabled", DEFAULT_GATES_ENABLED)
    if not isinstance(enabled, bool):
        raise GateConfigError(f"'cefr.gates.enabled' must be a boolean, got {enabled!r}")
    return GateConfig(
        enabled=enabled,
        unit=_parse_policy(
            gates.get("unit"),
            where="flags.yaml['cefr']['gates']['unit']",
            fallback=GateConfig().unit,
        ),
        level=_parse_policy(
            gates.get("level"),
            where="flags.yaml['cefr']['gates']['level']",
            fallback=GateConfig().level,
        ),
    )


def gates_enabled(flags_data: Mapping[str, Any] | None = None) -> bool:
    """Kill switch of the seam hooks (a broken config keeps the upstream behaviour).

    This helper is called from the *upstream* request path, so it never raises: a
    deployment whose canonical ``flags.yaml`` cannot be read keeps the gate off
    and logs a warning instead of breaking a lesson completion.
    """
    try:
        return load_gate_config(flags_data).enabled
    except Exception:  # noqa: BLE001 - the seam must never break the upstream path
        logger.warning("cefr gates: cannot read the gate configuration; gate stays off")
        return False


def _ordered(history: Sequence[Demonstration]) -> list[Demonstration]:
    """Chronological order, stable for demonstrations without a timestamp."""
    indexed = list(enumerate(history))
    return [
        demonstration
        for _, demonstration in sorted(
            indexed,
            key=lambda pair: (
                pair[1].at is None,
                pair[1].at.timestamp() if pair[1].at is not None else 0.0,
                pair[0],
            ),
        )
    ]


def evaluate_gate(
    history: Sequence[Demonstration],
    policy: GatePolicy | None = None,
    *,
    scope: str = "unit",
) -> GateResult:
    """Decide whether the last ``N`` demonstrations are consistently passing.

    A demonstration whose score is ``None`` (no scored exercise) is not evidence
    and must not reach this function; the ``0..1`` clamp keeps a caller bug from
    producing an impossible streak.
    """
    resolved = policy if policy is not None else GatePolicy()
    ordered = _ordered(history)[-resolved.min_demonstrations :]
    scores = [max(0.0, min(1.0, float(item.score))) for item in ordered]
    streak = 0
    for score in reversed(scores):
        if score < resolved.threshold:
            break
        streak += 1
    allowed = (
        len(history) >= resolved.min_demonstrations
        and streak >= resolved.min_demonstrations
    )
    if len(history) < resolved.min_demonstrations:
        reason = "insufficient_demonstrations"
    elif allowed:
        reason = "consistent_demonstrations"
    else:
        reason = "inconsistent_demonstrations"
    return GateResult(
        allowed=allowed,
        scope=scope,
        demonstrations=len(history),
        passing_streak=streak,
        needed=resolved.min_demonstrations,
        threshold=float(resolved.threshold),
        reason=reason,
    )


def demonstrations_from_lessons(
    lessons: Sequence[Any],
    scores: Mapping[int, float],
) -> list[Demonstration]:
    """Build the demonstration history of a unit from ``lessons`` + lesson scores.

    ``scores`` maps ``lesson.id -> mean exercise score`` (``0..1``); a lesson
    without a scored exercise is not evidence and is left out.
    """
    history: list[Demonstration] = []
    for lesson in lessons:
        score = scores.get(int(getattr(lesson, "id", 0)))
        if score is None:
            continue
        history.append(
            Demonstration(
                score=float(score),
                kind="lesson",
                ref=str(getattr(lesson, "id", "")),
                at=getattr(lesson, "completed_at", None),
            )
        )
    return history


# --------------------------------------------------------------------------- #
# The upstream seams (lazy imports: the extension is optional in the backend)
# --------------------------------------------------------------------------- #
def _resolved_config(config: GateConfig | None) -> GateConfig | None:
    """The gate configuration, or ``None`` when the seam must keep the upstream rule.

    The seam is reached from the upstream request path, so an unreadable canonical
    configuration disables the gate (with a warning) instead of failing a lesson.
    """
    if config is not None:
        return config
    try:
        return load_gate_config()
    except Exception:  # noqa: BLE001 - the seam must never break the upstream path
        logger.warning("cefr gates: cannot read the gate configuration; gate stays off")
        return None


async def _lesson_scores(db: AsyncSession, lesson_ids: Sequence[int]) -> dict[int, float]:
    """Mean scored-exercise score per lesson (``0..1``), skipping unscored lessons."""
    if not lesson_ids:
        return {}
    Exercise = _upstream("app.models.lesson", "Exercise")

    statement = (
        select(Exercise.lesson_id, func.avg(Exercise.score))
        .where(Exercise.lesson_id.in_(list(lesson_ids)), Exercise.score.is_not(None))
        .group_by(Exercise.lesson_id)
    )
    rows = (await db.execute(statement)).all()
    return {int(row[0]): float(row[1]) for row in rows if row[0] is not None}


async def unit_demonstrations(
    db: AsyncSession,
    *,
    study_plan_id: int,
    unit_id: str,
    limit: int = MAX_DEMONSTRATIONS,
) -> list[Demonstration]:
    """The scored, completed lessons of one unit, newest first."""
    Lesson = _upstream("app.models.lesson", "Lesson")

    statement = (
        select(Lesson)
        .where(
            Lesson.study_plan_id == int(study_plan_id),
            Lesson.unit_id == str(unit_id),
            Lesson.is_completed.is_(True),
        )
        .order_by(Lesson.completed_at.desc(), Lesson.id.desc())
        .limit(max(1, min(int(limit), MAX_DEMONSTRATIONS)))
    )
    lessons = list((await db.execute(statement)).scalars().all())
    scores = await _lesson_scores(db, [int(lesson.id) for lesson in lessons])
    return demonstrations_from_lessons(lessons, scores)


async def level_demonstrations(
    db: AsyncSession,
    *,
    study_plan_id: int,
    cefr_level: str,
    limit: int = MAX_DEMONSTRATIONS,
) -> list[Demonstration]:
    """The scored, completed lessons of every unit of one CEFR level, newest first."""
    Lesson = _upstream("app.models.lesson", "Lesson")

    statement = (
        select(Lesson)
        .where(
            Lesson.study_plan_id == int(study_plan_id),
            Lesson.cefr_level == str(cefr_level),
            Lesson.is_completed.is_(True),
        )
        .order_by(Lesson.completed_at.desc(), Lesson.id.desc())
        .limit(max(1, min(int(limit), MAX_DEMONSTRATIONS)))
    )
    lessons = list((await db.execute(statement)).scalars().all())
    scores = await _lesson_scores(db, [int(lesson.id) for lesson in lessons])
    return demonstrations_from_lessons(lessons, scores)


async def evaluate_unit_gate(
    db: AsyncSession,
    *,
    study_plan_id: int,
    unit_id: str,
    config: GateConfig | None = None,
) -> GateResult:
    """The unit gate over the persisted lesson history (never raises for short data)."""
    resolved = config if config is not None else load_gate_config()
    history = await unit_demonstrations(db, study_plan_id=study_plan_id, unit_id=unit_id)
    return evaluate_gate(history, resolved.unit, scope="unit")


async def apply_unit_mastery_gate(
    db: AsyncSession,
    *,
    user_id: int,
    study_plan_id: int,
    unit_id: str,
    config: GateConfig | None = None,
) -> GateResult | None:
    """Seam hook: withdraw ``mastered`` while the unit gate is not satisfied.

    Returns ``None`` when the gate is disabled (the upstream EWMA rule stands) or
    when there is nothing to withdraw.  The competency scores themselves keep the
    upstream EWMA: the next lesson demonstration can satisfy the gate.
    """
    resolved = _resolved_config(config)
    if resolved is None or not resolved.enabled:
        return None
    result = await evaluate_unit_gate(
        db, study_plan_id=study_plan_id, unit_id=unit_id, config=resolved
    )
    if result.allowed:
        return result
    UserCompetency = _upstream("app.models.competency", "UserCompetency")

    rows = (
        await db.execute(
            select(UserCompetency).where(
                UserCompetency.user_id == int(user_id),
                UserCompetency.study_plan_id == int(study_plan_id),
                UserCompetency.unit_id == str(unit_id),
            )
        )
    ).scalars()
    for row in rows:
        if row.mastered:
            row.mastered = False
            logger.info(
                "cefr gate: unit %s of user %s stays unmastered (%s)",
                unit_id,
                user_id,
                result.reason,
            )
    return result


async def evaluate_level_gate(
    db: AsyncSession,
    *,
    study_plan_id: int,
    cefr_level: str,
    extra: Sequence[Demonstration] = (),
    config: GateConfig | None = None,
) -> GateResult:
    """The level gate over the persisted lesson history (+ optional extra evidence)."""
    resolved = config if config is not None else load_gate_config()
    history = await level_demonstrations(
        db, study_plan_id=study_plan_id, cefr_level=cefr_level
    )
    return evaluate_gate([*history, *extra], resolved.level, scope="level")


async def apply_level_mastery_gate(
    db: AsyncSession,
    *,
    study_plan_id: int,
    cefr_level: str,
    recommendation: str,
    test_score: float | None = None,
    config: GateConfig | None = None,
) -> str:
    """Seam hook: withhold ``advance`` until the level gate is satisfied.

    ``recommendation`` is the upstream score-based decision; anything other than
    ``advance`` (and a disabled gate) is returned untouched.  The end-of-level
    test is itself a demonstration when its score is known.
    """
    if recommendation != "advance":
        return recommendation
    resolved = _resolved_config(config)
    if resolved is None or not resolved.enabled:
        return recommendation
    extra: list[Demonstration] = []
    if test_score is not None:
        extra.append(
            Demonstration(
                score=float(test_score),
                kind="level_test",
                ref=f"level-test:{cefr_level}",
                at=utcnow(),
            )
        )
    result = await evaluate_level_gate(
        db,
        study_plan_id=study_plan_id,
        cefr_level=cefr_level,
        extra=extra,
        config=resolved,
    )
    if result.allowed:
        return recommendation
    logger.info(
        "cefr gate: level advance of plan %s withheld (%s: %d/%d consistent)",
        study_plan_id,
        result.reason,
        result.passing_streak,
        result.needed,
    )
    return LEVEL_BLOCKED_RECOMMENDATION


__all__ = [
    "DEFAULT_GATES_ENABLED",
    "DEFAULT_LEVEL_MIN_DEMONSTRATIONS",
    "DEFAULT_LEVEL_THRESHOLD",
    "DEFAULT_UNIT_MIN_DEMONSTRATIONS",
    "DEFAULT_UNIT_THRESHOLD",
    "LEVEL_BLOCKED_RECOMMENDATION",
    "MAX_DEMONSTRATIONS",
    "Demonstration",
    "GateConfig",
    "GateConfigError",
    "GatePolicy",
    "GateResult",
    "apply_level_mastery_gate",
    "apply_unit_mastery_gate",
    "demonstrations_from_lessons",
    "evaluate_gate",
    "evaluate_level_gate",
    "evaluate_unit_gate",
    "gates_enabled",
    "level_demonstrations",
    "load_gate_config",
    "unit_demonstrations",
]

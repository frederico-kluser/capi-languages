"""Dynamic ``ewma_mastery`` of the error graph (ROADMAP §4.1, §7 T6.3).

``ep.error_nodes.ewma_mastery`` is ``0 = weak``, ``1 = mastered`` (§3.5).  The v1
synthesizer already pulls it **down** when an error is observed again
(:func:`observe_failure`); v2 makes it move **both ways**:

* a review (``ep.spoken_review_logs``, append-only) is an observation of the node
  behind the card.  A fluent, correct review (rating 4) is evidence of mastery; a
  failed one (rating 1) is evidence against it.  ``mode='spontaneous_live'`` is a
  real use of the pattern in conversation (R6), so it counts like any other
  review — and is counted separately in the change record so the insight payload
  can show it;
* the update is an EWMA towards the review's target with
  ``flags.yaml['insights']['ewma_alpha']`` (fallback
  :data:`DEFAULT_MASTERY_ALPHA`) and a per-mode weight: a spontaneous use is worth
  more than an Anki-style tap;
* **idempotency**: the worker applies only the reviews that happened *after* the
  user's last persisted insight (the watermark).  A retried delivery is a
  transaction rollback; a reprocessed insight is rejected before this module runs.
  No schema change is needed: ``ep.session_insights.created_at`` is the marker.

The "mastered" ceiling is the canonical ``flags.yaml['reinjection']
['mastered_threshold']``; when a deployment's flags predate T4.5 the
``flags.yaml['insights']['mastered_threshold']`` override and finally the
documented :data:`DEFAULT_MASTERED_THRESHOLD` keep the feature working.  T4.5's
selector already drops nodes above the ceiling from the reinjection plan; T6.3
owns the updates that make that ceiling reachable in the first place.

``MasteryChange`` is what the v2 worker hands to the evidence bundle and the
``ApplyResult`` so the nodes' movement is visible (and testable) even though
``content/schemas/session_insights.json`` has no field for it.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core import config as ext_config
from app.ext.db.models import ErrorNode, SessionInsight, SpokenCard, SpokenReviewLog, VoiceSession
from app.ext.insights.errors import InsightsConfigError
from app.ext.srs.cards import as_utc

logger = logging.getLogger(__name__)

#: Smoothing factor of the EWMA when ``flags.yaml['insights']['ewma_alpha']`` is absent.
DEFAULT_MASTERY_ALPHA = 0.3

#: Mastery ceiling when neither flags block names one (ROADMAP §3.6 canonical value).
DEFAULT_MASTERED_THRESHOLD = 0.85

#: Review rating → mastery target (FSRS ratings are 1–4, §3.5).
REVIEW_TARGETS: dict[int, float] = {1: 0.0, 2: 0.25, 3: 0.75, 4: 1.0}

#: How much one review of each mode says about mastery (R6: real use counts most).
MODE_WEIGHTS: dict[str, float] = {
    "spontaneous_live": 1.0,
    "active_drill": 0.8,
    "shadowing_take": 0.8,
    "anki_mobile": 0.6,
}

#: Weight of a mode the map above does not know (never happens: §3.5 CHECK).
DEFAULT_MODE_WEIGHT = 0.6


def _clamp(value: float) -> float:
    return round(max(0.0, min(1.0, float(value))), 3)


def mastery_alpha(flags_data: Mapping[str, Any] | None = None) -> float:
    """Smoothing factor of ``ewma_mastery`` (config override, then the constant)."""
    data = flags_data if flags_data is not None else ext_config.flags()
    configured = (data.get("insights") or {}).get("ewma_alpha")
    if configured is None:
        return DEFAULT_MASTERY_ALPHA
    value = float(configured)
    if not 0.0 < value <= 1.0:
        raise InsightsConfigError(
            f"flags.yaml['insights']['ewma_alpha'] must be in (0, 1], got {value}"
        )
    return value


def observe_failure(mastery: float, severity: int, *, alpha: float | None = None) -> float:
    """Pull ``ewma_mastery`` down for one observed occurrence of the error.

    Seeing the error again is an observation of "not mastered" (target 0),
    weighted by severity (1–3): ``mastery' = mastery * (1 - alpha * severity / 3)``.
    """
    weight = max(0.0, min(1.0, float(alpha if alpha is not None else mastery_alpha())))
    clamped = max(1, min(3, int(severity)))
    updated = float(mastery) * (1.0 - weight * clamped / 3.0)
    return _clamp(updated)


def review_target(rating: int, mode: str = "", *, weights: Mapping[str, float] | None = None) -> float:
    """Mastery target of one review: the rating scaled by the mode's evidence weight."""
    try:
        grade = int(rating)
    except (TypeError, ValueError) as error:
        raise InsightsConfigError(f"review rating {rating!r} is not an integer") from error
    if grade not in REVIEW_TARGETS:
        raise InsightsConfigError(f"review rating must be 1..4, got {grade}")
    table = dict(weights) if weights is not None else MODE_WEIGHTS
    weight = max(0.0, min(1.0, float(table.get(str(mode), DEFAULT_MODE_WEIGHT))))
    return round(REVIEW_TARGETS[grade] * weight, 6)


def apply_observation(
    mastery: float,
    target: float,
    *,
    weight: float = 1.0,
    alpha: float | None = None,
) -> float:
    """One EWMA step towards ``target`` with the configured smoothing factor."""
    smoothing = float(alpha if alpha is not None else mastery_alpha())
    if not 0.0 < smoothing <= 1.0:
        raise InsightsConfigError(f"mastery alpha must be in (0, 1], got {smoothing}")
    factor = max(0.0, min(1.0, float(weight)))
    updated = float(mastery) + smoothing * factor * (float(target) - float(mastery))
    return _clamp(updated)


def mastered_threshold(flags_data: Mapping[str, Any] | None = None) -> float:
    """The "mastered" ceiling, read with fallbacks (ROADMAP §3.6, T4.5, T6.3).

    Order: ``reinjection.mastered_threshold`` (canonical) →
    ``insights.mastered_threshold`` (deployment override) →
    :data:`DEFAULT_MASTERED_THRESHOLD`.
    """
    data = flags_data if flags_data is not None else ext_config.flags()
    candidates: list[tuple[str, Any]] = [
        (
            "flags.yaml['reinjection']['mastered_threshold']",
            (data.get("reinjection") or {}).get("mastered_threshold"),
        ),
        (
            "flags.yaml['insights']['mastered_threshold']",
            (data.get("insights") or {}).get("mastered_threshold"),
        ),
    ]
    for where, value in candidates:
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise InsightsConfigError(f"{where} must be a number in (0, 1), got {value!r}")
        threshold = float(value)
        if not 0.0 < threshold < 1.0:
            raise InsightsConfigError(f"{where} must be in (0, 1), got {threshold}")
        return threshold
    return DEFAULT_MASTERED_THRESHOLD


def is_mastered(mastery: float, *, threshold: float | None = None) -> bool:
    """True when a node is above the configured mastery ceiling (T4.5 exclusion)."""
    ceiling = mastered_threshold() if threshold is None else float(threshold)
    return float(mastery) > ceiling


@dataclass(frozen=True, slots=True)
class MasteryChange:
    """How one error node moved because of the reviews applied in this synthesis."""

    node_id: str
    taxonomy: str
    pattern_key: str
    before: float
    after: float
    reviews: int = 0
    spontaneous_reviews: int = 0
    last_review_at: str | None = None

    @property
    def delta(self) -> float:
        return round(self.after - self.before, 3)

    @property
    def mastered(self) -> bool:
        return is_mastered(self.after)

    def as_dict(self) -> dict[str, Any]:
        """JSON-serialisable movement (evidence payload, ``ApplyResult``, logs)."""
        return {
            "node_id": self.node_id,
            "taxonomy": self.taxonomy,
            "pattern_key": self.pattern_key,
            "before": round(self.before, 3),
            "after": round(self.after, 3),
            "delta": self.delta,
            "reviews": self.reviews,
            "spontaneous_reviews": self.spontaneous_reviews,
            "last_review_at": self.last_review_at,
            "mastered": self.mastered,
        }

    @classmethod
    def from_mapping(cls, payload: Mapping[str, Any]) -> MasteryChange:
        """Parse one movement record (evidence fixtures, eval harness)."""
        return cls(
            node_id=str(payload.get("node_id") or ""),
            taxonomy=str(payload.get("taxonomy") or ""),
            pattern_key=str(payload.get("pattern_key") or ""),
            before=float(payload.get("before") or 0.0),
            after=float(payload.get("after") or 0.0),
            reviews=int(payload.get("reviews") or 0),
            spontaneous_reviews=int(payload.get("spontaneous_reviews") or 0),
            last_review_at=payload.get("last_review_at"),
        )


@dataclass(slots=True)
class _Accumulator:
    """Reviews of one node, in chronological order."""

    node: ErrorNode
    before: float
    after: float
    reviews: int = 0
    spontaneous: int = 0
    last_review_at: datetime | None = None


def _iso(value: datetime | None) -> str | None:
    return None if value is None else as_utc(value).isoformat().replace("+00:00", "Z")


async def insight_watermark(session: AsyncSession, user_id: int) -> datetime | None:
    """When the user's last synthesis was persisted (the mastery watermark).

    ``ep.session_insights.created_at`` is set on insert and never rewritten by a
    reprocess, so it is a safe durable marker without a new table/column.
    """
    statement = (
        select(func.max(SessionInsight.created_at))
        .join(VoiceSession, SessionInsight.session_id == VoiceSession.id)
        .where(VoiceSession.user_id == int(user_id))
    )
    value = (await session.execute(statement)).scalar_one_or_none()
    if value is None:
        return None
    try:
        return as_utc(value)
    except Exception:  # noqa: BLE001 - a driver that returns a string is not a marker
        logger.warning("could not read the insight watermark %r; applying all reviews", value)
    return None


async def session_owner(session: AsyncSession, session_id: uuid.UUID | str) -> int | None:
    """``ep.voice_sessions.user_id`` of a session, or ``None`` (never raises)."""
    try:
        session_uuid = uuid.UUID(str(session_id))
    except (TypeError, ValueError):
        return None
    owner = (
        await session.execute(
            select(VoiceSession.user_id).where(VoiceSession.id == session_uuid)
        )
    ).scalar_one_or_none()
    return None if owner is None else int(owner)


async def refresh_mastery_for_session(
    session: AsyncSession,
    session_id: uuid.UUID | str,
    *,
    alpha: float | None = None,
    weights: Mapping[str, float] | None = None,
) -> tuple[MasteryChange, ...]:
    """Apply every review the learner received since their last persisted insight.

    This is the v2 entry point (T6.3): the owner of the session is resolved, the
    watermark is read from ``ep.session_insights`` and
    :func:`apply_review_mastery` moves the nodes. The caller runs this **inside the
    same transaction** as the insight write, so the movement and its watermark land
    together; a failed synthesis rolls both back and the reviews are applied again
    on the retry instead of being lost.
    """
    user_id = await session_owner(session, session_id)
    if user_id is None:
        return ()
    watermark = await insight_watermark(session, user_id)
    return await apply_review_mastery(
        session, user_id, after=watermark, alpha=alpha, weights=weights
    )


async def apply_review_mastery(
    session: AsyncSession,
    user_id: int,
    *,
    after: datetime | None = None,
    alpha: float | None = None,
    weights: Mapping[str, float] | None = None,
) -> tuple[MasteryChange, ...]:
    """Move every reviewed error node's ``ewma_mastery`` towards the reviews' target.

    Only reviews newer than ``after`` (the persisted-insight watermark) are
    applied, so running the v2 pipeline twice never counts the same review twice.
    The reviews' own timestamps are authoritative (ADR-006).
    """
    table = dict(weights) if weights is not None else MODE_WEIGHTS
    statement = (
        select(SpokenReviewLog, ErrorNode)
        .join(SpokenCard, SpokenReviewLog.card_id == SpokenCard.id)
        .join(ErrorNode, SpokenCard.error_node_id == ErrorNode.id)
        .where(
            SpokenReviewLog.user_id == int(user_id),
            ErrorNode.user_id == int(user_id),
        )
        .order_by(SpokenReviewLog.review_datetime_utc.asc(), SpokenReviewLog.id.asc())
    )
    if after is not None:
        statement = statement.where(SpokenReviewLog.review_datetime_utc > as_utc(after))
    rows = (await session.execute(statement)).all()
    grouped: dict[str, _Accumulator] = {}
    order: list[str] = []
    for review, node in rows:
        key = str(node.id)
        accumulator = grouped.get(key)
        if accumulator is None:
            before = float(node.ewma_mastery or 0.0)
            accumulator = _Accumulator(node=node, before=before, after=before)
            grouped[key] = accumulator
            order.append(key)
        mode = str(review.mode)
        weight = max(0.0, min(1.0, float(table.get(mode, DEFAULT_MODE_WEIGHT))))
        target = float(REVIEW_TARGETS.get(int(review.rating), 0.0))
        accumulator.after = apply_observation(
            accumulator.after, target, weight=weight, alpha=alpha
        )
        accumulator.reviews += 1
        if mode == "spontaneous_live":
            accumulator.spontaneous += 1
        instant = as_utc(review.review_datetime_utc)
        if accumulator.last_review_at is None or instant > accumulator.last_review_at:
            accumulator.last_review_at = instant
    changes: list[MasteryChange] = []
    for key in order:
        accumulator = grouped[key]
        if accumulator.after == accumulator.before:
            continue
        accumulator.node.ewma_mastery = accumulator.after
        changes.append(
            MasteryChange(
                node_id=key,
                taxonomy=str(accumulator.node.taxonomy),
                pattern_key=str(accumulator.node.pattern_key),
                before=accumulator.before,
                after=accumulator.after,
                reviews=accumulator.reviews,
                spontaneous_reviews=accumulator.spontaneous,
                last_review_at=_iso(accumulator.last_review_at),
            )
        )
    if changes:
        await session.flush()
        logger.info(
            "mastery updated for %d node(s) of user %s from %d review(s)",
            len(changes),
            user_id,
            sum(change.reviews for change in changes),
        )
    return tuple(changes)


__all__ = [
    "DEFAULT_MASTERED_THRESHOLD",
    "DEFAULT_MASTERY_ALPHA",
    "DEFAULT_MODE_WEIGHT",
    "MODE_WEIGHTS",
    "REVIEW_TARGETS",
    "MasteryChange",
    "apply_observation",
    "apply_review_mastery",
    "insight_watermark",
    "is_mastered",
    "mastered_threshold",
    "mastery_alpha",
    "observe_failure",
    "refresh_mastery_for_session",
    "review_target",
    "session_owner",
]

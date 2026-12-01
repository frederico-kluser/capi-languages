"""Review queue and the single write path of a spoken review (ROADMAP §7 T3.2).

Three read functions answer *what should the learner review now*:

* :func:`due_cards` — ``status = 'active'`` and ``due_at <= now``, ordered by
  ``due_at`` (the indexed column, §3.5);
* :func:`new_cards` — cards that never collected a review (``fsrs_state_json``
  null), capped by the daily new-card limit of ``flags.yaml['srs']``;
* :func:`review_queue` — the two concatenated, which is the shape of
  ``GET /reviews/due`` (§3.7, implemented in T4.3).

The counter behind the limit lives in the append-only log itself
(:func:`introduced_today`): a card counts as *new* on the day of its **first**
review, so the limit is self-healing — no extra table, no reset job, and
re-processing a review cannot consume the budget twice.

:func:`review` is the only writer: it appends to ``ep.spoken_review_logs``
(append-only by contract, §3.5), reschedules the card with FSRS-6, moves
``proposed`` to ``active`` and leaves ``suspended``/``archived`` alone. Nothing
in this module issues an ``UPDATE`` or ``DELETE`` against the log.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import and_, func, not_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core.clock import utcnow
from app.ext.db.models import SpokenCard, SpokenReviewLog
from app.ext.events.bus import get_bus
from app.ext.srs.cards import (
    REVIEWABLE_STATUSES,
    desired_retention_of,
    is_new,
    load_card,
    require_utc,
    state_name,
    store_state,
)
from app.ext.srs.errors import (
    CardNotFoundError,
    CardNotReviewableError,
    InvalidMetricError,
    InvalidModeError,
)
from app.ext.srs.scheduler import (
    build_scheduler,
    load_active_parameters,
    load_srs_config,
    schedule,
    to_rating,
)

logger = logging.getLogger(__name__)

#: ``ep.spoken_review_logs.mode`` accepted values (ROADMAP §3.5 CHECK constraint).
REVIEW_MODES: tuple[str, ...] = (
    "active_drill",
    "shadowing_take",
    "spontaneous_live",
    "anki_mobile",
)

#: Statuses whose FSRS state must stay untouched (a paused or archived card).
FROZEN_STATUSES: tuple[str, ...] = ("suspended", "archived")

#: Default page size for the queue routes.
DEFAULT_LIMIT = 20

#: Event of ``packages/contracts/events.yaml`` whose producer is ``srs`` (§3.7).
REVIEW_LOGGED_EVENT = "review.logged"


class QueueKind(StrEnum):
    """Why a card is in the queue now."""

    REVIEW = "review"
    NEW = "new"


@dataclass(frozen=True, slots=True)
class QueueItem:
    """One entry of the review queue, in display order."""

    card: SpokenCard
    kind: QueueKind


@dataclass(frozen=True, slots=True)
class ReviewOutcome:
    """What one review did, returned to the API layer."""

    card_id: uuid.UUID
    log_id: int
    rating: int
    mode: str
    status: str
    state: str
    due_at: datetime
    interval_seconds: float
    stability: float | None
    difficulty: float | None
    was_new: bool


def _check_limit(limit: int) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ValueError(f"limit must be an integer, got {limit!r}")
    if limit < 0:
        raise ValueError(f"limit must be >= 0, got {limit}")
    return limit


def _resolve_now(now: datetime | None) -> datetime:
    return require_utc(now) if now is not None else utcnow()


async def due_cards(
    session: AsyncSession,
    user_id: int,
    limit: int = DEFAULT_LIMIT,
    *,
    now: datetime | None = None,
) -> list[SpokenCard]:
    """Cards of ``user_id`` that are active and due, soonest first."""
    _check_limit(limit)
    if limit == 0:
        return []
    instant = _resolve_now(now)
    statement = (
        select(SpokenCard)
        .where(
            SpokenCard.user_id == user_id,
            SpokenCard.status == "active",
            SpokenCard.due_at.is_not(None),
            SpokenCard.due_at <= instant,
        )
        .order_by(SpokenCard.due_at.asc(), SpokenCard.id.asc())
        .limit(limit)
    )
    return list((await session.execute(statement)).scalars().all())


async def introduced_today(
    session: AsyncSession,
    user_id: int,
    *,
    now: datetime | None = None,
) -> int:
    """Cards whose **first** review happened on the current UTC day.

    The window is the UTC day: every persisted instant is UTC (ADR-006) and §3.6
    defines no learner-local day boundary for ``new_cards_per_day``.
    """
    instant = _resolve_now(now)
    day_start = instant.replace(hour=0, minute=0, second=0, microsecond=0)
    first_review = (
        select(
            SpokenReviewLog.card_id.label("card_id"),
            func.min(SpokenReviewLog.review_datetime_utc).label("first_review"),
        )
        .where(SpokenReviewLog.user_id == user_id)
        .group_by(SpokenReviewLog.card_id)
        .subquery()
    )
    statement = (
        select(func.count())
        .select_from(first_review)
        .where(
            first_review.c.first_review >= day_start,
            first_review.c.first_review < day_start + timedelta(days=1),
        )
    )
    return int((await session.execute(statement)).scalar_one())


async def next_new_count(
    session: AsyncSession,
    user_id: int,
    *,
    now: datetime | None = None,
) -> int:
    """How many still-unseen cards may be introduced today."""
    instant = _resolve_now(now)
    config = load_srs_config()
    used = await introduced_today(session, user_id, now=instant)
    return max(0, config.new_cards_per_day - used)


async def new_cards(
    session: AsyncSession,
    user_id: int,
    limit: int = DEFAULT_LIMIT,
    *,
    now: datetime | None = None,
) -> list[SpokenCard]:
    """Never-reviewed cards, capped by both ``limit`` and the daily budget.

    *Never reviewed* is defined by the append-only log, not by the JSON column:
    ``fsrs_state_json`` is a derived cache, and a card created with an explicit
    ``None`` holds JSON ``null`` (which ``IS NULL`` does not match) instead of SQL
    ``NULL``. Using the log keeps the queue and :func:`introduced_today` on the
    same definition.

    A card that :func:`due_cards` already returns (``active`` and due) is left out,
    so :func:`review_queue` never lists the same card twice.
    """
    _check_limit(limit)
    if limit == 0:
        return []
    instant = _resolve_now(now)
    budget = await next_new_count(session, user_id, now=instant)
    if budget == 0:
        return []
    reviewed = select(SpokenReviewLog.card_id).where(SpokenReviewLog.user_id == user_id)
    already_due = and_(
        SpokenCard.status == "active",
        SpokenCard.due_at.is_not(None),
        SpokenCard.due_at <= instant,
    )
    statement = (
        select(SpokenCard)
        .where(
            SpokenCard.user_id == user_id,
            SpokenCard.status.in_(REVIEWABLE_STATUSES),
            SpokenCard.id.not_in(reviewed),
            not_(already_due),
        )
        .order_by(SpokenCard.created_at.asc(), SpokenCard.id.asc())
        .limit(min(limit, budget))
    )
    return list((await session.execute(statement)).scalars().all())


async def review_queue(
    session: AsyncSession,
    user_id: int,
    limit: int = DEFAULT_LIMIT,
    *,
    now: datetime | None = None,
    include_new: bool = True,
) -> list[QueueItem]:
    """Due reviews first, then new cards up to the daily budget."""
    _check_limit(limit)
    instant = _resolve_now(now)
    items = [
        QueueItem(card=card, kind=QueueKind.REVIEW)
        for card in await due_cards(session, user_id, limit, now=instant)
    ]
    if include_new and len(items) < limit:
        fresh = await new_cards(session, user_id, limit - len(items), now=instant)
        items.extend(QueueItem(card=card, kind=QueueKind.NEW) for card in fresh)
    return items


def _check_mode(mode: str) -> str:
    if mode not in REVIEW_MODES:
        raise InvalidModeError(f"mode must be one of {REVIEW_MODES}, got {mode!r}")
    return mode


def _check_score(value: float | None, *, field: str) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidMetricError(f"{field} must be a number or null, got {value!r}")


def _check_latency(value: int | None) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidMetricError(f"recall_latency_ms must be an integer or null, got {value!r}")
    if value < 0:
        raise InvalidMetricError(f"recall_latency_ms must be >= 0, got {value}")


def _coerce_uuid(value: object) -> uuid.UUID | None:
    """UUID of ``value``, or ``None`` when it is not one."""
    if value is None:
        return None
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (AttributeError, TypeError, ValueError):
        return None


def _validate_metrics(
    *,
    pron_score: float | None,
    prosody_score: float | None,
    fluency_score: float | None,
    recall_latency_ms: int | None,
    heard_ipa: str | None,
    semantic_json: dict[str, Any] | None,
    is_override: bool,
    utterance_id: uuid.UUID | str | None,
) -> uuid.UUID | None:
    """Validate the metrics, returning the normalised ``utterance_id``."""
    _check_score(pron_score, field="pron_score")
    _check_score(prosody_score, field="prosody_score")
    _check_score(fluency_score, field="fluency_score")
    _check_latency(recall_latency_ms)
    if heard_ipa is not None and not isinstance(heard_ipa, str):
        raise InvalidMetricError(f"heard_ipa must be a string or null, got {heard_ipa!r}")
    if semantic_json is not None and not isinstance(semantic_json, dict):
        raise InvalidMetricError(
            f"semantic_json must be an object or null, got {type(semantic_json).__name__}"
        )
    if not isinstance(is_override, bool):
        raise InvalidMetricError(f"is_override must be a boolean, got {is_override!r}")
    utterance_uuid = _coerce_uuid(utterance_id)
    if utterance_id is not None and utterance_uuid is None:
        raise InvalidMetricError(f"utterance_id must be a uuid or null, got {utterance_id!r}")
    return utterance_uuid


async def _lock_card(
    session: AsyncSession,
    card_id: uuid.UUID | str,
    *,
    user_id: int | None,
) -> SpokenCard:
    card_uuid = _coerce_uuid(card_id)
    if card_uuid is None:
        raise CardNotFoundError(f"spoken card id {card_id!r} is not a uuid")
    statement = select(SpokenCard).where(SpokenCard.id == card_uuid).with_for_update()
    row = (await session.execute(statement)).scalar_one_or_none()
    if row is None or (user_id is not None and row.user_id != user_id):
        raise CardNotFoundError(f"spoken card {card_uuid} not found")
    return row


async def review(
    session: AsyncSession,
    card_id: uuid.UUID | str,
    rating: int,
    mode: str,
    *,
    user_id: int | None = None,
    pron_score: float | None = None,
    prosody_score: float | None = None,
    fluency_score: float | None = None,
    recall_latency_ms: int | None = None,
    heard_ipa: str | None = None,
    semantic_json: dict[str, Any] | None = None,
    is_override: bool = False,
    utterance_id: uuid.UUID | str | None = None,
    now: datetime | None = None,
    commit: bool = True,
) -> ReviewOutcome:
    """Record one spoken review: append the log, reschedule, activate.

    ``user_id`` is optional but recommended: when given, a card of another user is
    reported as :class:`CardNotFoundError` (no existence leak).

    ``commit=False`` leaves the transaction to the caller (a batch in T3.5); in
    that case ``review.logged`` is **not** published — call
    :func:`publish_review_logged` after committing so consumers never see an
    event for a rollback.
    """
    instant = _resolve_now(now)
    rating_value = to_rating(rating)
    _check_mode(mode)
    utterance_uuid = _validate_metrics(
        pron_score=pron_score,
        prosody_score=prosody_score,
        fluency_score=fluency_score,
        recall_latency_ms=recall_latency_ms,
        heard_ipa=heard_ipa,
        semantic_json=semantic_json,
        is_override=is_override,
        utterance_id=utterance_id,
    )

    row = await _lock_card(session, card_id, user_id=user_id)
    if row.status in FROZEN_STATUSES:
        raise CardNotReviewableError(
            f"spoken card {row.id} is {row.status}; reactivate it before reviewing"
        )

    was_new = is_new(row)
    engine = build_scheduler(
        desired_retention=desired_retention_of(row),
        parameters=await load_active_parameters(session, row.user_id),
    )
    scheduled, _fsrs_log = schedule(load_card(row), rating_value, instant, scheduler=engine)
    store_state(row, scheduled)
    if row.status == "proposed":
        row.status = "active"

    log = SpokenReviewLog(
        card_id=row.id,
        user_id=row.user_id,
        rating=int(rating_value),
        mode=mode,
        pron_score=pron_score,
        prosody_score=prosody_score,
        fluency_score=fluency_score,
        recall_latency_ms=recall_latency_ms,
        heard_ipa=heard_ipa,
        semantic_json=semantic_json,
        is_override=is_override,
        utterance_id=utterance_uuid,
        review_datetime_utc=instant,
    )
    session.add(log)
    await session.flush()

    outcome = ReviewOutcome(
        card_id=row.id,
        log_id=int(log.id),
        rating=int(rating_value),
        mode=mode,
        status=row.status,
        state=state_name(row),
        due_at=scheduled.due,
        interval_seconds=(scheduled.due - instant).total_seconds(),
        stability=scheduled.stability,
        difficulty=scheduled.difficulty,
        was_new=was_new,
    )
    if commit:
        await session.commit()
        await publish_review_logged(outcome)
    return outcome


async def publish_review_logged(outcome: ReviewOutcome) -> str | None:
    """Publish ``review.logged`` (producer ``srs``, consumers ``cefr``/``reinjection``).

    Best effort by design: the append-only log and the card state are already
    committed and are the source of truth, so a bus outage must not fail the
    learner's review. The failure is logged, never silent.
    """
    payload = {
        "log_id": outcome.log_id,
        "card_id": str(outcome.card_id),
        "mode": outcome.mode,
    }
    try:
        return await get_bus().publish(REVIEW_LOGGED_EVENT, str(outcome.log_id), payload)
    except Exception as error:  # noqa: BLE001 - a review must survive a bus outage
        logger.warning(
            "could not publish %s for log %s: %s", REVIEW_LOGGED_EVENT, outcome.log_id, error
        )
        return None


__all__ = [
    "DEFAULT_LIMIT",
    "FROZEN_STATUSES",
    "QueueItem",
    "QueueKind",
    "REVIEW_LOGGED_EVENT",
    "REVIEW_MODES",
    "ReviewOutcome",
    "due_cards",
    "introduced_today",
    "new_cards",
    "next_new_count",
    "publish_review_logged",
    "review",
    "review_queue",
]

"""Service functions for the review API (ROADMAP §3.7, §7 T3.2).

``GET /reviews/due`` and ``POST /reviews/{card_id}`` (T4.3, ``app/ext/api/reviews.py``)
are thin HTTP wrappers around these three functions plus
:func:`app.ext.srs.queue.publish_review_logged`; keeping them here means the
routing layer never builds a scheduler, parses a config value or touches
``fsrs_state_json``.

Signatures are stable on purpose: they are the contract between T3.2 and the
review/studio tasks (T4.3, T6.1, T6.2) that produce the ``rating``.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.db.models import SpokenCard
from app.ext.srs.queue import DEFAULT_LIMIT, QueueItem, ReviewOutcome, review_queue
from app.ext.srs.queue import next_new_count as _next_new_count
from app.ext.srs.queue import review as _review


async def get_due(
    session: AsyncSession,
    user_id: int,
    limit: int = DEFAULT_LIMIT,
    *,
    now: datetime | None = None,
    include_new: bool = True,
) -> list[QueueItem]:
    """The review queue for ``GET /reviews/due?limit=``.

    Due reviews come first (ordered by ``due_at``), then never-seen cards while
    the daily new-card budget of ``flags.yaml['srs']`` lasts.
    """
    return await review_queue(session, user_id, limit, now=now, include_new=include_new)


async def next_new_count(
    session: AsyncSession,
    user_id: int,
    *,
    now: datetime | None = None,
) -> int:
    """Remaining new cards for today (the UI shows it next to the queue)."""
    return await _next_new_count(session, user_id, now=now)


async def log_review(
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
    """Record a review for ``POST /reviews/{card_id}`` and reschedule the card.

    ``rating`` is the 1–4 FSRS grade produced by ``content/rubrics/review_rubric.yaml``
    (T6.2) or chosen by the learner; ``mode`` is one of
    ``active_drill · shadowing_take · spontaneous_live · anki_mobile`` (§3.5).
    """
    return await _review(
        session,
        card_id,
        rating,
        mode,
        user_id=user_id,
        pron_score=pron_score,
        prosody_score=prosody_score,
        fluency_score=fluency_score,
        recall_latency_ms=recall_latency_ms,
        heard_ipa=heard_ipa,
        semantic_json=semantic_json,
        is_override=is_override,
        utterance_id=utterance_id,
        now=now,
        commit=commit,
    )


async def get_card(session: AsyncSession, card_id: uuid.UUID | str) -> SpokenCard | None:
    """One card by id, for the accept/edit flow of T4.4 (``PATCH /cards/{id}``)."""
    try:
        card_uuid = card_id if isinstance(card_id, uuid.UUID) else uuid.UUID(str(card_id))
    except (TypeError, ValueError):
        return None
    return await session.get(SpokenCard, card_uuid)


__all__ = ["get_card", "get_due", "log_review", "next_new_count"]

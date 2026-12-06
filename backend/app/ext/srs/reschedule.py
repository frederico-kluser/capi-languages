"""Replay the existing cards of a preset when its FSRS-6 weights change (T8.1, #19).

ROADMAP §7 **T8.1** versions the learned weights in ``ep.fsrs_parameters`` and
ADR-046 promotes a candidate only on a strictly better held-out log-loss.  Until
issue #19 a promotion changed *future* reviews only: every card kept the state it
had been scheduled with under the previous weights, so a preset's ``due_at`` grid
mixed two parameter versions.  This module is the missing step — it replays each
card's append-only history with the weights that just became active.

What is replayed
----------------
* ``spoken``: every ``ep.spoken_cards`` row of the user with a stored
  ``fsrs_state_json``, against its ``ep.spoken_review_logs`` rows ordered by
  ``review_datetime_utc``;
* ``words`` (ADR-011): every ``ep.words`` row with a stored ``fsrs_state_json``,
  against its ``ep.word_review_logs`` rows.

The history is the evidence: every log row advanced the stored state when it was
appended (including manual overrides and ``shadowing_take`` rows), so the replay
consumes *all* of them, exactly as :func:`app.ext.srs.queue.review` did.  The card
is rebuilt with the existing ``load_card`` / ``load_word_card`` helpers — the state
rules are never duplicated here — and replayed through
:func:`app.ext.srs.scheduler.build_replay_scheduler` (production learning steps,
fuzzing off) with ``Scheduler.reschedule_card``.  A per-card retention target
(``spoken_cards.desired_retention``) is honoured, matching the review path.

What is never written
---------------------
Review logs are append-only (§3.5): the replay only reads them.  ``status``,
``tags`` and the content columns are untouched, so a suspended/archived card is
replayed (for when it is reactivated) and a proposed card stays proposed.  Only
``fsrs_state_json`` and the indexed ``due_at`` are persisted, through the same
``store_state`` / ``store_word_card`` helpers the review path uses, so
``due_at == fsrs_state_json["due"]`` by construction.

Failure policy
--------------
One card can never undo an activation: the plan is built card by card and a card
without review logs is *skipped* (its state cannot be derived from nothing) while
a card whose stored state or logs are unreadable is logged, counted as *failed*
and left untouched.  ``dry_run`` builds and counts the plan without writing a
single row.  The writes are applied after the whole plan is built, in the caller's
unit of work — the activation paths wrap this call in a SAVEPOINT, so an
unexpected database failure discards the replay but keeps the promotion.
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from fsrs import Card
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.db.models import SpokenCard, SpokenReviewLog, Word, WordReviewLog
from app.ext.srs.cards import desired_retention_of, load_card, store_state
from app.ext.srs.scheduler import (
    DEFAULT_WEIGHTS,
    SrsConfig,
    build_replay_scheduler,
    check_preset,
    load_active_parameters,
    load_srs_config,
    to_review_log,
)
from app.ext.words.rating import load_word_card, store_word_card

logger = logging.getLogger(__name__)

#: Reason of a card whose history is empty: the stored state cannot be re-derived.
REASON_NO_LOGS = "no-review-logs"

#: Reason of a card whose ``fsrs_state_json`` / retention cannot be interpreted.
REASON_INVALID_CARD_STATE = "invalid-card-state"

#: Reason of a review log row that is not a valid py-fsrs input (rating/instant).
REASON_INVALID_REVIEW_LOG = "invalid-review-log"

#: Reason of a card the state machine could not replay (for example an id mismatch).
REASON_REPLAY_FAILED = "replay-failed"


@dataclass(frozen=True, slots=True)
class RescheduleReport:
    """What one ``(user, preset)`` replay did.

    ``rescheduled`` counts the cards whose ``fsrs_state_json`` + ``due_at`` were
    written (or, in a dry run, would be written); ``rescheduled + skipped +
    failed == scanned``.  ``reasons`` counts the cards per reason key, so an
    operator can tell "nothing to replay" from "the state is corrupt".
    """

    user_id: int
    preset: str
    scanned: int = 0
    rescheduled: int = 0
    skipped: int = 0
    failed: int = 0
    reasons: Mapping[str, int] = field(default_factory=dict)
    weights: tuple[float, ...] = ()
    dry_run: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "preset": self.preset,
            "dry_run": self.dry_run,
            "scanned": self.scanned,
            "rescheduled": self.rescheduled,
            "skipped": self.skipped,
            "failed": self.failed,
            "reasons": dict(self.reasons),
            "weights": [float(weight) for weight in self.weights],
        }


async def reschedule_preset(
    session: AsyncSession,
    user_id: int,
    preset: str = "spoken",
    *,
    weights: Sequence[float] | None = None,
    dry_run: bool = False,
    config: SrsConfig | None = None,
) -> RescheduleReport:
    """Replay one ``(user, preset)`` grid with the active (or given) weights.

    ``weights=None`` applies the current active version of the preset and falls
    back to the library defaults when the preset has none — the CLI ``reschedule``
    subcommand uses that to re-sync the cards after a data repair without
    activating anything.  ``dry_run=True`` counts the plan and writes nothing.

    Per-card failures never raise: they are logged and counted, and the rest of
    the preset is still replayed.
    """
    check_preset(preset)
    settings = config if config is not None else load_srs_config()
    applied = await _applied_weights(session, user_id, preset, weights)
    # Built once up front: this validates the 21 weights before a card is touched.
    default_engine = build_replay_scheduler(applied, config=settings)
    if preset == "spoken":
        rows: list[Any] = await _spoken_cards(session, user_id)
        grouped: Mapping[uuid.UUID, Sequence[Any]] = await _spoken_logs(session, user_id)
    else:
        rows = await _word_rows(session, user_id)
        grouped = await _word_logs(session, user_id)

    scanned = len(rows)
    reasons: dict[str, int] = defaultdict(int)
    skipped = 0
    failed = 0
    plan: list[tuple[Any, Card]] = []
    for row in rows:
        stored_logs = grouped.get(row.id, ())
        if not stored_logs:
            skipped += 1
            reasons[REASON_NO_LOGS] += 1
            logger.warning(
                "reschedule: user %s preset %s card %s has no review logs; state kept",
                user_id,
                preset,
                row.id,
            )
            continue
        try:
            if preset == "spoken":
                card = load_card(row)
                engine = build_replay_scheduler(
                    applied,
                    config=settings,
                    desired_retention=desired_retention_of(row),
                )
            else:
                card = load_word_card(row)
                engine = default_engine
        except Exception as error:  # noqa: BLE001 - one card must not stop the preset
            failed += 1
            reasons[REASON_INVALID_CARD_STATE] += 1
            logger.warning(
                "reschedule: user %s preset %s card %s has an unreadable state: %s",
                user_id,
                preset,
                row.id,
                error,
            )
            continue
        try:
            review_logs = [
                to_review_log(
                    item.card_id if preset == "spoken" else item.word_id,
                    int(item.rating),
                    item.review_datetime_utc,
                )
                for item in stored_logs
            ]
        except Exception as error:  # noqa: BLE001 - one card must not stop the preset
            failed += 1
            reasons[REASON_INVALID_REVIEW_LOG] += 1
            logger.warning(
                "reschedule: user %s preset %s card %s has an unreadable review log: %s",
                user_id,
                preset,
                row.id,
                error,
            )
            continue
        try:
            scheduled = engine.reschedule_card(card, review_logs)
        except Exception as error:  # noqa: BLE001 - one card must not stop the preset
            failed += 1
            reasons[REASON_REPLAY_FAILED] += 1
            logger.warning(
                "reschedule: user %s preset %s card %s could not be replayed: %s",
                user_id,
                preset,
                row.id,
                error,
            )
            continue
        plan.append((row, scheduled))

    if not dry_run and plan:
        for row, scheduled in plan:
            if preset == "spoken":
                store_state(row, scheduled)
            else:
                store_word_card(row, scheduled)
        await session.flush()

    report = RescheduleReport(
        user_id=user_id,
        preset=preset,
        scanned=scanned,
        rescheduled=len(plan),
        skipped=skipped,
        failed=failed,
        reasons=dict(reasons),
        weights=tuple(float(weight) for weight in applied),
        dry_run=dry_run,
    )
    logger.info(
        "reschedule: user %s preset %s scanned=%d rescheduled=%d skipped=%d failed=%d "
        "dry_run=%s",
        user_id,
        preset,
        report.scanned,
        report.rescheduled,
        report.skipped,
        report.failed,
        dry_run,
    )
    return report


async def _applied_weights(
    session: AsyncSession,
    user_id: int,
    preset: str,
    weights: Sequence[float] | None,
) -> tuple[float, ...]:
    """The weights to replay with: explicit, else the active version, else defaults."""
    if weights is not None:
        return tuple(float(weight) for weight in weights)
    active = await load_active_parameters(session, user_id, preset=preset)
    if active is None:
        logger.info(
            "reschedule: user %s preset %s has no active version; replaying with the "
            "library defaults",
            user_id,
            preset,
        )
        return DEFAULT_WEIGHTS
    return active


async def _spoken_cards(session: AsyncSession, user_id: int) -> list[SpokenCard]:
    """Cards of the user that carry a stored state.

    The filter lives in Python on purpose: ``fsrs_state_json`` can hold the JSON
    literal ``null`` (a card created with an explicit ``None``), which SQL ``IS
    NOT NULL`` would not exclude.
    """
    statement = (
        select(SpokenCard)
        .where(SpokenCard.user_id == user_id)
        .order_by(SpokenCard.created_at.asc(), SpokenCard.id.asc())
    )
    rows = (await session.execute(statement)).scalars().all()
    return [row for row in rows if row.fsrs_state_json]


async def _word_rows(session: AsyncSession, user_id: int) -> list[Word]:
    """Words of the user that carry a stored state (same JSON-null caveat)."""
    statement = (
        select(Word)
        .where(Word.user_id == user_id)
        .order_by(Word.created_at.asc(), Word.id.asc())
    )
    rows = (await session.execute(statement)).scalars().all()
    return [row for row in rows if row.fsrs_state_json]


async def _spoken_logs(
    session: AsyncSession, user_id: int
) -> dict[uuid.UUID, list[SpokenReviewLog]]:
    """The append-only spoken logs of the user, grouped by card, newest last."""
    statement = (
        select(SpokenReviewLog)
        .where(SpokenReviewLog.user_id == user_id)
        .order_by(
            SpokenReviewLog.card_id,
            SpokenReviewLog.review_datetime_utc,
            SpokenReviewLog.id,
        )
    )
    grouped: dict[uuid.UUID, list[SpokenReviewLog]] = defaultdict(list)
    for row in (await session.execute(statement)).scalars():
        grouped[row.card_id].append(row)
    return dict(grouped)


async def _word_logs(
    session: AsyncSession, user_id: int
) -> dict[uuid.UUID, list[WordReviewLog]]:
    """The append-only word logs of the user, grouped by word, newest last."""
    statement = (
        select(WordReviewLog)
        .where(WordReviewLog.user_id == user_id)
        .order_by(
            WordReviewLog.word_id,
            WordReviewLog.review_datetime_utc,
            WordReviewLog.id,
        )
    )
    grouped: dict[uuid.UUID, list[WordReviewLog]] = defaultdict(list)
    for row in (await session.execute(statement)).scalars():
        grouped[row.word_id].append(row)
    return dict(grouped)


__all__ = [
    "REASON_INVALID_CARD_STATE",
    "REASON_INVALID_REVIEW_LOG",
    "REASON_NO_LOGS",
    "REASON_REPLAY_FAILED",
    "RescheduleReport",
    "reschedule_preset",
]

"""Ranking of the learned words (ROADMAP §4.5, §7 T4.6).

The **Ranking** screen of §4.5 lists the bank ordered by mastery and groups it in
four tiers whose boundaries are canonical configuration, not code:

* **Dominada** (``mastered``) — stability ≥ ``word_game.tiers_stability_days.mastered``
  (21 days);
* **Consolidando** (``consolidating``) — between the two thresholds (3–21 days);
* **Aprendendo** (``learning``) — stability below ``…​.learning`` (3 days);
* **Nova** (``new``) — never played.

Each row carries the three signals §4.5 names — FSRS stability, accuracy over the
last :data:`ACCURACY_WINDOW` appearances and the median reaction time — and the
top of the screen gets the counters plus the personal records (words per minute,
best streak, median reaction time).  The counts come from the append-only logs of
§3.5 (``ep.word_review_logs``, ``ep.word_game_answers``), so nothing here can make
history disagree with itself.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core.clock import utcnow
from app.ext.db.models import Word, WordGameAnswer, WordGameSession, WordReviewLog
from app.ext.srs.cards import as_utc, require_utc
from app.ext.words import bank
from app.ext.words.selection import (
    STEPS,
    TIER_CONSOLIDATING,
    TIER_LEARNING,
    TIER_MASTERED,
    TIER_NEW,
    WordGameConfig,
    WordState,
    load_config,
)

logger = logging.getLogger("app.ext.words.ranking")

#: How many appearances the per-word accuracy looks at (§4.5: "últimas 10").
ACCURACY_WINDOW: Final = 10

#: How many answers the per-word median reaction time looks at (two per appearance).
RT_WINDOW: Final = 20

#: How many recent answers feed the global median of the records.
RECORD_SAMPLES: Final = 1_000

#: Order of the tiers in the list, best first (§4.5).
TIER_ORDER: Final[tuple[str, ...]] = (
    TIER_MASTERED,
    TIER_CONSOLIDATING,
    TIER_LEARNING,
    TIER_NEW,
)

#: A word below this accuracy is worth a look ("quais precisam de atenção").
ATTENTION_ACCURACY: Final = 0.5

#: How many flags "needs attention" may return.
ATTENTION_LIMIT: Final = 5


def tier_for(stability: float | None, *, config: WordGameConfig | None = None) -> str:
    """Tier of one word from its stability in days (§4.5, ``tiers_stability_days``)."""
    active = config or load_config()
    if stability is None:
        return TIER_NEW
    if stability < active.learning_days:
        return TIER_LEARNING
    if stability < active.mastered_days:
        return TIER_CONSOLIDATING
    return TIER_MASTERED


def accuracy_of(ratings: Iterable[int]) -> float | None:
    """Share of correct appearances (``rating`` above *Again*, §4.5)."""
    values = [int(rating) for rating in ratings]
    if not values:
        return None
    return round(sum(1 for rating in values if rating > 1) / len(values), 3)


def median(values: Iterable[float]) -> float | None:
    """Median of a list of numbers (``None`` when it is empty)."""
    ordered = sorted(float(value) for value in values)
    if not ordered:
        return None
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2.0


@dataclass(frozen=True, slots=True)
class WordRank:
    """One row of the Ranking screen (§4.5)."""

    word_id: uuid.UUID
    term: str
    translation_main: str | None
    ipa: str | None
    pos: str | None
    status: str
    tier: str
    stability_days: float | None
    accuracy: float | None
    appearances: int
    median_rt_ms: int | None
    due_at: datetime | None
    audio_voices: int

    def public(self) -> dict[str, Any]:
        """JSON-friendly shape for ``GET /words/ranking``."""
        return {
            "word_id": str(self.word_id),
            "term": self.term,
            "translation_main": self.translation_main,
            "ipa": self.ipa,
            "pos": self.pos,
            "status": self.status,
            "tier": self.tier,
            "stability_days": self.stability_days,
            "accuracy": self.accuracy,
            "appearances": self.appearances,
            "median_rt_ms": self.median_rt_ms,
            "due_at": None
            if self.due_at is None
            else as_utc(self.due_at).isoformat().replace("+00:00", "Z"),
            "audio_voices": self.audio_voices,
        }


@dataclass(frozen=True, slots=True)
class Records:
    """Personal records of §4.5: words per minute, best streak, median reaction."""

    sessions: int = 0
    words_correct: int = 0
    minutes_played: float = 0.0
    words_per_minute: float | None = None
    best_streak: int = 0
    median_rt_ms: int | None = None

    def public(self) -> dict[str, Any]:
        """JSON-friendly shape for the API."""
        return {
            "sessions": self.sessions,
            "words_correct": self.words_correct,
            "minutes_played": round(self.minutes_played, 2),
            "words_per_minute": self.words_per_minute,
            "best_streak": self.best_streak,
            "median_rt_ms": self.median_rt_ms,
        }


@dataclass(frozen=True, slots=True)
class RankingReport:
    """The whole Ranking screen: rows, tier counters, records and flags."""

    items: tuple[WordRank, ...]
    counts: Mapping[str, int]
    records: Records
    needs_attention: tuple[uuid.UUID, ...]
    generated_at: datetime

    def public(self) -> dict[str, Any]:
        """JSON-friendly shape for ``GET /words/ranking``."""
        return {
            "items": [item.public() for item in self.items],
            "counts": dict(self.counts),
            "records": self.records.public(),
            "needs_attention": [str(word_id) for word_id in self.needs_attention],
            "generated_at": as_utc(self.generated_at).isoformat().replace("+00:00", "Z"),
        }


async def build_ranking(
    session: AsyncSession,
    user_id: int,
    *,
    now: datetime | None = None,
    limit: int = 200,
    config: WordGameConfig | None = None,
) -> RankingReport:
    """Build the Ranking screen of ``user_id`` (§4.5).

    ``limit`` caps how many words are returned (the counters always describe the
    whole bank, so the top of the screen stays true on a large bank).
    """
    active = config or load_config()
    instant = require_utc(now, field="ranking instant") if now is not None else utcnow()
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError(f"limit must be a positive integer, got {limit!r}")

    words = await _load_bank(session, user_id)
    ratings = await _recent_ratings(session, [word.id for word in words])
    reaction_times = await _recent_reaction_times(session, [word.id for word in words])
    records = await _records(session, user_id)

    entries: list[WordRank] = []
    counts: dict[str, int] = {tier: 0 for tier in TIER_ORDER}
    for word in words:
        state = WordState.from_word(word)
        tier = state.tier(active)
        counts[tier] = counts.get(tier, 0) + 1
        word_ratings = ratings.get(word.id, ())
        rts = reaction_times.get(word.id, ())
        entries.append(
            WordRank(
                word_id=word.id,
                term=word.term,
                translation_main=word.translation_main,
                ipa=word.ipa,
                pos=word.pos,
                status=word.status,
                tier=tier,
                stability_days=_round(state.stability),
                accuracy=accuracy_of(word_ratings),
                appearances=len(word_ratings),
                median_rt_ms=_to_int(median(rts)),
                due_at=word.due_at,
                audio_voices=_voices(word.audio_json),
            )
        )

    entries.sort(key=_sort_key)
    attention = [
        entry.word_id
        for entry in entries
        if entry.accuracy is not None
        and entry.appearances >= 3
        and entry.accuracy <= ATTENTION_ACCURACY
    ][:ATTENTION_LIMIT]
    return RankingReport(
        items=tuple(entries[:limit]),
        counts=counts,
        records=records,
        needs_attention=tuple(attention),
        generated_at=instant,
    )


def _sort_key(entry: WordRank) -> tuple[int, float, float, float, str]:
    """Order by mastery: tier, stability, accuracy over the last 10, reaction time."""
    return (
        TIER_ORDER.index(entry.tier) if entry.tier in TIER_ORDER else len(TIER_ORDER),
        -(entry.stability_days or 0.0),
        -(entry.accuracy or 0.0),
        entry.median_rt_ms if entry.median_rt_ms is not None else float("inf"),
        entry.term,
    )


def _round(value: float | None) -> float | None:
    return None if value is None else round(float(value), 2)


def _to_int(value: float | None) -> int | None:
    return None if value is None else int(round(value))


def _voices(audio_json: object) -> int:
    """How many voices the word was rendered with (``ep.words.audio_json``)."""
    if not isinstance(audio_json, list):
        return 0
    voices = {
        entry.get("voice")
        for entry in audio_json
        if isinstance(entry, Mapping) and entry.get("voice")
    }
    return len(voices)


async def _load_bank(session: AsyncSession, user_id: int) -> list[Word]:
    """Every word of the learner except the archived ones (§4.5 ranking)."""
    result = await session.execute(
        select(Word)
        .where(Word.user_id == user_id, Word.status != bank.STATUS_ARCHIVED)
        .order_by(Word.term_norm)
    )
    return list(result.scalars().all())


async def _recent_ratings(
    session: AsyncSession, word_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, tuple[int, ...]]:
    """The last ``ACCURACY_WINDOW`` grades of each word, newest first."""
    if not word_ids:
        return {}
    ranked = func.row_number().over(
        partition_by=WordReviewLog.word_id,
        order_by=(WordReviewLog.review_datetime_utc.desc(), WordReviewLog.id.desc()),
    )
    window = (
        select(
            WordReviewLog.word_id.label("word_id"),
            WordReviewLog.rating.label("rating"),
            ranked.label("position"),
        )
        .where(WordReviewLog.word_id.in_(list(word_ids)))
        .subquery()
    )
    rows = await session.execute(
        select(window.c.word_id, window.c.rating)
        .where(window.c.position <= ACCURACY_WINDOW)
        .order_by(window.c.word_id, window.c.position)
    )
    collected: dict[uuid.UUID, list[int]] = {}
    for word_id, rating in rows.all():
        collected.setdefault(word_id, []).append(int(rating))
    return {word_id: tuple(values) for word_id, values in collected.items()}


async def _recent_reaction_times(
    session: AsyncSession, word_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, tuple[int, ...]]:
    """The last ``RT_WINDOW`` measured steps of each word.

    Only the two playable steps count: the optional ``pronounce`` row of T6.5 has
    its own (indicative) timing and is not a word-game reaction time.
    """
    if not word_ids:
        return {}
    ranked = func.row_number().over(
        partition_by=WordGameAnswer.word_id,
        order_by=(WordGameAnswer.answered_at.desc(), WordGameAnswer.id.desc()),
    )
    window = (
        select(
            WordGameAnswer.word_id.label("word_id"),
            WordGameAnswer.rt_ms.label("rt_ms"),
            ranked.label("position"),
        )
        .where(WordGameAnswer.word_id.in_(list(word_ids)), WordGameAnswer.step.in_(STEPS))
        .subquery()
    )
    rows = await session.execute(
        select(window.c.word_id, window.c.rt_ms)
        .where(window.c.position <= RT_WINDOW, window.c.rt_ms.is_not(None))
        .order_by(window.c.word_id, window.c.position)
    )
    collected: dict[uuid.UUID, list[int]] = {}
    for word_id, rt_ms in rows.all():
        collected.setdefault(word_id, []).append(int(rt_ms))
    return {word_id: tuple(values) for word_id, values in collected.items()}


async def _records(session: AsyncSession, user_id: int) -> Records:
    """Personal records of §4.5 from the closed sessions and the answer log."""
    sessions = list(
        (
            await session.execute(
                select(WordGameSession).where(
                    WordGameSession.user_id == user_id,
                    WordGameSession.ended_at.is_not(None),
                )
            )
        )
        .scalars()
        .all()
    )
    minutes = sum(
        max((as_utc(row.ended_at) - as_utc(row.started_at)).total_seconds() / 60.0, 0.0)
        for row in sessions
        if row.ended_at is not None
    )
    correct = sum(int(row.words_correct or 0) for row in sessions)
    best = max((int(row.best_streak or 0) for row in sessions), default=0)
    samples = [
        int(value)
        for value in (
            await session.execute(
                select(WordGameAnswer.rt_ms)
                .join(WordGameSession, WordGameAnswer.session_id == WordGameSession.id)
                .where(
                    WordGameSession.user_id == user_id,
                    WordGameAnswer.step.in_(STEPS),
                    WordGameAnswer.rt_ms.is_not(None),
                )
                .order_by(WordGameAnswer.id.desc())
                .limit(RECORD_SAMPLES)
            )
        )
        .scalars()
        .all()
        if value is not None
    ]
    return Records(
        sessions=len(sessions),
        words_correct=correct,
        minutes_played=minutes,
        words_per_minute=round(correct / minutes, 2) if minutes > 0 else None,
        best_streak=best,
        median_rt_ms=_to_int(median(samples)),
    )


__all__ = [
    "ACCURACY_WINDOW",
    "ATTENTION_ACCURACY",
    "ATTENTION_LIMIT",
    "RECORD_SAMPLES",
    "RT_WINDOW",
    "TIER_ORDER",
    "RankingReport",
    "Records",
    "WordRank",
    "accuracy_of",
    "build_ranking",
    "median",
    "tier_for",
]

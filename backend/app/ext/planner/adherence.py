"""Real minutes per strand and the weekly adherence metric (ROADMAP §7 T7.1).

The planner records what was **actually** practiced, per strand, from the data the
other tasks already persist — never from what the plan asked for:

* ``ep.voice_sessions`` — a session is attributed to its ``kind`` (role-play and
  conversations are production, 4/3/2 is fluency, reviews and drills are study,
  a daily episode is input), using ``ended_at - started_at``;
* ``ep.word_game_sessions`` — study minutes of a word-game match;
* ``ep.activities`` — a completed activity contributes its reported
  ``minutes_spent`` when it has one, else its ``estimated_minutes``. Activity
  types that already have a measured session (4/3/2, role-play, word game) are
  skipped unless the item was *offline/human* practice, so a session is never
  counted twice.

The weekly metric compares the recorded distribution with the 25/25/25/25 target
of ``flags.yaml['daily_plan']`` and flags a strand outside ``tolerance_pp``; the
pace ratio (``adherence_pct``) compares the minutes with the elapsed days.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core.clock import utcnow
from app.ext.db.models import Activity, VoiceSession, WordGameSession
from app.ext.planner.balance import target_week_minutes
from app.ext.planner.config import PlanConfig
from app.ext.planner.contracts import (
    STRANDS,
    AdherenceRecord,
    StrandAdherence,
    WeekAdherence,
    WeekStreak,
)

logger = logging.getLogger(__name__)

#: ``ep.voice_sessions.kind`` -> strand of the practice (ROADMAP §3.5, §4.4).
SESSION_STRAND: dict[str, str] = {
    "conversation": "output",
    "roleplay": "output",
    "four_three_two": "fluency",
    "review": "study",
    "drill": "study",
    "human_upload": "output",
    "episode": "input",
}

#: ``ep.activities.type`` whose real time already comes from a measured session.
SESSION_BACKED_TYPES: frozenset[str] = frozenset(
    {"four_three_two", "pragmatics_roleplay", "word_game"}
)

#: A day cannot have more recorded practice than there are minutes in it.
MAX_MINUTES_PER_DAY = 24.0 * 60.0

#: How far back the streak looks for its "best" run (documented, not a target).
STREAK_WINDOW_DAYS = 180


def _as_utc(value: datetime | None) -> datetime | None:
    """UTC instant of a column value (SQLite round-trips naive timestamps)."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _minutes_between(start: datetime | None, end: datetime | None) -> float:
    begin = _as_utc(start)
    finish = _as_utc(end)
    if begin is None or finish is None:
        return 0.0
    minutes = (finish - begin).total_seconds() / 60.0
    return max(0.0, min(minutes, MAX_MINUTES_PER_DAY))


def _window(day: date) -> tuple[datetime, datetime]:
    start = datetime(day.year, day.month, day.day, tzinfo=UTC)
    return start, start + timedelta(days=1)


def _empty_minutes() -> dict[str, float]:
    return {strand: 0.0 for strand in STRANDS}


def _record(
    day: date,
    minutes: dict[str, float],
    *,
    now: datetime,
    sources: dict[str, int],
) -> AdherenceRecord:
    rounded = {strand: round(minutes.get(strand, 0.0), 1) for strand in STRANDS}
    return AdherenceRecord(
        day=day,
        minutes=rounded,
        total_minutes=round(sum(rounded.values()), 1),
        computed_at=now,
        sources=sources,
    )


async def _voice_session_records(
    session: AsyncSession, user_id: int, *, start: datetime, end: datetime
) -> tuple[dict[date, dict[str, float]], dict[date, int]]:
    statement = select(VoiceSession).where(
        VoiceSession.user_id == user_id,
        VoiceSession.started_at >= start,
        VoiceSession.started_at < end,
    )
    rows = list((await session.execute(statement)).scalars().all())
    minutes: dict[date, dict[str, float]] = {}
    counts: dict[date, int] = {}
    for row in rows:
        started = _as_utc(row.started_at)
        if started is None:  # pragma: no cover - started_at is NOT NULL
            continue
        strand = SESSION_STRAND.get(row.kind)
        if strand is None:  # pragma: no cover - the CHECK constraint blocks it
            logger.debug("voice session %s has unknown kind %r", row.id, row.kind)
            continue
        day = started.date()
        bucket = minutes.setdefault(day, _empty_minutes())
        bucket[strand] += _minutes_between(row.started_at, row.ended_at)
        counts[day] = counts.get(day, 0) + 1
    return minutes, counts


async def _word_game_records(
    session: AsyncSession, user_id: int, *, start: datetime, end: datetime
) -> tuple[dict[date, dict[str, float]], dict[date, int]]:
    statement = select(WordGameSession).where(
        WordGameSession.user_id == user_id,
        WordGameSession.started_at >= start,
        WordGameSession.started_at < end,
    )
    rows = list((await session.execute(statement)).scalars().all())
    minutes: dict[date, dict[str, float]] = {}
    counts: dict[date, int] = {}
    for row in rows:
        started = _as_utc(row.started_at)
        if started is None or row.ended_at is None:
            continue
        day = started.date()
        minutes.setdefault(day, _empty_minutes())["study"] += _minutes_between(
            row.started_at, row.ended_at
        )
        counts[day] = counts.get(day, 0) + 1
    return minutes, counts


def _activity_contributes_minutes(activity: Activity) -> bool:
    """Whether a completed activity is a real-time source of its own."""
    payload = activity.payload_json if isinstance(activity.payload_json, dict) else {}
    human = payload.get("mode") in {"human", "offline"}
    return not (activity.type in SESSION_BACKED_TYPES and not human)


def _activity_minutes(activity: Activity) -> float:
    result = activity.result_json if isinstance(activity.result_json, dict) else {}
    spent = result.get("minutes_spent")
    if isinstance(spent, bool) or not isinstance(spent, (int, float)):
        spent = None
    if spent is not None:
        return max(0.0, min(float(spent), MAX_MINUTES_PER_DAY))
    return float(activity.estimated_minutes or 0)


async def _activity_records(
    session: AsyncSession, user_id: int, *, start: datetime, end: datetime
) -> tuple[dict[date, dict[str, float]], dict[date, int]]:
    statement = select(Activity).where(
        Activity.user_id == user_id,
        Activity.status == "done",
        Activity.completed_at.is_not(None),
        Activity.completed_at >= start,
        Activity.completed_at < end,
    )
    rows = list((await session.execute(statement)).scalars().all())
    minutes: dict[date, dict[str, float]] = {}
    counts: dict[date, int] = {}
    for row in rows:
        if not _activity_contributes_minutes(row):
            continue
        completed = _as_utc(row.completed_at)
        if completed is None:  # pragma: no cover - filtered above
            continue
        strand = row.strand if row.strand in STRANDS else "study"
        day = completed.date()
        minutes.setdefault(day, _empty_minutes())[strand] += _activity_minutes(row)
        counts[day] = counts.get(day, 0) + 1
    return minutes, counts


async def records_between(
    session: AsyncSession,
    user_id: int,
    *,
    start: date,
    end: date,
    now: datetime | None = None,
) -> dict[date, AdherenceRecord]:
    """Real per-strand minutes of every UTC day in ``[start, end)``."""
    if end <= start:
        return {}
    first, _ = _window(start)
    _, last = _window(end - timedelta(days=1))
    instant = now or utcnow()
    session_minutes, session_counts = await _voice_session_records(
        session, user_id, start=first, end=last
    )
    game_minutes, game_counts = await _word_game_records(
        session, user_id, start=first, end=last
    )
    activity_minutes, activity_counts = await _activity_records(
        session, user_id, start=first, end=last
    )
    records: dict[date, AdherenceRecord] = {}
    cursor = start
    while cursor < end:
        minutes = _empty_minutes()
        sources: dict[str, int] = {}
        for source in (session_minutes, game_minutes, activity_minutes):
            for strand, value in source.get(cursor, {}).items():
                minutes[strand] += value
        for name, counts in (
            ("voice_sessions", session_counts),
            ("word_game", game_counts),
            ("activities", activity_counts),
        ):
            if counts.get(cursor):
                sources[name] = counts[cursor]
        records[cursor] = _record(cursor, minutes, now=instant, sources=sources)
        cursor += timedelta(days=1)
    return records


async def day_record(
    session: AsyncSession,
    user_id: int,
    day: date,
    *,
    now: datetime | None = None,
) -> AdherenceRecord:
    """Real per-strand minutes of one UTC day (``adherence_json``)."""
    records = await records_between(
        session, user_id, start=day, end=day + timedelta(days=1), now=now
    )
    return records[day]


async def window_minutes(
    session: AsyncSession,
    user_id: int,
    *,
    start: date,
    end: date,
    now: datetime | None = None,
) -> dict[str, float]:
    """Sum of the real minutes per strand in ``[start, end)``."""
    records = await records_between(session, user_id, start=start, end=end, now=now)
    totals = _empty_minutes()
    for record in records.values():
        for strand in STRANDS:
            totals[strand] += record.minutes.get(strand, 0.0)
    return {strand: round(value, 1) for strand, value in totals.items()}


def week_start_for(day: date) -> date:
    """Monday of the ISO week that contains ``day``."""
    return day - timedelta(days=day.weekday())


async def week_adherence(
    session: AsyncSession,
    user_id: int,
    *,
    day: date,
    config: PlanConfig,
    now: datetime | None = None,
) -> WeekAdherence:
    """The weekly adherence metric of the Four Strands (T7.1 acceptance)."""
    instant = now or utcnow()
    start = week_start_for(day)
    end = start + timedelta(days=7)
    records = await records_between(
        session, user_id, start=start, end=end, now=instant
    )
    days = [records[start + timedelta(days=offset)] for offset in range(7)]
    totals = _empty_minutes()
    for record in days:
        for strand in STRANDS:
            totals[strand] += record.minutes.get(strand, 0.0)
    total = round(sum(totals.values()), 1)
    targets = target_week_minutes(config.minutes, config.shares)
    days_elapsed = min(7, max(0, (day - start).days + 1))
    expected_total = config.minutes * days_elapsed
    by_strand: dict[str, StrandAdherence] = {}
    for strand in STRANDS:
        share = config.shares[strand]
        actual_pct = totals[strand] / total * 100.0 if total > 0 else share * 100.0
        target_pct = share * 100.0
        by_strand[strand] = StrandAdherence(
            strand=strand,
            minutes=round(totals[strand], 1),
            target_minutes=round(targets[strand], 1),
            expected_minutes=round(share * config.minutes * days_elapsed, 1),
            share=share,
            actual_pct=round(actual_pct, 1),
            target_pct=round(target_pct, 1),
            on_target=abs(actual_pct - target_pct) <= config.tolerance_pp,
        )
    adherence_pct = (
        round(min(100.0, total / expected_total * 100.0), 1) if expected_total > 0 else None
    )
    return WeekAdherence(
        week_start=start,
        week_end=end - timedelta(days=1),
        days=days,
        by_strand=by_strand,
        total_minutes=total,
        target_minutes=round(config.minutes * 7.0, 1),
        expected_minutes=round(expected_total, 1),
        planned_minutes=config.minutes,
        tolerance_pp=config.tolerance_pp,
        days_elapsed=days_elapsed,
        on_target=all(item.on_target for item in by_strand.values()),
        adherence_pct=adherence_pct,
    )


def _longest_run(days: Any) -> int:
    best = 0
    current = 0
    previous: date | None = None
    for day in days:
        if previous is not None and (day - previous).days == 1:
            current += 1
        else:
            current = 1
        best = max(best, current)
        previous = day
    return best


async def streak(
    session: AsyncSession,
    user_id: int,
    *,
    day: date,
    now: datetime | None = None,
    window_days: int = STREAK_WINDOW_DAYS,
) -> WeekStreak:
    """Consecutive days with recorded practice, plus the best run in the window."""
    start = day - timedelta(days=max(1, window_days) - 1)
    records = await records_between(
        session, user_id, start=start, end=day + timedelta(days=1), now=now
    )
    practiced = sorted(record.day for record in records.values() if record.total_minutes > 0)
    if not practiced:
        return WeekStreak(current_days=0, best_days=0)
    practiced_set = set(practiced)
    cursor = day if day in practiced_set else day - timedelta(days=1)
    current = 0
    while cursor in practiced_set:
        current += 1
        cursor -= timedelta(days=1)
    return WeekStreak(current_days=current, best_days=_longest_run(practiced))


__all__ = [
    "MAX_MINUTES_PER_DAY",
    "SESSION_BACKED_TYPES",
    "SESSION_STRAND",
    "STREAK_WINDOW_DAYS",
    "day_record",
    "records_between",
    "streak",
    "week_adherence",
    "week_start_for",
    "window_minutes",
]

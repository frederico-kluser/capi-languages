"""Learner-day arithmetic of the daily episode (ROADMAP §3.4, §7 T7.4).

The morning job runs at **05:00 America/Sao_Paulo** (§3.4) and the episode is
keyed by that local day, not by the UTC day: an episode generated at 08:00 UTC
still belongs to the local date the learner is starting.  Brazil has observed no
DST since 2019, so the fixed ``UTC-03:00`` offset is exact; the offset lives in
``EP_EPISODE_UTC_OFFSET_H`` so a future rule change is configuration instead of a
code edit.

Every persisted instant remains UTC (ADR-006): only the *day boundary* is local.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta, timezone

#: Local offset of the learner (Brazil, no DST since 2019).  Configuration can
#: override it through ``EP_EPISODE_UTC_OFFSET_H``; this is only the fallback.
DEFAULT_UTC_OFFSET_H = -3

#: Name of the local timezone, for the manifest and the §R6 operation note.
LOCAL_TIMEZONE_NAME = "America/Sao_Paulo"


def local_zone(offset_hours: float = DEFAULT_UTC_OFFSET_H) -> timezone:
    """Fixed-offset timezone of the learner (see the module docstring)."""
    return timezone(timedelta(hours=float(offset_hours)))


def local_day(instant: datetime, *, offset_hours: float = DEFAULT_UTC_OFFSET_H) -> date:
    """The learner-local date that contains ``instant`` (UTC)."""
    resolved = instant if instant.tzinfo is not None else instant.replace(tzinfo=UTC)
    return resolved.astimezone(local_zone(offset_hours)).date()


def day_start(day: date, *, offset_hours: float = DEFAULT_UTC_OFFSET_H) -> datetime:
    """First UTC instant of the learner-local ``day`` (``00:00`` local)."""
    return datetime.combine(day, time(0), tzinfo=local_zone(offset_hours)).astimezone(UTC)


def day_end(day: date, *, offset_hours: float = DEFAULT_UTC_OFFSET_H) -> datetime:
    """Last UTC instant of the learner-local ``day`` (``23:59:59.999999`` local)."""
    return day_start(day + timedelta(days=1), offset_hours=offset_hours) - timedelta(
        microseconds=1
    )


def local_today(now: datetime | None = None, *, offset_hours: float = DEFAULT_UTC_OFFSET_H) -> date:
    """Learner-local date of ``now`` (the process clock by default)."""
    from app.ext.core.clock import utcnow

    return local_day(now if now is not None else utcnow(), offset_hours=offset_hours)


def parse_day(value: object) -> date:
    """Parse ``YYYY-MM-DD`` (the ``daily.tick`` payload) into a :class:`date`."""
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    text = str(value or "").strip()
    try:
        return date.fromisoformat(text[:10])
    except ValueError as error:
        raise ValueError(f"invalid episode day {value!r}; expected YYYY-MM-DD") from error


__all__ = [
    "DEFAULT_UTC_OFFSET_H",
    "LOCAL_TIMEZONE_NAME",
    "day_end",
    "day_start",
    "local_day",
    "local_today",
    "local_zone",
    "parse_day",
]

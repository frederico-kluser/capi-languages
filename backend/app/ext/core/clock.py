"""UTC clock helpers.

Every timestamp written by the extension is UTC (ROADMAP §3.5, ADR-006).  Tests
freeze time by monkeypatching :data:`_now`, which keeps the production path
identical to the one exercised by the suite.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta

_now: Callable[[], datetime] = lambda: datetime.now(UTC)  # noqa: E731


def utcnow() -> datetime:
    """Current instant, timezone-aware, in UTC."""
    return _now()


def utcnow_iso() -> str:
    """Current instant as an ISO-8601 string (``Z`` suffix)."""
    return utcnow().isoformat().replace("+00:00", "Z")


def today_utc() -> date:
    """Current UTC date (used by daily plans and snapshots)."""
    return utcnow().date()


@contextmanager
def frozen_time(instant: datetime) -> Iterator[None]:
    """Freeze :func:`utcnow` for the duration of the block."""
    global _now
    previous = _now
    fixed = instant if instant.tzinfo else instant.replace(tzinfo=UTC)
    _now = lambda: fixed  # noqa: E731
    try:
        yield
    finally:
        _now = previous


@contextmanager
def travel(delta: timedelta) -> Iterator[None]:
    """Shift the clock forward by ``delta`` for the duration of the block."""
    global _now
    previous = _now
    base = previous()
    _now = lambda: base + delta  # noqa: E731
    try:
        yield
    finally:
        _now = previous


__all__ = ["frozen_time", "today_utc", "travel", "utcnow", "utcnow_iso"]

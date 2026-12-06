"""Resolved configuration of the tick scheduler (ROADMAP §3.9, issue #18).

The environment contract is declared in :class:`app.ext.core.settings.ExtSettings`
(``EP_SCHEDULER_ENABLED`` and ``EP_SCHEDULER_POLL_S``); this module turns it into
the frozen configuration the service consumes and owns the canonical time zone.

``zoneinfo.ZoneInfo("America/Sao_Paulo")`` is the production path.  On hosts
without an IANA time-zone database (a Windows development box, or a slim image
without the ``tzdata`` package) ``ZoneInfo`` raises ``ZoneInfoNotFoundError``;
for the canonical zone the resolver then falls back to the fixed ``-03:00``
offset, which is exact while Brazil does not observe DST (abolished in 2019).
Any other zone name is a typed configuration error.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.ext.core.settings import ExtSettings, get_settings
from app.ext.scheduler.errors import SchedulerConfigError
from app.ext.scheduler.schedule import DEFAULT_TICKS, TickSpec

logger = logging.getLogger(__name__)

#: Canonical zone of the three triggers (ROADMAP §3.4: ``America/Sao_Paulo``).
TIMEZONE = "America/Sao_Paulo"

#: Offset of the canonical zone; used only when the host has no tz database.
BRAZIL_UTC_OFFSET = timedelta(hours=-3)
BRAZIL_UTC_OFFSET_LABEL = "-03:00"

_fallback_warned = False


def _warn_fallback_once() -> None:
    global _fallback_warned
    if _fallback_warned:
        return
    _fallback_warned = True
    logger.warning(
        "scheduler: no IANA time-zone database on this host; using the fixed %s offset "
        "for %s (exact while Brazil does not observe DST; install `tzdata` for the real rules)",
        BRAZIL_UTC_OFFSET_LABEL,
        TIMEZONE,
    )


def resolve_timezone(name: str = TIMEZONE) -> tzinfo:
    """Resolve an IANA zone, raising :class:`SchedulerConfigError` when impossible."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as error:
        if name == TIMEZONE:
            _warn_fallback_once()
            return timezone(BRAZIL_UTC_OFFSET, TIMEZONE)
        raise SchedulerConfigError(f"unknown scheduler time zone {name!r}") from error


@dataclass(frozen=True, slots=True)
class SchedulerConfig:
    """The scheduler contract resolved from the environment (env-first)."""

    enabled: bool = True
    #: Longest single sleep of the daemon; also bounds the shutdown latency.
    poll_s: float = 30.0
    timezone: str = TIMEZONE
    ticks: tuple[TickSpec, ...] = DEFAULT_TICKS

    def __post_init__(self) -> None:
        if self.poll_s <= 0:
            raise SchedulerConfigError(
                f"EP_SCHEDULER_POLL_S must be a positive number of seconds, got {self.poll_s!r}"
            )
        if not self.ticks:
            raise SchedulerConfigError("the scheduler needs at least one tick")
        events = [tick.event for tick in self.ticks]
        if len(set(events)) != len(events):
            raise SchedulerConfigError(f"duplicate ticks in the schedule: {events}")
        resolve_timezone(self.timezone)  # fail fast with a typed error

    @classmethod
    def from_settings(cls, settings: ExtSettings | None = None) -> SchedulerConfig:
        """Build the configuration from the extension settings (never from a file)."""
        resolved = settings or get_settings()
        return cls(
            enabled=bool(resolved.EP_SCHEDULER_ENABLED),
            poll_s=float(resolved.EP_SCHEDULER_POLL_S),
        )


__all__ = [
    "BRAZIL_UTC_OFFSET",
    "TIMEZONE",
    "SchedulerConfig",
    "resolve_timezone",
]

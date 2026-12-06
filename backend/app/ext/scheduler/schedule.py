"""Pure schedule computation of the canonical ticks (ROADMAP §3.4/§3.7).

The events are declared in ``packages/contracts/events.yaml`` and this module only
owns **when** each one is due — no bus, no clock, no I/O — so the maths is
unit-testable across day, week, month and year boundaries:

* ``daily.tick``  — every day at 05:00 ``America/Sao_Paulo``; key = the local date,
  payload ``{"date": "YYYY-MM-DD"}``;
* ``weekly.tick`` — every Monday at 04:00 local; key = the Monday of the local ISO
  week, payload ``{"week_start": "YYYY-MM-DD"}``;
* ``cefr.audit``  — the 1st of every month at 04:00 local; key = ``YYYY-MM``,
  payload ``{"month": "YYYY-MM"}``.

The contract (event names, keys, payload fields) is not redefined here: the
``key_field`` of each :class:`TickSpec` is data, and the three declarations below
are the only place the schedule is written down.  Brazil abolished DST in 2019,
so 04:00/05:00 never fall in a gap; the local instants are built with
``datetime.combine(..., tzinfo=zone)`` and the zone comes from
:func:`app.ext.scheduler.config.resolve_timezone` (injectable in tests).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Literal

from app.ext.scheduler.errors import SchedulerConfigError

#: Period of a tick: the key identifies the day, the ISO week or the month.
TickPeriod = Literal["day", "week", "month"]

DAY: TickPeriod = "day"
WEEK: TickPeriod = "week"
MONTH: TickPeriod = "month"

_PERIODS: frozenset[str] = frozenset({DAY, WEEK, MONTH})

#: Markers must outlive their period, so a restart or a second run inside the
#: same period never publishes the tick again (ROADMAP §3.4/§3.7).
_TWO_DAYS = 2 * 86_400
_NINE_DAYS = 9 * 86_400
_FORTY_DAYS = 40 * 86_400


@dataclass(frozen=True, slots=True)
class TickSpec:
    """One periodic trigger of the canonical event contract (§3.7)."""

    event: str
    period: TickPeriod
    hour: int
    minute: int
    key_field: str
    marker_ttl_s: int

    def __post_init__(self) -> None:
        if self.period not in _PERIODS:
            raise SchedulerConfigError(
                f"tick {self.event!r}: unknown period {self.period!r} (day|week|month)"
            )
        if not 0 <= self.hour <= 23 or not 0 <= self.minute <= 59:
            raise SchedulerConfigError(
                f"tick {self.event!r}: invalid local time {self.hour:02d}:{self.minute:02d}"
            )
        if self.marker_ttl_s <= 0:
            raise SchedulerConfigError(f"tick {self.event!r}: marker TTL must be positive")
        if not self.event.strip() or not self.key_field.strip():
            raise SchedulerConfigError("a tick needs an event name and a payload key field")

    @property
    def at(self) -> time:
        """Local wall-clock time of the tick."""
        return time(hour=self.hour, minute=self.minute)


#: The three canonical triggers, in the order the workers expect them (§3.7).
DEFAULT_TICKS: tuple[TickSpec, ...] = (
    TickSpec(
        event="daily.tick", period=DAY, hour=5, minute=0, key_field="date", marker_ttl_s=_TWO_DAYS
    ),
    TickSpec(
        event="weekly.tick",
        period=WEEK,
        hour=4,
        minute=0,
        key_field="week_start",
        marker_ttl_s=_NINE_DAYS,
    ),
    TickSpec(
        event="cefr.audit",
        period=MONTH,
        hour=4,
        minute=0,
        key_field="month",
        marker_ttl_s=_FORTY_DAYS,
    ),
)


def tick_for_event(event: str) -> TickSpec:
    """Return the canonical spec of ``event`` (typed failure when it is not a tick)."""
    for spec in DEFAULT_TICKS:
        if spec.event == event:
            return spec
    raise SchedulerConfigError(f"{event!r} is not a scheduled tick of the contract")


def period_start(period: TickPeriod, day: date) -> date:
    """First day of the local period that contains ``day`` (Monday, 1st or itself)."""
    if period == WEEK:
        return day - timedelta(days=day.weekday())
    if period == MONTH:
        return day.replace(day=1)
    return day


def advance(period: TickPeriod, start: date) -> date:
    """First day of the period after the one that starts at ``start``."""
    if period == WEEK:
        return start + timedelta(days=7)
    if period == MONTH:
        # Overflow-safe 1st of the next month (28 + 4 always crosses the boundary).
        return (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    return start + timedelta(days=1)


def period_key(spec: TickSpec, instant: datetime, zone: tzinfo) -> str:
    """The event key of the period that contains ``instant`` (§3.7)."""
    local_start = period_start(spec.period, instant.astimezone(zone).date())
    if spec.period == MONTH:
        return local_start.strftime("%Y-%m")
    return local_start.isoformat()


def scheduled_for(spec: TickSpec, instant: datetime, zone: tzinfo) -> datetime:
    """Scheduled instant of the period that contains ``instant`` (aware, local)."""
    local_start = period_start(spec.period, instant.astimezone(zone).date())
    return datetime.combine(local_start, spec.at, tzinfo=zone)


def next_occurrence(spec: TickSpec, instant: datetime, zone: tzinfo) -> datetime:
    """First scheduled instant strictly after ``instant`` (aware, local)."""
    current = scheduled_for(spec, instant, zone)
    if current > instant:
        return current
    following = advance(spec.period, period_start(spec.period, instant.astimezone(zone).date()))
    return datetime.combine(following, spec.at, tzinfo=zone)


def payload_for(spec: TickSpec, key: str) -> dict[str, str]:
    """The documented payload of the tick (§3.7): one field named after the key."""
    return {spec.key_field: key}


__all__ = [
    "DAY",
    "DEFAULT_TICKS",
    "MONTH",
    "WEEK",
    "TickPeriod",
    "TickSpec",
    "advance",
    "next_occurrence",
    "payload_for",
    "period_key",
    "period_start",
    "scheduled_for",
    "tick_for_event",
]

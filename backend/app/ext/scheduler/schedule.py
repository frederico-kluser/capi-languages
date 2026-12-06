"""Pure schedule computation of the canonical ticks (ROADMAP §3.4/§3.7).

The events are declared in ``packages/contracts/events.yaml`` and this module only
owns **when** each one is due — no bus, no clock, no I/O — so the maths is
unit-testable across day, week, month and year boundaries:

* ``daily.tick``  — every day at 05:00 ``America/Sao_Paulo``; reports the local
  date (``lookback_periods=0``), payload ``{"date": "YYYY-MM-DD"}``;
* ``weekly.tick`` — every Monday at 04:00 local; reports the ISO week that just
  **ended** (the previous Monday, ``lookback_periods=1``), payload
  ``{"week_start": "YYYY-MM-DD"}``;
* ``cefr.audit``  — the 1st of every month at 04:00 local; reports the month that
  just **closed** (``lookback_periods=1``, ``YYYY-MM``), payload
  ``{"month": "YYYY-MM"}``.

The lookback is not cosmetic.  ``cefr_snapshot`` reads the window
``[week_start, next Monday)`` from the payload: at Monday 04:00 the new week is
four hours old, so its key would snapshot a four-hour week — the tick must report
the week that ended.  ``cefr_audit`` refuses a ``month_in_progress``; its CLI
default is the previous month, which is the intended semantic the tick mirrors.

The firing instants (``scheduled_for``/``next_occurrence``) do not look back: they
are always the 05:00/04:00 of the current local day/week/month.  Only the
reported key/payload and the idempotency marker are of the completed period, so a
catch-up on Tuesday (or on the 15th) publishes the same completed-period tick
once, and the next Monday/1st gets a new key.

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
    #: Whole periods between the firing period and the reported (completed) one:
    #: 0 = report the current period (the daily date), 1 = report the one that
    #: just ended (the weekly/monthly jobs).
    lookback_periods: int = 0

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
        if self.lookback_periods < 0:
            raise SchedulerConfigError(f"tick {self.event!r}: lookback_periods cannot be negative")
        if not self.event.strip() or not self.key_field.strip():
            raise SchedulerConfigError("a tick needs an event name and a payload key field")

    @property
    def at(self) -> time:
        """Local wall-clock time of the tick."""
        return time(hour=self.hour, minute=self.minute)


#: The three canonical triggers, in the order the workers expect them (§3.7).
DEFAULT_TICKS: tuple[TickSpec, ...] = (
    TickSpec(
        event="daily.tick",
        period=DAY,
        hour=5,
        minute=0,
        key_field="date",
        marker_ttl_s=_TWO_DAYS,
        lookback_periods=0,
    ),
    TickSpec(
        event="weekly.tick",
        period=WEEK,
        hour=4,
        minute=0,
        key_field="week_start",
        marker_ttl_s=_NINE_DAYS,
        lookback_periods=1,
    ),
    TickSpec(
        event="cefr.audit",
        period=MONTH,
        hour=4,
        minute=0,
        key_field="month",
        marker_ttl_s=_FORTY_DAYS,
        lookback_periods=1,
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


def shift_period_start(period: TickPeriod, start: date, offset: int) -> date:
    """Shift a period start by ``offset`` whole periods (negative = earlier).

    Used with ``-lookback_periods`` to reach the completed day/week/month; the
    month case does the calendar arithmetic (``2027-01-01`` shifted by ``-1`` is
    ``2026-12-01``) instead of a fixed 30 days.
    """
    if period == WEEK:
        return start + timedelta(weeks=offset)
    if period == MONTH:
        shifted = start.year * 12 + (start.month - 1) + offset
        return date(shifted // 12, shifted % 12 + 1, 1)
    return start + timedelta(days=offset)


def completed_period_start(spec: TickSpec, instant: datetime, zone: tzinfo) -> date:
    """First day of the period the tick reports (``lookback_periods`` earlier)."""
    local_start = period_start(spec.period, instant.astimezone(zone).date())
    return shift_period_start(spec.period, local_start, -spec.lookback_periods)


def period_key(spec: TickSpec, instant: datetime, zone: tzinfo) -> str:
    """The event key of the completed period the tick reports (§3.7)."""
    local_start = completed_period_start(spec, instant, zone)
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
    "completed_period_start",
    "next_occurrence",
    "payload_for",
    "period_key",
    "period_start",
    "scheduled_for",
    "shift_period_start",
    "tick_for_event",
]

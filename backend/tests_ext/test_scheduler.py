"""Tick scheduler of the canonical events (ROADMAP §3.4/§3.7, issue #18).

The events are declared in ``packages/contracts/events.yaml`` and the worker
groups that consume them already exist; this suite proves the missing producer:
the next-occurrence maths across day/week/month/year boundaries, the ``--once``
semantics (due ticks once, never a future tick, never twice in the same period),
the per-period markers and their TTLs, the daemon loop, the disabled and
in-memory configurations, and the CLI exit codes.

No test waits for real time: the clock, the daemon sleeper and the bus are
injected (the only waits are bounded ``asyncio`` synchronisations of a few ms).
"""

from __future__ import annotations

import asyncio
import json
import logging
import signal
import time
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pytest

import app.ext.scheduler.config as scheduler_config
from app.ext.core.settings import ExtSettings, get_settings
from app.ext.events.bus import EventBus, EventCatalog, MemoryBackend
from app.ext.scheduler import (
    DEFAULT_TICKS,
    TIMEZONE,
    SchedulerConfig,
    SchedulerConfigError,
    SchedulerService,
    TickSpec,
    next_occurrence,
    payload_for,
    period_key,
    resolve_timezone,
    scheduled_for,
    shift_period_start,
    tick_for_event,
)
from app.ext.scheduler.__main__ import install_stop_handlers, main
from app.ext.scheduler.schedule import advance, period_start

#: The canonical zone, resolved through the production path (ZoneInfo on Linux,
#: the fixed -03:00 fallback on hosts without a tz database).
TZ = resolve_timezone()

#: A real Monday of the fixture calendar (2026-12-07).
MONDAY = "2026-12-07"


def local(day: str, hour: int = 0, minute: int = 0) -> datetime:
    """An aware instant in the scheduler zone (what the service compares against)."""
    parsed = date.fromisoformat(day)
    return datetime(parsed.year, parsed.month, parsed.day, hour, minute, tzinfo=TZ)


def utc(day: str, hour: int = 0, minute: int = 0) -> datetime:
    """The same instant expressed in UTC (the comparison is timezone-free)."""
    parsed = date.fromisoformat(day)
    return datetime(parsed.year, parsed.month, parsed.day, hour, minute, tzinfo=UTC)


class FakeClock:
    """Injectable clock: the suite advances it explicitly, never by sleeping."""

    def __init__(self, instant: datetime) -> None:
        self.instant = instant

    def __call__(self) -> datetime:
        return self.instant

    def advance(self, delta: timedelta) -> None:
        self.instant += delta


class RecordingBackend(MemoryBackend):
    """Memory backend that records the markers and stream entries it receives."""

    def __init__(self) -> None:
        super().__init__()
        self.markers: list[tuple[str, int]] = []
        self.streams_added: list[str] = []

    async def add(self, stream: str, fields: dict[str, str]) -> str:
        self.streams_added.append(stream)
        return await super().add(stream, fields)

    async def set_if_absent(self, key: str, value: str, ttl_s: int) -> bool:
        self.markers.append((key, ttl_s))
        return await super().set_if_absent(key, value, ttl_s)


class ExplodingBackend(MemoryBackend):
    """A backend whose publish path fails (the CLI must exit 1, not invent success)."""

    async def add(self, stream: str, fields: dict[str, str]) -> str:
        raise RuntimeError("redis unavailable")


def recording_bus() -> tuple[EventBus, RecordingBackend]:
    backend = RecordingBackend()
    return EventBus(backend, EventCatalog.load()), backend


def recording_service(
    now: datetime,
    config: SchedulerConfig | None = None,
    *,
    sleeper: Any = None,
) -> tuple[SchedulerService, EventBus, RecordingBackend]:
    bus, backend = recording_bus()
    clock = FakeClock(now)
    service = SchedulerService(bus, config, clock=clock, sleeper=sleeper)
    return service, bus, backend


def cli_settings(**overrides: Any) -> ExtSettings:
    """Settings for the CLI tests: a real deployment contract unless overridden."""
    values: dict[str, Any] = {
        "EP_EVENT_TRANSPORT": "redis_streams",
        "REDIS_URL": "redis://:pw@redis:6379/0",
    }
    values.update(overrides)
    return ExtSettings(**values)


async def wait_until(predicate: Any, *, timeout_s: float = 1.0) -> None:
    """Wait for an in-process condition without a fixed sleep (bounded, ms steps)."""
    deadline = time.monotonic() + timeout_s
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.001)


# --------------------------------------------------------------------------- #
# The canonical contract (names, keys, payload fields, local times)
# --------------------------------------------------------------------------- #
def test_the_canonical_ticks_match_the_event_contract() -> None:
    catalog = EventCatalog.load()
    assert [spec.event for spec in DEFAULT_TICKS] == ["daily.tick", "weekly.tick", "cefr.audit"]
    expected = {
        "daily.tick": ("date", 5, 0, 0),
        "weekly.tick": ("week_start", 4, 0, 1),
        "cefr.audit": ("month", 4, 0, 1),
    }
    for spec in DEFAULT_TICKS:
        contract = catalog.get(spec.event)
        key_field, hour, minute, lookback = expected[spec.event]
        assert spec.key_field == key_field == contract.key
        assert (spec.hour, spec.minute) == (hour, minute)
        # The weekly/monthly jobs report the period that just ended (see schedule).
        assert spec.lookback_periods == lookback
        assert payload_for(spec, "2026-12-07") == {key_field: "2026-12-07"}
    assert tick_for_event("weekly.tick") is DEFAULT_TICKS[1]


def test_the_marker_ttls_outlive_their_periods() -> None:
    ttls = {spec.event: spec.marker_ttl_s for spec in DEFAULT_TICKS}
    assert ttls == {
        "daily.tick": 2 * 86_400,
        "weekly.tick": 9 * 86_400,
        "cefr.audit": 40 * 86_400,
    }
    assert ttls["daily.tick"] > 86_400
    assert ttls["weekly.tick"] > 7 * 86_400
    assert ttls["cefr.audit"] > 31 * 86_400


def test_an_unknown_tick_is_a_typed_error() -> None:
    with pytest.raises(SchedulerConfigError):
        tick_for_event("monthly.tick")


# --------------------------------------------------------------------------- #
# Next-occurrence maths
# --------------------------------------------------------------------------- #
def test_daily_tick_is_due_at_0500_local_with_the_local_date_as_key() -> None:
    spec = tick_for_event("daily.tick")
    now = local("2026-12-05", 6, 0)
    scheduled = scheduled_for(spec, now, TZ)
    assert scheduled == local("2026-12-05", 5, 0)
    assert scheduled.astimezone(UTC) == utc("2026-12-05", 8, 0)
    assert period_key(spec, now, TZ) == "2026-12-05"
    assert next_occurrence(spec, now, TZ) == local("2026-12-06", 5, 0)


def test_daily_tick_before_0500_belongs_to_the_same_period() -> None:
    spec = tick_for_event("daily.tick")
    before = local("2026-12-05", 4, 59)
    assert scheduled_for(spec, before, TZ) == local("2026-12-05", 5, 0)
    assert next_occurrence(spec, before, TZ) == local("2026-12-05", 5, 0)
    assert period_key(spec, before, TZ) == "2026-12-05"
    # On the instant the tick is due; the next occurrence is the following day.
    assert next_occurrence(spec, local("2026-12-05", 5, 0), TZ) == local("2026-12-06", 5, 0)


def test_weekly_tick_fires_on_monday_at_0400() -> None:
    spec = tick_for_event("weekly.tick")
    before = local(MONDAY, 3, 0)
    assert next_occurrence(spec, before, TZ) == local(MONDAY, 4, 0)
    assert scheduled_for(spec, before, TZ) == local(MONDAY, 4, 0)
    # The firing instant is the new Monday, but the tick reports the week that
    # just ended (the snapshot window is [week_start, next Monday)).
    assert period_key(spec, before, TZ) == "2026-11-30"
    assert payload_for(spec, "2026-11-30") == {"week_start": "2026-11-30"}
    assert next_occurrence(spec, local(MONDAY, 4, 0), TZ) == local("2026-12-14", 4, 0)


def test_weekly_tick_on_a_non_monday_reports_the_week_that_ended() -> None:
    spec = tick_for_event("weekly.tick")
    wednesday = local("2026-12-09", 12, 0)
    assert period_key(spec, wednesday, TZ) == "2026-11-30"
    assert scheduled_for(spec, wednesday, TZ) == local(MONDAY, 4, 0)
    assert next_occurrence(spec, wednesday, TZ) == local("2026-12-14", 4, 0)


def test_weekly_tick_reports_the_week_that_ended_across_the_year_boundary() -> None:
    spec = tick_for_event("weekly.tick")
    monday = local("2027-01-04", 3, 0)
    # Monday 2027-01-04 fires for the week that opened on 2026-12-28.
    assert next_occurrence(spec, monday, TZ) == local("2027-01-04", 4, 0)
    assert period_key(spec, monday, TZ) == "2026-12-28"
    # Catch-up later in that week keeps reporting the completed week...
    assert period_key(spec, local("2027-01-07", 12, 0), TZ) == "2026-12-28"
    # ... and the following Monday reports the week that then closed.
    assert period_key(spec, local("2027-01-11", 5, 0), TZ) == "2027-01-04"


def test_cefr_audit_fires_on_the_first_of_the_month_at_0400() -> None:
    spec = tick_for_event("cefr.audit")
    before = local("2026-12-01", 3, 30)
    assert next_occurrence(spec, before, TZ) == local("2026-12-01", 4, 0)
    # The audit refuses a month still in progress: the tick reports November.
    assert period_key(spec, before, TZ) == "2026-11"
    after = local("2026-12-15", 12, 0)
    assert scheduled_for(spec, after, TZ) == local("2026-12-01", 4, 0)
    assert next_occurrence(spec, after, TZ) == local("2027-01-01", 4, 0)
    assert period_key(spec, after, TZ) == "2026-11"
    assert payload_for(spec, "2026-11") == {"month": "2026-11"}


def test_cefr_audit_rolls_from_december_into_january() -> None:
    spec = tick_for_event("cefr.audit")
    last_day = local("2026-12-31", 23, 59)
    assert period_key(spec, last_day, TZ) == "2026-11"
    assert next_occurrence(spec, last_day, TZ) == local("2027-01-01", 4, 0)
    # The January 1st firing reports the December that just closed.
    assert period_key(spec, local("2027-01-01", 5, 0), TZ) == "2026-12"
    assert period_key(spec, local("2027-01-15", 12, 0), TZ) == "2026-12"
    assert period_key(spec, local("2027-02-01", 5, 0), TZ) == "2027-01"


def test_period_start_and_advance_handle_month_and_year_ends() -> None:
    assert period_start("week", date(2027, 1, 3)) == date(2026, 12, 28)
    assert period_start("month", date(2026, 12, 31)) == date(2026, 12, 1)
    assert advance("day", date(2026, 12, 31)) == date(2027, 1, 1)
    assert advance("week", date(2026, 12, 28)) == date(2027, 1, 4)
    assert advance("month", date(2026, 1, 1)) == date(2026, 2, 1)
    assert advance("month", date(2026, 12, 1)) == date(2027, 1, 1)
    assert advance("month", date(2028, 1, 1)) == date(2028, 2, 1)


def test_shift_period_start_walks_whole_periods_backwards() -> None:
    assert shift_period_start("day", date(2026, 12, 5), -1) == date(2026, 12, 4)
    assert shift_period_start("week", date(2026, 12, 7), -1) == date(2026, 11, 30)
    assert shift_period_start("month", date(2027, 1, 1), -1) == date(2026, 12, 1)
    assert shift_period_start("month", date(2027, 1, 1), -2) == date(2026, 11, 1)
    assert shift_period_start("month", date(2026, 12, 1), -12) == date(2025, 12, 1)
    assert shift_period_start("month", date(2026, 3, 1), -1) == date(2026, 2, 1)


# --------------------------------------------------------------------------- #
# Time zone and configuration
# --------------------------------------------------------------------------- #
def test_resolve_timezone_returns_the_canonical_zone() -> None:
    zone = resolve_timezone()
    assert str(zone) == TIMEZONE
    assert local("2026-12-05", 12, 0).utcoffset() == timedelta(hours=-3)
    # The ZoneInfo path is used whenever the host has the IANA database.
    assert isinstance(zone, ZoneInfo) or zone.tzname(None) == TIMEZONE


def test_resolve_timezone_falls_back_to_the_fixed_offset_without_a_tz_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing(_key: str) -> Any:
        raise ZoneInfoNotFoundError("no tz database")

    monkeypatch.setattr(scheduler_config, "ZoneInfo", missing)
    zone = resolve_timezone()
    assert not isinstance(zone, ZoneInfo)
    assert datetime(2026, 12, 5, 12, tzinfo=UTC).astimezone(zone).utcoffset() == timedelta(hours=-3)


def test_resolve_timezone_rejects_an_unknown_zone() -> None:
    with pytest.raises(SchedulerConfigError):
        resolve_timezone("Mars/Olympus")


def test_scheduler_config_reads_the_environment_contract() -> None:
    config = SchedulerConfig.from_settings(
        ExtSettings(EP_SCHEDULER_ENABLED=False, EP_SCHEDULER_POLL_S=5)
    )
    assert config.enabled is False
    assert config.poll_s == 5.0
    assert config.timezone == TIMEZONE
    assert config.ticks == DEFAULT_TICKS
    assert SchedulerConfig.from_settings(ExtSettings()).enabled is True


def test_scheduler_config_refuses_bad_values() -> None:
    with pytest.raises(SchedulerConfigError):
        SchedulerConfig(poll_s=0)
    with pytest.raises(SchedulerConfigError):
        SchedulerConfig(timezone="Mars/Olympus")
    with pytest.raises(SchedulerConfigError):
        SchedulerConfig(ticks=())
    duplicate = tick_for_event("daily.tick")
    with pytest.raises(SchedulerConfigError):
        SchedulerConfig(ticks=(duplicate, duplicate))
    with pytest.raises(SchedulerConfigError):
        TickSpec(
            event="bad.tick", period="year", hour=5, minute=0, key_field="date", marker_ttl_s=100
        )  # type: ignore[arg-type]
    with pytest.raises(SchedulerConfigError):
        TickSpec(
            event="bad.tick", period="day", hour=25, minute=0, key_field="date", marker_ttl_s=100
        )
    with pytest.raises(SchedulerConfigError):
        TickSpec(event="bad.tick", period="day", hour=5, minute=0, key_field="date", marker_ttl_s=0)
    with pytest.raises(SchedulerConfigError):
        TickSpec(
            event="bad.tick",
            period="week",
            hour=4,
            minute=0,
            key_field="week_start",
            marker_ttl_s=100,
            lookback_periods=-1,
        )


# --------------------------------------------------------------------------- #
# --once: due ticks only, exactly once per period
# --------------------------------------------------------------------------- #
async def test_once_publishes_the_due_ticks_and_never_the_future_ones() -> None:
    service, bus, backend = recording_service(local(MONDAY, 4, 30))
    queues = {event: bus.subscribe(event) for event in ("daily.tick", "weekly.tick", "cefr.audit")}
    published = await service.run_once()
    assert [plan.event for plan in published] == ["weekly.tick", "cefr.audit"]
    assert [(plan.key, plan.payload) for plan in published] == [
        ("2026-11-30", {"week_start": "2026-11-30"}),
        ("2026-11", {"month": "2026-11"}),
    ]
    assert queues["daily.tick"].empty()  # 05:00 is still in the future
    weekly = queues["weekly.tick"].get_nowait()
    assert (weekly.key, weekly.payload) == ("2026-11-30", {"week_start": "2026-11-30"})
    assert backend.streams_added == ["ep:weekly.tick", "ep:cefr.audit"]


async def test_once_before_every_instant_publishes_nothing() -> None:
    only_daily = SchedulerConfig(ticks=(tick_for_event("daily.tick"),))
    service, _, backend = recording_service(local(MONDAY, 4, 30), only_daily)
    assert service.due() == []
    assert await service.run_once() == []
    assert backend.streams_added == [] and backend.markers == []


async def test_once_after_0500_publishes_all_three_ticks() -> None:
    service, _, backend = recording_service(local(MONDAY, 5, 1))
    published = await service.run_once()
    assert [plan.event for plan in published] == ["daily.tick", "weekly.tick", "cefr.audit"]
    # The daily tick reports today; the weekly/monthly ones the periods that ended.
    assert [plan.key for plan in published] == ["2026-12-07", "2026-11-30", "2026-11"]
    assert backend.streams_added == ["ep:daily.tick", "ep:weekly.tick", "ep:cefr.audit"]


async def test_a_second_run_in_the_same_period_does_not_publish_again() -> None:
    service, _, backend = recording_service(local(MONDAY, 5, 1))
    assert len(await service.run_once()) == 3
    assert len(backend.streams_added) == 3
    assert await service.run_once() == []
    assert len(backend.streams_added) == 3


async def test_markers_are_keyed_per_event_and_period_with_their_ttl() -> None:
    service, _, backend = recording_service(local(MONDAY, 5, 1))
    await service.run_once()
    markers = {key: ttl for key, ttl in backend.markers if key.startswith("ep:scheduler:")}
    assert markers == {
        "ep:scheduler:daily.tick:2026-12-07": 2 * 86_400,
        "ep:scheduler:weekly.tick:2026-11-30": 9 * 86_400,
        "ep:scheduler:cefr.audit:2026-11": 40 * 86_400,
    }
    assert all("scheduler" in key for key in markers)  # not the bus' own dedupe key
    assert backend.contains("ep:scheduler:daily.tick:2026-12-07")


async def test_the_next_period_publishes_again() -> None:
    clock = FakeClock(local(MONDAY, 5, 1))
    bus, backend = recording_bus()
    service = SchedulerService(bus, clock=clock)
    assert len(await service.run_once()) == 3
    clock.advance(timedelta(days=1))  # Tuesday 05:01: only the daily tick is new
    published = await service.run_once()
    assert [plan.event for plan in published] == ["daily.tick"]
    assert published[0].key == "2026-12-08"
    assert backend.streams_added == [
        "ep:daily.tick",
        "ep:weekly.tick",
        "ep:cefr.audit",
        "ep:daily.tick",
    ]


async def test_a_mid_week_catch_up_reports_the_completed_week_and_month_once() -> None:
    # Thursday 2026-12-10: the Monday 04:00 tick was missed. It catches up with
    # the same completed-week key (and the completed month), once.
    clock = FakeClock(local("2026-12-10", 12, 0))
    bus, backend = recording_bus()
    service = SchedulerService(bus, clock=clock)
    published = await service.run_once()
    assert [(plan.event, plan.key) for plan in published] == [
        ("daily.tick", "2026-12-10"),
        ("weekly.tick", "2026-11-30"),
        ("cefr.audit", "2026-11"),
    ]
    assert await service.run_once() == []  # a restart later that week republishes nothing
    clock.advance(timedelta(days=4))  # Monday 2026-12-14 12:00: new completed week
    published = await service.run_once()
    assert [(plan.event, plan.key) for plan in published] == [
        ("daily.tick", "2026-12-14"),
        ("weekly.tick", "2026-12-07"),
    ]
    assert backend.streams_added.count("ep:weekly.tick") == 2


async def test_a_mid_january_catch_up_reports_the_closed_december() -> None:
    # Friday 2027-01-15: the January 1st tick was missed; the audit must receive
    # the December that closed, and the weekly one the week of 2027-01-04.
    service, _, _ = recording_service(local("2027-01-15", 12, 0))
    published = await service.run_once()
    assert [(plan.event, plan.key) for plan in published] == [
        ("daily.tick", "2027-01-15"),
        ("weekly.tick", "2027-01-04"),
        ("cefr.audit", "2026-12"),
    ]
    assert await service.run_once() == []


# --------------------------------------------------------------------------- #
# Disabled scheduler and the honest memory-transport warning
# --------------------------------------------------------------------------- #
async def test_a_disabled_scheduler_does_nothing() -> None:
    service, _, backend = recording_service(local(MONDAY, 5, 1), SchedulerConfig(enabled=False))
    assert await service.run_once() == []
    assert await service.run_daemon(stop=asyncio.Event()) == 0
    assert backend.streams_added == [] and backend.markers == []


async def test_publishing_on_the_memory_bus_warns_that_it_cannot_fan_out(
    caplog: pytest.LogCaptureFixture,
) -> None:
    service, _, _ = recording_service(local(MONDAY, 5, 1))
    with caplog.at_level(logging.WARNING, logger="app.ext.scheduler.service"):
        await service.run_once()
    assert "in-process memory backend" in caplog.text
    assert "will NOT receive" in caplog.text


# --------------------------------------------------------------------------- #
# The daemon loop
# --------------------------------------------------------------------------- #
async def test_daemon_publishes_due_ticks_then_stops_gracefully() -> None:
    clock = FakeClock(local(MONDAY, 3, 59))
    sleeps: list[float] = []
    stop = asyncio.Event()

    async def sleeper(delay: float) -> None:
        sleeps.append(delay)
        clock.advance(timedelta(seconds=delay))
        if len(sleeps) >= 3:
            stop.set()

    bus, backend = recording_bus()
    # A poll larger than the gaps lets the daemon sleep until the next instant.
    service = SchedulerService(bus, SchedulerConfig(poll_s=3_600), clock=clock, sleeper=sleeper)
    total = await service.run_daemon(stop=stop)
    assert total == 3
    # 03:59 → monthly catch-up, 04:00 → weekly, 05:00 → daily; never before due.
    assert backend.streams_added == ["ep:cefr.audit", "ep:weekly.tick", "ep:daily.tick"]
    assert sleeps == [60.0, 3_600.0, 3_600.0]


async def test_daemon_returns_without_publishing_when_the_stop_is_already_set() -> None:
    stop = asyncio.Event()
    stop.set()
    service, _, backend = recording_service(local(MONDAY, 5, 1))
    assert await service.run_daemon(stop=stop) == 0
    assert backend.streams_added == []


async def test_the_stop_event_interrupts_the_daemon_wait() -> None:
    service, _, backend = recording_service(local(MONDAY, 4, 30))
    stop = asyncio.Event()
    task = asyncio.create_task(service.run_daemon(stop=stop))
    try:
        await wait_until(lambda: len(backend.streams_added) == 2)
        stop.set()
        total = await asyncio.wait_for(task, timeout=1.0)
    finally:
        stop.set()
        task.cancel()
    assert total == 2  # the wait returned as soon as the stop was set


async def test_sleep_seconds_never_exceeds_the_poll_cadence() -> None:
    service, _, _ = recording_service(local(MONDAY, 4, 30))  # next instant: 05:00
    assert service.sleep_seconds() == 30.0
    soon, _, _ = recording_service(datetime(2026, 12, 7, 4, 59, 45, tzinfo=TZ))
    assert soon.sleep_seconds() == 15.0


async def test_sigterm_and_sigint_route_to_the_stop_event() -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    targets = [
        member
        for name in ("SIGINT", "SIGTERM")
        if (member := getattr(signal, name, None)) is not None
    ]
    previous = {member: signal.getsignal(member) for member in targets}
    installed = install_stop_handlers(stop)
    try:
        assert set(installed) == set(targets)
        signal.raise_signal(signal.SIGTERM)
        await asyncio.wait_for(stop.wait(), timeout=1.0)
        assert stop.is_set()
    finally:
        for member in installed:
            try:
                loop.remove_signal_handler(member)
            except (NotImplementedError, RuntimeError):
                pass
            signal.signal(member, previous[member])


# --------------------------------------------------------------------------- #
# The cheap status view
# --------------------------------------------------------------------------- #
async def test_status_reports_state_and_next_instants_without_publishing() -> None:
    service, _, backend = recording_service(local(MONDAY, 4, 30))
    state = service.status()
    assert state["enabled"] is True
    assert state["timezone"] == TIMEZONE
    assert state["timezone_source"] in {"zoneinfo", "fixed_offset"}
    assert state["memory_transport"] is True
    assert state["next_at"] == local(MONDAY, 5, 0).isoformat()
    ticks = {row["event"]: row for row in state["ticks"]}
    assert ticks["daily.tick"]["due"] is False
    assert ticks["weekly.tick"]["due"] is True
    assert ticks["cefr.audit"]["due"] is True
    assert ticks["daily.tick"]["key"] == "2026-12-07"
    assert ticks["weekly.tick"]["key"] == "2026-11-30"
    assert ticks["cefr.audit"]["key"] == "2026-11"
    assert ticks["weekly.tick"]["payload"] == {"week_start": "2026-11-30"}
    assert ticks["cefr.audit"]["payload"] == {"month": "2026-11"}
    assert ticks["weekly.tick"]["lookback_periods"] == 1
    assert ticks["daily.tick"]["lookback_periods"] == 0
    assert ticks["weekly.tick"]["next_at"] == local("2026-12-14", 4, 0).isoformat()
    assert ticks["cefr.audit"]["published"] is False
    assert backend.streams_added == [] and backend.markers == []


async def test_status_marks_a_period_as_published_in_the_memory_backend() -> None:
    service, _, _ = recording_service(local(MONDAY, 5, 1))
    await service.run_once()
    ticks = {row["event"]: row for row in service.status()["ticks"]}
    assert ticks["daily.tick"]["published"] is True
    assert ticks["weekly.tick"]["published"] is True
    assert ticks["cefr.audit"]["published"] is True


# --------------------------------------------------------------------------- #
# CLI: --once, status, disabled, refused transports and exit codes
# --------------------------------------------------------------------------- #
def test_cli_once_publishes_the_due_ticks_and_exits_zero(
    capsys: pytest.CaptureFixture[str],
) -> None:
    bus, backend = recording_bus()
    code = main(
        ["run", "--once"],
        settings=cli_settings(),
        bus=bus,
        clock=lambda: local(MONDAY, 4, 30),
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["command"] == "once"
    assert payload["count"] == 2
    assert [item["event"] for item in payload["published"]] == ["weekly.tick", "cefr.audit"]
    assert payload["published"][0]["payload"] == {"week_start": "2026-11-30"}
    assert payload["published"][1]["payload"] == {"month": "2026-11"}
    assert backend.streams_added == ["ep:weekly.tick", "ep:cefr.audit"]


def test_cli_accepts_the_once_flag_without_a_subcommand(
    capsys: pytest.CaptureFixture[str],
) -> None:
    bus, _ = recording_bus()
    code = main(["--once"], settings=cli_settings(), bus=bus, clock=lambda: local(MONDAY, 5, 1))
    assert code == 0
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["count"] == 3


def test_cli_status_is_cheap_and_never_publishes(capsys: pytest.CaptureFixture[str]) -> None:
    bus, backend = recording_bus()
    code = main(["status"], settings=cli_settings(), bus=bus, clock=lambda: local(MONDAY, 4, 30))
    assert code == 0
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["transport"] == "redis_streams"
    assert payload["fan_out"] is True
    assert [row["event"] for row in payload["ticks"]] == [
        "daily.tick",
        "weekly.tick",
        "cefr.audit",
    ]
    assert payload["ticks"][0]["published"] is False
    assert backend.streams_added == [] and backend.markers == []


def test_cli_status_works_with_the_memory_transport(
    capsys: pytest.CaptureFixture[str],
) -> None:
    bus, _ = recording_bus()
    code = main(
        ["status"],
        settings=cli_settings(EP_EVENT_TRANSPORT="memory"),
        bus=bus,
        clock=lambda: local(MONDAY, 4, 30),
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["fan_out"] is False
    assert payload["memory_transport"] is True


def test_cli_disabled_scheduler_exits_zero_without_publishing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    bus, backend = recording_bus()
    code = main(
        ["run", "--once"],
        settings=cli_settings(EP_SCHEDULER_ENABLED=False),
        bus=bus,
        clock=lambda: local(MONDAY, 5, 1),
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["enabled"] is False
    assert payload["published"] == [] and payload["count"] == 0
    assert backend.streams_added == [] and backend.markers == []


def test_cli_disabled_daemon_returns_immediately(capsys: pytest.CaptureFixture[str]) -> None:
    bus, backend = recording_bus()
    code = main(["run"], settings=cli_settings(EP_SCHEDULER_ENABLED=False), bus=bus)
    assert code == 0
    assert json.loads(capsys.readouterr().out.strip())["enabled"] is False
    assert backend.streams_added == []


def test_cli_refuses_the_memory_transport_with_exit_two(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = main(
        ["run", "--once"],
        settings=cli_settings(EP_EVENT_TRANSPORT="memory"),
        clock=lambda: local(MONDAY, 5, 1),
    )
    assert code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    payload = json.loads(captured.err.strip().splitlines()[-1])
    assert payload["reason"] == "memory_transport"
    assert "in-memory" in payload["error"]


def test_cli_refuses_a_missing_redis_url(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(
        ["run", "--once"],
        settings=cli_settings(REDIS_URL=""),
        clock=lambda: local(MONDAY, 5, 1),
    )
    assert code == 2
    assert json.loads(capsys.readouterr().err.strip().splitlines()[-1])["reason"] == (
        "memory_transport"
    )


def test_cli_reports_an_invalid_configuration_with_exit_two(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("EP_SCHEDULER_POLL_S", "0")
    get_settings.cache_clear()
    code = main(["status"])
    assert code == 2
    payload = json.loads(capsys.readouterr().err.strip().splitlines()[-1])
    assert payload["reason"] == "configuration"


def test_cli_maps_a_runtime_failure_to_exit_one(capsys: pytest.CaptureFixture[str]) -> None:
    bus = EventBus(ExplodingBackend(), EventCatalog.load())
    code = main(
        ["run", "--once"],
        settings=cli_settings(),
        bus=bus,
        clock=lambda: local(MONDAY, 5, 1),
    )
    assert code == 1


def test_cli_rejects_an_unknown_command(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as error:
        main(["publish"], settings=cli_settings())
    assert error.value.code == 2
    assert "invalid choice" in capsys.readouterr().err

"""Publish loop and per-period markers of the canonical ticks (issue #18).

``daily.tick``, ``weekly.tick`` and ``cefr.audit`` are consumed by worker groups
that already exist (planner/episode/audio_retention, cefr_snapshot/fsrs_optimizer
and cefr_audit), but nothing produced them: this service is that producer, in its
own process, writing only to the event bus.

Guarantees this module implements, and its tests assert:

* **One tick per period, even across restarts.**  Before publishing, the service
  claims a marker with ``EventBus.backend.set_if_absent`` keyed by
  ``<prefix>scheduler:<event>:<reported period key>`` (the completed day/week/
  month, see ``TickSpec.lookback_periods``) and with a TTL that covers the
  period (2 days daily, 9 days weekly, 40 days monthly).  A crash and restart, a
  second process or an overlapping ``--once`` therefore cannot publish the same
  tick twice; the marker is claimed *before* the publish, so the only loss window
  is the process dying between the two, never a duplicate (the bus also
  deduplicates the identical ``(event, key, payload)`` for 24 h as a second net).
* **Catch-up inside the current period.**  A tick whose scheduled instant has
  passed and whose marker is missing is published on the next poll (or on the
  first ``--once`` run), even when the process started late: a missed 05:00 is
  recovered at 05:00:30, not on the following day.
* **The reported period is the completed one.**  The daily tick reports the
  local day; the Monday 04:00 and the 1st 04:00 ticks report the week/month that
  just ended (``TickSpec.lookback_periods``), because their consumers window
  ``[week_start, next Monday)`` and refuse a month still in progress.  A
  catch-up on Tuesday or on the 15th therefore publishes the same completed-week/
  month key as the on-time run, and the marker makes it a single publish.
* **Never a future tick.**  The current period's instant is compared with the
  clock, so at 04:30 the daemon publishes the weekly/monthly catch-up but never
  the 05:00 ``daily.tick``.
* **The daemon is simple, cheap and interruptible.**  It publishes what is due,
  sleeps at most ``EP_SCHEDULER_POLL_S`` seconds (or until the next instant,
  whichever comes first) and repeats.  SIGINT/SIGTERM set the stop event and the
  wait returns immediately; there is one Redis round-trip per due tick and no
  database access.
* **Memory transport is not a deployment transport.**  A standalone process that
  publishes to :class:`app.ext.events.bus.MemoryBackend` only reaches listeners of
  its own process, so the service logs a clear warning (tests still exercise the
  publish path in-memory) and the CLI refuses ``EP_EVENT_TRANSPORT=memory``.

The clock (``clock``) and the daemon sleeper (``sleeper``) are injectable, so the
suite never waits for real time.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

from app.ext.core.clock import utcnow
from app.ext.events.bus import EventBus, MemoryBackend
from app.ext.scheduler.config import SchedulerConfig, resolve_timezone
from app.ext.scheduler.schedule import (
    TickSpec,
    next_occurrence,
    payload_for,
    period_key,
    scheduled_for,
)

logger = logging.getLogger(__name__)

#: Lower bound of one daemon sleep; avoids a busy loop when an instant is now.
MIN_SLEEP_S = 0.05


@dataclass(frozen=True, slots=True)
class TickPlan:
    """One tick that is due in the period that contains the clock instant."""

    spec: TickSpec
    scheduled_at: datetime
    key: str
    payload: dict[str, str]
    marker_key: str

    @property
    def event(self) -> str:
        """Canonical event name of the tick (§3.7)."""
        return self.spec.event

    @property
    def label(self) -> str:
        """Human label of the tick in the logs (``daily.tick[2026-12-05]``)."""
        return f"{self.spec.event}[{self.key}]"

    def as_dict(self) -> dict[str, Any]:
        """JSON-ready description used by the CLI output."""
        return {
            "event": self.spec.event,
            "key": self.key,
            "payload": dict(self.payload),
            "scheduled_at": self.scheduled_at.isoformat(),
            "marker": self.marker_key,
        }


class SchedulerService:
    """Publishes the canonical ticks and keeps their per-period markers.

    ``bus`` is the process-wide event bus (or an injected one in tests);
    ``clock`` returns an aware instant (UTC by default) and ``sleeper`` replaces
    the daemon wait so the suite can drive it deterministically.
    """

    def __init__(
        self,
        bus: EventBus,
        config: SchedulerConfig | None = None,
        *,
        timezone: tzinfo | None = None,
        clock: Callable[[], datetime] = utcnow,
        sleeper: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._bus = bus
        self._config = config or SchedulerConfig.from_settings()
        self._zone = timezone or resolve_timezone(self._config.timezone)
        self._clock = clock
        self._sleeper = sleeper
        self._memory_warned = False

    # -- state -------------------------------------------------------------
    @property
    def config(self) -> SchedulerConfig:
        return self._config

    @property
    def enabled(self) -> bool:
        return self._config.enabled

    @property
    def timezone(self) -> tzinfo:
        return self._zone

    @property
    def transport_is_memory(self) -> bool:
        """True when the bus lives in this process only (never a deployment)."""
        return isinstance(self._bus.backend, MemoryBackend)

    @property
    def timezone_source(self) -> str:
        """``zoneinfo`` for the real IANA rules, ``fixed_offset`` for the fallback."""
        return "zoneinfo" if isinstance(self._zone, ZoneInfo) else "fixed_offset"

    def now(self) -> datetime:
        """Current instant of the injected clock."""
        return self._clock()

    # -- pure projections --------------------------------------------------
    def marker_key(self, spec: TickSpec, key: str) -> str:
        """Marker key of one period: ``<prefix>scheduler:<event>:<period key>``."""
        return f"{self._bus.catalog.prefix}scheduler:{spec.event}:{key}"

    def due(self, now: datetime | None = None) -> list[TickPlan]:
        """Ticks whose current-period instant has passed (markers not checked yet)."""
        instant = now or self._clock()
        plans: list[TickPlan] = []
        for spec in self._config.ticks:
            scheduled = scheduled_for(spec, instant, self._zone)
            if instant < scheduled:
                continue
            key = period_key(spec, instant, self._zone)
            plans.append(
                TickPlan(
                    spec=spec,
                    scheduled_at=scheduled,
                    key=key,
                    payload=payload_for(spec, key),
                    marker_key=self.marker_key(spec, key),
                )
            )
        return plans

    def next_instants(self, now: datetime | None = None) -> dict[str, datetime]:
        """Next scheduled instant of each tick, strictly after ``now`` (local)."""
        instant = now or self._clock()
        return {
            spec.event: next_occurrence(spec, instant, self._zone) for spec in self._config.ticks
        }

    def next_instant(self, now: datetime | None = None) -> datetime | None:
        """The earliest next instant of all ticks (``None`` without ticks)."""
        instants = self.next_instants(now)
        return min(instants.values()) if instants else None

    def sleep_seconds(self, now: datetime | None = None) -> float:
        """One daemon sleep: until the next instant, capped by the poll cadence."""
        instant = now or self._clock()
        following = self.next_instant(instant)
        if following is None:
            return max(self._config.poll_s, MIN_SLEEP_S)
        delay = min((following - instant).total_seconds(), self._config.poll_s)
        return max(delay, MIN_SLEEP_S)

    def marker_state(self, marker_key: str) -> bool | None:
        """Whether the marker exists; ``None`` when the backend cannot be read cheaply.

        Only the in-memory backend exposes a read (``contains``); Redis keeps the
        markers behind ``set_if_absent`` and this service never reads Redis out of
        band, so the status output says "unknown" instead of opening a connection.
        """
        backend = self._bus.backend
        if isinstance(backend, MemoryBackend):
            return backend.contains(marker_key)
        return None

    def status(self, now: datetime | None = None) -> dict[str, Any]:
        """Cheap state dump of the scheduler (no publish, no Redis command).

        ``key``/``payload`` are the *completed* period the tick would publish
        (the previous week/month for ``weekly.tick``/``cefr.audit``);
        ``scheduled_at``/``next_at`` are the firing instants.
        """
        instant = now or self._clock()
        ticks: list[dict[str, Any]] = []
        for spec in self._config.ticks:
            scheduled = scheduled_for(spec, instant, self._zone)
            key = period_key(spec, instant, self._zone)
            marker = self.marker_key(spec, key)
            ticks.append(
                {
                    "event": spec.event,
                    "key": key,
                    "payload": payload_for(spec, key),
                    "scheduled_at": scheduled.isoformat(),
                    "next_at": next_occurrence(spec, instant, self._zone).isoformat(),
                    "due": instant >= scheduled,
                    "marker": marker,
                    "marker_ttl_s": spec.marker_ttl_s,
                    "lookback_periods": spec.lookback_periods,
                    "published": self.marker_state(marker),
                }
            )
        following = self.next_instant(instant)
        return {
            "enabled": self.enabled,
            "timezone": self._config.timezone,
            "timezone_source": self.timezone_source,
            "now": instant.astimezone(self._zone).isoformat(),
            "next_at": following.isoformat() if following is not None else None,
            "poll_s": self._config.poll_s,
            "memory_transport": self.transport_is_memory,
            "ticks": ticks,
        }

    # -- publishing --------------------------------------------------------
    async def publish_due(self, now: datetime | None = None) -> list[TickPlan]:
        """Publish every tick due now whose period marker is still absent."""
        published: list[TickPlan] = []
        for plan in self.due(now):
            claimed = await self._bus.backend.set_if_absent(
                plan.marker_key, plan.key, plan.spec.marker_ttl_s
            )
            if not claimed:
                logger.debug("scheduler: %s already published in this period", plan.label)
                continue
            self._warn_memory_transport()
            message_id = await self._bus.publish(plan.spec.event, plan.key, dict(plan.payload))
            published.append(plan)
            logger.info("scheduler: published %s id=%s", plan.label, message_id)
        return published

    async def run_once(self) -> list[TickPlan]:
        """Publish the ticks due now and return (``--once`` mode)."""
        if not self.enabled:
            logger.info("scheduler: disabled by EP_SCHEDULER_ENABLED=false; nothing to do")
            return []
        return await self.publish_due()

    async def run_daemon(self, *, stop: asyncio.Event | None = None) -> int:
        """Publish due ticks forever, sleeping at most ``poll_s`` between passes."""
        if not self.enabled:
            logger.info("scheduler: disabled by EP_SCHEDULER_ENABLED=false; daemon exits")
            return 0
        stopping = stop or asyncio.Event()
        published = 0
        logger.info(
            "scheduler: daemon started in %s (poll %.1fs, ticks: %s)",
            self._config.timezone,
            self._config.poll_s,
            ", ".join(spec.event for spec in self._config.ticks),
        )
        while not stopping.is_set():
            published += len(await self.publish_due())
            if stopping.is_set():
                break
            await self._wait(self.sleep_seconds(), stopping)
        logger.info("scheduler: daemon stopped after %d published tick(s)", published)
        return published

    # -- internals ---------------------------------------------------------
    async def _wait(self, delay: float, stop: asyncio.Event) -> None:
        if self._sleeper is not None:
            await self._sleeper(delay)
            return
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except TimeoutError:
            return

    def _warn_memory_transport(self) -> None:
        if self._memory_warned or not self.transport_is_memory:
            return
        self._memory_warned = True
        logger.warning(
            "scheduler: publishing to the in-process memory backend; the backend and "
            "the workers run in other processes and will NOT receive these ticks — "
            "deploy with EP_EVENT_TRANSPORT=redis_streams"
        )


__all__ = [
    "MIN_SLEEP_S",
    "SchedulerService",
    "TickPlan",
]

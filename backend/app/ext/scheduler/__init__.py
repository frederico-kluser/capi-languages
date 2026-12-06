"""The tick scheduler of the canonical events (ROADMAP §3.4/§3.7, issue #18).

``daily.tick``, ``weekly.tick`` and ``cefr.audit`` are declared in
``packages/contracts/events.yaml`` and consumed by worker groups that already
exist, but nothing produced them: the planner, the daily episode, the audio
retention sweep (``daily.tick``), the CEFR snapshots and the FSRS optimizer
(``weekly.tick``) and the monthly CEFR audit (``cefr.audit``) only ran when an
operator published the event by hand.  This package is the missing producer, as
its own process:

* :mod:`.schedule` — pure next-occurrence maths of the three ticks (no I/O);
* :mod:`.config` — resolved settings and the canonical time zone;
* :mod:`.service` — the publish loop and the per-period idempotency markers;
* :mod:`.errors` — the typed failures of the configuration;
* :mod:`.service` is also what the CLI drives:

.. code-block:: text

    python -m app.ext.scheduler run            # daemon (compose service `scheduler`)
    python -m app.ext.scheduler run --once     # cron/systemd alternative
    python -m app.ext.scheduler status         # cheap state dump, publishes nothing
"""

from __future__ import annotations

from app.ext.scheduler.config import (
    BRAZIL_UTC_OFFSET,
    TIMEZONE,
    SchedulerConfig,
    resolve_timezone,
)
from app.ext.scheduler.errors import SchedulerConfigError, SchedulerError
from app.ext.scheduler.schedule import (
    DEFAULT_TICKS,
    TickSpec,
    completed_period_start,
    next_occurrence,
    payload_for,
    period_key,
    period_start,
    scheduled_for,
    shift_period_start,
    tick_for_event,
)
from app.ext.scheduler.service import SchedulerService, TickPlan

__all__ = [
    "BRAZIL_UTC_OFFSET",
    "DEFAULT_TICKS",
    "TIMEZONE",
    "SchedulerConfig",
    "SchedulerConfigError",
    "SchedulerError",
    "SchedulerService",
    "TickPlan",
    "TickSpec",
    "completed_period_start",
    "next_occurrence",
    "payload_for",
    "period_key",
    "period_start",
    "resolve_timezone",
    "scheduled_for",
    "shift_period_start",
    "tick_for_event",
]

"""``python -m app.ext.scheduler {run,status}`` — the tick scheduler CLI (issue #18).

There was no producer for ``daily.tick``, ``weekly.tick`` and ``cefr.audit``
(ROADMAP §3.4/§3.7), so planner/episode/audio_retention, cefr_snapshot/
fsrs_optimizer and cefr_audit only ran when someone published the event by hand.
This entrypoint is the deployment producer (compose service ``scheduler``):

.. code-block:: text

    # daemon: publish the tick when it is due, forever (docker compose service)
    python -m app.ext.scheduler run

    # cron/systemd alternative: publish only what is due and exit
    python -m app.ext.scheduler run --once

    # cheap state dump (enabled flag, transport, next instants, markers); no publish
    python -m app.ext.scheduler status

Modes: ``run`` (default) computes the next scheduled instant, sleeps until it,
publishes the due ticks, and repeats until SIGINT/SIGTERM; ``--once`` publishes
the ticks whose scheduled instant has passed in the current period and not yet
been published, then exits.  The reported payload is the completed period for
the weekly/monthly ticks: ``weekly.tick`` publishes the Monday of the week that
ended and ``cefr.audit`` the month that closed (``daily.tick`` publishes the
current local date).  Exit codes: ``0`` success (including the disabled
scheduler, which is a no-op), ``2`` refused configuration (``--once``/``run``
with the in-memory transport, or an invalid ``EP_SCHEDULER_*`` value) and ``1``
an unexpected runtime failure.  One JSON object per line goes to stdout, so cron
can log it and a human can read it.

The scheduler is one instance by construction: the per-period markers in the
event backend make a restart (or an accidental second ``--once``) publish each
tick at most once, so the service needs no leader election.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import sys
from collections.abc import Callable
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from app.ext.core.clock import utcnow
from app.ext.core.settings import ExtSettings, get_settings
from app.ext.events.bus import EventBus
from app.ext.scheduler.config import SchedulerConfig
from app.ext.scheduler.errors import SchedulerConfigError
from app.ext.scheduler.service import SchedulerService

logger = logging.getLogger("app.ext.scheduler")

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_CONFIG = 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.ext.scheduler", description=__doc__)
    parser.add_argument(
        "command",
        nargs="?",
        default="run",
        choices=("run", "status"),
        help="run the daemon (default) or print the scheduler state",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="run: publish the ticks due now, then exit (cron/systemd alternative)",
    )
    return parser


def _emit(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")


def _fail(message: str, *, reason: str) -> int:
    sys.stderr.write(json.dumps({"error": message, "reason": reason}) + "\n")
    return EXIT_CONFIG


def install_stop_handlers(stop: asyncio.Event) -> tuple[signal.Signals, ...]:
    """Route SIGINT/SIGTERM of the daemon to ``stop``; returns what was installed.

    ``loop.add_signal_handler`` is the POSIX path; on Windows it raises
    ``NotImplementedError`` and the plain ``signal.signal`` handler is used
    instead, waking the loop through ``call_soon_threadsafe``.
    """
    loop = asyncio.get_running_loop()
    installed: list[signal.Signals] = []
    for name in ("SIGINT", "SIGTERM"):
        member: signal.Signals | None = getattr(signal, name, None)
        if member is None:  # pragma: no cover - platform without the signal
            continue
        try:
            loop.add_signal_handler(member, stop.set)
        except (NotImplementedError, RuntimeError):
            try:

                def _request_stop(_signum: int, _frame: Any, *, _loop: Any = loop) -> None:
                    _loop.call_soon_threadsafe(stop.set)

                signal.signal(member, _request_stop)
            except (OSError, ValueError):  # pragma: no cover - non-main thread
                logger.debug("scheduler: cannot handle %s in this process", name)
                continue
        installed.append(member)
    return tuple(installed)


async def _run_status(
    settings: ExtSettings,
    config: SchedulerConfig,
    bus: EventBus | None,
    clock: Callable[[], datetime],
) -> int:
    owned = bus is None
    active_bus = bus or EventBus.from_settings()
    try:
        service = SchedulerService(active_bus, config, clock=clock)
        payload = service.status()
        payload["transport"] = settings.EP_EVENT_TRANSPORT
        payload["redis_url_configured"] = bool(settings.REDIS_URL)
        payload["fan_out"] = settings.EP_EVENT_TRANSPORT != "memory" and bool(settings.REDIS_URL)
        _emit(payload)
        return EXIT_OK
    finally:
        if owned:
            await active_bus.close()


async def _execute(
    args: argparse.Namespace,
    config: SchedulerConfig,
    bus: EventBus | None,
    clock: Callable[[], datetime],
) -> int:
    owned = bus is None
    active_bus = bus or EventBus.from_settings()
    try:
        service = SchedulerService(active_bus, config, clock=clock)
        if args.once:
            published = await service.run_once()
            _emit(
                {
                    "command": "once",
                    "published": [plan.as_dict() for plan in published],
                    "count": len(published),
                }
            )
            return EXIT_OK
        stop = asyncio.Event()
        installed = install_stop_handlers(stop)
        logger.info(
            "scheduler: graceful shutdown on %s",
            ", ".join(member.name for member in installed) or "no signal",
        )
        total = await service.run_daemon(stop=stop)
        _emit({"command": "run", "daemon": "stopped", "published": total})
        return EXIT_OK
    finally:
        if owned:
            await active_bus.close()


def _run(
    args: argparse.Namespace,
    settings: ExtSettings,
    config: SchedulerConfig,
    bus: EventBus | None,
    clock: Callable[[], datetime],
) -> int:
    if not config.enabled:
        logger.info("scheduler: disabled by EP_SCHEDULER_ENABLED=false")
        _emit({"command": args.command, "enabled": False, "published": [], "count": 0})
        return EXIT_OK
    if bus is None and (settings.EP_EVENT_TRANSPORT == "memory" or not settings.REDIS_URL):
        return _fail(
            "the scheduler runs in its own process: an in-memory event bus only reaches "
            "listeners inside that process, so the backend and the workers would never "
            "receive the ticks; set EP_EVENT_TRANSPORT=redis_streams and REDIS_URL",
            reason="memory_transport",
        )
    try:
        return asyncio.run(_execute(args, config, bus, clock))
    except KeyboardInterrupt:  # pragma: no cover - hosts without a signal handler
        logger.info("scheduler: interrupted")
        return EXIT_OK
    except SchedulerConfigError as error:
        return _fail(str(error), reason="configuration")
    except Exception:  # noqa: BLE001 - the CLI maps any failure to the exit code
        logger.exception("scheduler: run failed")
        return EXIT_FAILURE


def main(
    argv: list[str] | None = None,
    *,
    settings: ExtSettings | None = None,
    bus: EventBus | None = None,
    clock: Callable[[], datetime] | None = None,
) -> int:
    """Parse ``argv`` and run one mode (returns the process exit code).

    ``settings``, ``bus`` and ``clock`` are the injection seams of the suite: the
    deployment entrypoint calls ``main()`` with the process environment only.
    """
    args = _parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        resolved = settings or get_settings()
        config = SchedulerConfig.from_settings(resolved)
    except (SchedulerConfigError, ValidationError) as error:
        return _fail(str(error), reason="configuration")
    instant = clock or utcnow
    if args.command == "status":
        try:
            return asyncio.run(_run_status(resolved, config, bus, instant))
        except SchedulerConfigError as error:
            return _fail(str(error), reason="configuration")
        except Exception:  # noqa: BLE001 - the CLI maps any failure to the exit code
            logger.exception("scheduler: status failed")
            return EXIT_FAILURE
    return _run(args, resolved, config, bus, instant)


if __name__ == "__main__":
    raise SystemExit(main())

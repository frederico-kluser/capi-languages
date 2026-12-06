"""Cross-process bridge for the session SSE endpoint (ROADMAP §3.7, ADR-027).

``GET /api/ext/sessions/{id}/stream`` fans the three audit events out of an
**in-process** listener (:meth:`EventBus.subscribe`).  In the deployed topology
the workers that publish them (``verbatim``, ``capt``, ``insights``) run in
another container, so their publish on the Redis Streams transport never reaches
a browser attached to the backend.  This module closes that seam:

    worker container ──publish──► ep:utterance.verbatim_ready (Redis Stream)
                                        │  consumer group ``sse_bridge``
                                        ▼
    backend process  ──EventBridge──► EventBus.dispatch ──► SSE subscribers

Rules this bridge implements, asserted by ``backend/tests_ext/test_stream_bridge.py``:

* **No re-publishing.**  The envelopes go through :meth:`EventBus.dispatch`, which
  only fills the local subscriber queues; the bridge never calls
  :meth:`EventBus.publish`, so there is no second stream write and no extra
  idempotency/retry/ledger effect.  A replay of the same message id is dropped by
  the bounded id window of the bus.
* **A dedicated, stable consumer group.**  ``sse_bridge`` reads only the three
  events the SSE endpoint serves; the workers' own groups and cursors are
  untouched.
* **One task per event.**  A quiet event cannot delay another by the blocking
  read of its stream.
* **Failures are logged, never fatal.**  A broken read backs off and retries, a
  poison message is dropped and acked, and a listener that raises only loses that
  frame; the bridge task, the app and the SSE stream survive.  The database is
  the source of truth (ADR-030), so a lost frame costs latency, never correctness.
* **Starts and stops with the app.**  :func:`install_stream_bridge` wraps the
  FastAPI lifespan from the extension seam (``app.ext.api.mount_ext``) and only
  activates when ``EP_EVENT_TRANSPORT == "redis_streams"``; the bridge starts
  after the upstream startup completes and stops before the upstream shutdown
  runs.  With the in-memory transport the backend keeps its single-process
  behaviour: no bridge task is created.
* **Multi-replica limitation.**  A Redis consumer group distributes messages
  between consumers: with several backend replicas each one sees only a share of
  the events, so cross-container SSE assumes one bridge consumer (today's
  topology).  Multi-replica fan-out needs a per-replica group or a pub/sub
  transport and is left for the deployment discussion in ADR-027.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, cast

from app.ext.events.bus import Envelope, EventBus, get_bus

if TYPE_CHECKING:  # pragma: no cover
    from fastapi import FastAPI
    from starlette.types import Lifespan

logger = logging.getLogger(__name__)

#: Stable consumer group every backend bridge uses (ADR-027, issue #17).
BRIDGE_GROUP = "sse_bridge"

#: The events ``GET /api/ext/sessions/{id}/stream`` serves (§3.7 consumers ``sse``).
SSE_EVENTS: tuple[str, ...] = (
    "utterance.verbatim_ready",
    "utterance.capt_ready",
    "insights.ready",
)

#: How long a graceful shutdown waits for an in-flight batch before cancelling.
SHUTDOWN_GRACE_S = 2.0


class EventBridge:
    """Consume the SSE events from the streams backend and fan them out locally.

    ``bus``, ``events`` and ``stop`` are injected so the suite can drive the
    bridge without Redis, FastAPI or a real deployment.
    """

    def __init__(
        self,
        bus: EventBus,
        events: Sequence[str] = SSE_EVENTS,
        *,
        stop: asyncio.Event | None = None,
        group: str = BRIDGE_GROUP,
        count: int = 32,
        block_ms: int = 1_000,
        consumer: str | None = None,
        retry_s: float = 1.0,
    ) -> None:
        self._bus = bus
        self._events = tuple(events)
        self._stop = stop if stop is not None else asyncio.Event()
        self._group = group
        self._count = count
        self._block_ms = block_ms
        self._consumer = consumer or f"sse-bridge-{uuid.uuid4().hex[:8]}"
        self._retry_s = retry_s
        self._tasks: list[asyncio.Task[None]] = []

    # -- state -------------------------------------------------------------
    @property
    def bus(self) -> EventBus:
        return self._bus

    @property
    def events(self) -> tuple[str, ...]:
        return self._events

    @property
    def group(self) -> str:
        return self._group

    @property
    def consumer(self) -> str:
        return self._consumer

    @property
    def stop_event(self) -> asyncio.Event:
        return self._stop

    @property
    def tasks(self) -> tuple[asyncio.Task[None], ...]:
        return tuple(self._tasks)

    @property
    def is_running(self) -> bool:
        return any(not task.done() for task in self._tasks)

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> None:
        """Create one consumer task per event (idempotent while running)."""
        if self.is_running:
            return
        self._tasks = [
            asyncio.create_task(self._consume(event), name=f"ep-sse-bridge:{event}")
            for event in self._events
        ]

    async def join(self) -> None:
        """Wait for the consumer tasks; they end when ``stop`` is set."""
        tasks = tuple(self._tasks)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def stop(self, *, timeout_s: float = SHUTDOWN_GRACE_S) -> None:
        """Stop the tasks: set the stop event, then cancel what did not finish."""
        self._stop.set()
        tasks = tuple(self._tasks)
        if not tasks:
            return
        _done, pending = await asyncio.wait(tasks, timeout=timeout_s)
        for task in pending:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()

    # -- consumption -------------------------------------------------------
    async def _consume(self, event: str) -> None:
        """Read one stream until the bridge stops."""
        stream = f"{self._bus.catalog.prefix}{event}"
        while not self._stop.is_set():
            try:
                messages = await self._bus.backend.read(
                    stream,
                    self._group,
                    self._consumer,
                    count=self._count,
                    block_ms=self._block_ms,
                )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - a transport failure is not fatal
                logger.warning(
                    "SSE event bridge could not read %s; backing off", stream, exc_info=True
                )
                await self._pause()
                continue
            for message_id, fields in messages:
                if self._stop.is_set():
                    return
                await self._forward(stream, message_id, fields)

    async def _forward(self, stream: str, message_id: str, fields: dict[str, str]) -> None:
        """Fan one received message out locally, then ack it."""
        try:
            envelope = Envelope.from_fields(message_id, fields, stream=stream)
        except Exception:  # noqa: BLE001 - a poison message cannot heal
            logger.warning(
                "SSE event bridge dropped a malformed message %s of %s",
                message_id,
                stream,
                exc_info=True,
            )
            await self._ack(stream, message_id)
            return
        try:
            delivered = self._bus.dispatch(envelope)
        except Exception:  # noqa: BLE001 - one failing listener is not fatal
            logger.warning(
                "SSE event bridge could not fan out %s message %s",
                envelope.event,
                message_id,
                exc_info=True,
            )
        else:
            logger.debug(
                "SSE event bridge delivered %s message %s to %d listener(s)",
                envelope.event,
                message_id,
                delivered,
            )
        await self._ack(stream, message_id)

    async def _ack(self, stream: str, message_id: str) -> None:
        try:
            await self._bus.backend.ack(stream, self._group, message_id)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - at worst the message is redelivered
            logger.warning(
                "SSE event bridge could not ack %s message %s", stream, message_id, exc_info=True
            )

    async def _pause(self) -> None:
        """Sleep ``retry_s`` seconds, waking early when the bridge stops."""
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=self._retry_s)
        except TimeoutError:
            pass


def install_stream_bridge(
    app: FastAPI,
    *,
    bus_factory: Callable[[], EventBus] | None = None,
    transport: str | None = None,
    events: Sequence[str] = SSE_EVENTS,
    group: str = BRIDGE_GROUP,
) -> bool:
    """Start/stop the bridge with the FastAPI app (extension seam, ADR-027).

    The upstream app passes its lifespan to ``FastAPI(...)`` as a context manager;
    handlers added afterwards would not run, so the seam wraps
    ``app.router.lifespan_context`` instead: the bridge starts after the upstream
    startup completes and its tasks are stopped before the upstream shutdown runs.

    Only ``EP_EVENT_TRANSPORT == "redis_streams"`` installs the bridge.  With the
    in-memory transport in-process publishes already reach the listeners, so the
    app keeps exactly today's behaviour and returns ``False`` without touching the
    lifespan.  ``bus_factory`` and ``transport`` are injectable for the suite.
    """
    if getattr(app.state, "ep_stream_bridge_installed", False):
        return False
    if transport is None:
        from app.ext.core.settings import get_settings

        transport = get_settings().EP_EVENT_TRANSPORT
    if transport != "redis_streams":
        return False
    factory = bus_factory or get_bus
    previous = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[Mapping[str, Any] | None]:
        async with previous(application) as state:
            bridge: EventBridge | None = None
            try:
                bridge = EventBridge(factory(), events, group=group)
                application.state.ep_event_bridge = bridge
                bridge.start()
            except Exception:  # noqa: BLE001 - a broken bridge never blocks the app
                logger.error("could not start the SSE event bridge", exc_info=True)
                bridge = None
            else:
                logger.info("SSE event bridge started (group=%s)", group)
            try:
                yield state
            finally:
                if bridge is not None:
                    await bridge.stop()
                    logger.info("SSE event bridge stopped (group=%s)", group)

    app.router.lifespan_context = cast("Lifespan[Any]", lifespan)
    app.state.ep_stream_bridge_installed = True
    return True


__all__ = [
    "BRIDGE_GROUP",
    "SHUTDOWN_GRACE_S",
    "SSE_EVENTS",
    "EventBridge",
    "install_stream_bridge",
]

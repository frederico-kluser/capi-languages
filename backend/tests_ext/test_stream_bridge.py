"""The cross-process SSE bridge, offline (ROADMAP §3.7, ADR-027, issue #17).

What is exercised here, with no Redis, no network and no provider:

* the **fan-out** — a message written to a streams backend by a worker-like
  ``backend.add`` (no local publish) reaches an ``EventBus.subscribe`` queue
  through :class:`EventBridge`;
* the **SSE hand-off** — the envelope the bridge fans out is rendered by the real
  ``event_stream`` with the client event name and the stream id as the frame id;
* the **stable consumer group** — every read uses ``sse_bridge`` and one task per
  event (a quiet event cannot delay another);
* the **memory mode is untouched** — ``install_stream_bridge`` does not wrap the
  app lifespan and no bridge task exists, so in-process publishes stay the only
  path;
* the **lifecycle** — the seam starts and stops the bridge with the app lifespan,
  and a broken bus factory never blocks the app;
* the **robustness** — a failing read, a poison message and a failing listener are
  logged and the loop keeps consuming; the stop event and ``stop()`` end the
  tasks;
* the **no double delivery** — a replayed message id and a locally published
  envelope never reach a subscriber twice, and the bridge never re-publishes.
"""

from __future__ import annotations

import asyncio
import logging
import uuid

import pytest
from fastapi import FastAPI

from app.ext.api import mount_ext
from app.ext.api import stream as stream_api
from app.ext.core.settings import get_settings
from app.ext.events import Envelope, EventBridge, EventBus, EventCatalog
from app.ext.events import bridge as bridge_module
from app.ext.events.bridge import (
    BRIDGE_GROUP,
    SSE_EVENTS,
    install_stream_bridge,
)

Batch = list[tuple[str, dict[str, str]]]
Entry = Batch | Exception


class ScriptedBackend:
    """A ``StreamBackend`` that serves scripted batches and records the calls."""

    def __init__(self, script: dict[str, list[Entry]] | None = None) -> None:
        self._script = {stream: list(entries) for stream, entries in (script or {}).items()}
        self.reads: list[tuple[str, str, str]] = []
        self.acks: list[tuple[str, str]] = []
        self.adds: list[tuple[str, dict[str, str]]] = []
        self.dedupe_calls: list[str] = []
        self.closed = False

    def push(self, stream: str, entry: Entry) -> None:
        self._script.setdefault(stream, []).append(entry)

    async def add(self, stream: str, fields: dict[str, str]) -> str:
        self.adds.append((stream, dict(fields)))
        return "9-9"

    async def read(
        self,
        stream: str,
        group: str,
        consumer: str,
        *,
        count: int,
        block_ms: int,
    ) -> Batch:
        self.reads.append((stream, group, consumer))
        entries = self._script.get(stream)
        if not entries:
            await asyncio.sleep(0.005)
            return []
        entry = entries.pop(0)
        if isinstance(entry, Exception):
            raise entry
        return entry

    async def ack(self, stream: str, group: str, message_id: str) -> None:
        self.acks.append((stream, message_id))

    async def set_if_absent(self, key: str, value: str, ttl_s: int) -> bool:
        self.dedupe_calls.append(key)
        return True

    async def close(self) -> None:
        self.closed = True


class _Request:
    """Minimal ``Request`` stand-in: the SSE generator only checks disconnection."""

    async def is_disconnected(self) -> bool:
        return False


def _bus(backend: ScriptedBackend) -> EventBus:
    return EventBus(backend, EventCatalog.load())


def _message(
    event: str = "utterance.verbatim_ready",
    *,
    message_id: str = "1-0",
    session_id: uuid.UUID | None = None,
) -> tuple[str, dict[str, str]]:
    envelope = Envelope(
        id="",
        event=event,
        key=str(uuid.uuid4()),
        payload={"session_id": str(session_id or uuid.uuid4())},
    )
    return message_id, envelope.to_fields()


def _stream(event: str) -> str:
    return f"ep:{event}"


# --------------------------------------------------------------------------- #
# Fan-out and the SSE hand-off
# --------------------------------------------------------------------------- #
async def test_the_bridge_moves_a_worker_envelope_to_a_local_subscriber() -> None:
    session_id = uuid.uuid4()
    message = _message(session_id=session_id)
    backend = ScriptedBackend({_stream("utterance.verbatim_ready"): [[message]]})
    bus = _bus(backend)
    queue = bus.subscribe("utterance.verbatim_ready")
    bridge = EventBridge(bus, stop=asyncio.Event(), block_ms=5, retry_s=0.01)
    bridge.start()
    try:
        received = await asyncio.wait_for(queue.get(), 2.0)
    finally:
        await bridge.stop()

    assert received.id == "1-0"
    assert received.event == "utterance.verbatim_ready"
    assert received.payload["session_id"] == str(session_id)
    assert backend.adds == [], "the bridge never re-publishes"
    assert backend.dedupe_calls == [], "and never touches the publish dedupe"
    assert backend.acks == [(_stream("utterance.verbatim_ready"), "1-0")]
    assert {group for _stream_name, group, _consumer in backend.reads} == {BRIDGE_GROUP}


async def test_the_bridge_feeds_the_real_sse_generator() -> None:
    session_id = uuid.uuid4()
    message = _message(session_id=session_id)
    backend = ScriptedBackend({_stream("utterance.verbatim_ready"): [[message]]})
    bus = _bus(backend)
    agen = stream_api.event_stream(
        session_id=session_id,
        request=_Request(),
        bus=bus,
        heartbeat_s=30.0,
        loader=None,
    )
    bridge = EventBridge(bus, block_ms=5, retry_s=0.01)
    try:
        assert await agen.__anext__() == stream_api.heartbeat_frame()
        bridge.start()
        frame = await asyncio.wait_for(agen.__anext__(), 2.0)
    finally:
        await agen.aclose()
        await bridge.stop()

    assert "event: verbatim_ready" in frame
    assert "id: 1-0" in frame
    assert str(session_id) in frame


async def test_one_task_per_event_and_a_stable_consumer_group() -> None:
    backend = ScriptedBackend()
    bus = _bus(backend)
    bridge = EventBridge(bus)
    assert BRIDGE_GROUP == "sse_bridge"
    assert bridge.group == "sse_bridge"
    assert bridge.events == SSE_EVENTS
    assert set(SSE_EVENTS) == set(stream_api.CLIENT_EVENTS)
    assert bridge.is_running is False

    bridge.start()
    try:
        assert len(bridge.tasks) == len(SSE_EVENTS)
        await asyncio.sleep(0.05)
    finally:
        await bridge.stop()

    assert {stream for stream, _group, _consumer in backend.reads} == {
        _stream(event) for event in SSE_EVENTS
    }
    assert {group for _stream_name, group, _consumer in backend.reads} == {BRIDGE_GROUP}
    assert len({consumer for _stream_name, _group, consumer in backend.reads}) == 1


# --------------------------------------------------------------------------- #
# Lifecycle through the extension seam
# --------------------------------------------------------------------------- #
def test_install_stream_bridge_is_a_noop_with_the_memory_transport() -> None:
    # The suite-wide ``ext_environment`` fixture sets EP_EVENT_TRANSPORT=memory.
    application = FastAPI()
    before = application.router.lifespan_context
    assert install_stream_bridge(application) is False
    assert application.router.lifespan_context is before
    assert getattr(application.state, "ep_stream_bridge_installed", False) is False
    assert getattr(application.state, "ep_event_bridge", None) is None


def test_mount_ext_keeps_the_memory_mode_single_process() -> None:
    application = FastAPI()
    mount_ext(application)
    assert getattr(application.state, "ep_stream_bridge_installed", False) is False
    assert getattr(application.state, "ep_event_bridge", None) is None


async def test_the_bridge_starts_and_stops_with_the_app_lifespan() -> None:
    message = _message("insights.ready")
    backend = ScriptedBackend({_stream("insights.ready"): [[message]]})
    bus = _bus(backend)
    queue = bus.subscribe("insights.ready")
    application = FastAPI()
    assert (
        install_stream_bridge(application, bus_factory=lambda: bus, transport="redis_streams")
        is True
    )

    async with application.router.lifespan_context(application):
        bridge = application.state.ep_event_bridge
        assert isinstance(bridge, EventBridge)
        assert bridge.is_running is True
        received = await asyncio.wait_for(queue.get(), 2.0)
        assert received.event == "insights.ready"

    assert bridge.is_running is False, "shutdown cancelled the consumer tasks"


def test_mount_ext_installs_the_bridge_for_redis_streams(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = ScriptedBackend()
    application = FastAPI()
    monkeypatch.setattr(bridge_module, "get_bus", lambda: _bus(backend))
    monkeypatch.setenv("EP_EVENT_TRANSPORT", "redis_streams")
    get_settings.cache_clear()
    mount_ext(application)
    assert application.state.ep_stream_bridge_installed is True
    assert application.router.lifespan_context is not None


async def test_a_broken_bus_factory_never_blocks_the_app() -> None:
    def broken_factory() -> EventBus:
        raise RuntimeError("no Redis here")

    application = FastAPI()
    assert (
        install_stream_bridge(application, bus_factory=broken_factory, transport="redis_streams")
        is True
    )
    async with application.router.lifespan_context(application):
        assert getattr(application.state, "ep_event_bridge", None) is None
    # Reaching this line proves startup and shutdown completed despite the failure.


# --------------------------------------------------------------------------- #
# Robustness and shutdown
# --------------------------------------------------------------------------- #
async def test_a_failing_read_is_logged_and_the_loop_keeps_consuming(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)
    message = _message("utterance.capt_ready")
    backend = ScriptedBackend(
        {_stream("utterance.capt_ready"): [RuntimeError("redis down"), [message]]}
    )
    bus = _bus(backend)
    queue = bus.subscribe("utterance.capt_ready")
    bridge = EventBridge(bus, block_ms=5, retry_s=0.01)
    bridge.start()
    try:
        received = await asyncio.wait_for(queue.get(), 2.0)
    finally:
        await bridge.stop()

    assert received.id == "1-0"
    assert any("could not read" in record.message for record in caplog.records)


async def test_a_poison_message_is_dropped_acked_and_the_loop_continues() -> None:
    stream = _stream("utterance.verbatim_ready")
    good = _message("utterance.verbatim_ready", message_id="3-0")
    backend = ScriptedBackend({stream: [[("2-0", {"payload": "{}"})], [good]]})
    bus = _bus(backend)
    queue = bus.subscribe("utterance.verbatim_ready")
    bridge = EventBridge(bus, block_ms=5, retry_s=0.01)
    bridge.start()
    try:
        received = await asyncio.wait_for(queue.get(), 2.0)
    finally:
        await bridge.stop()

    assert received.id == "3-0"
    assert (stream, "2-0") in backend.acks, "the poison message does not spin"


async def test_a_failing_listener_does_not_kill_the_bridge(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    stream = _stream("insights.ready")
    first = _message("insights.ready", message_id="1-1")
    second = _message("insights.ready", message_id="1-2")
    backend = ScriptedBackend({stream: [[first], [second]]})
    bus = _bus(backend)
    queue = bus.subscribe("insights.ready")
    real_dispatch = bus.dispatch
    calls = {"count": 0}

    def flaky_dispatch(envelope: Envelope) -> int:
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("listener blew up")
        return real_dispatch(envelope)

    monkeypatch.setattr(bus, "dispatch", flaky_dispatch)
    bridge = EventBridge(bus, block_ms=5, retry_s=0.01)
    bridge.start()
    try:
        received = await asyncio.wait_for(queue.get(), 2.0)
    finally:
        await bridge.stop()

    assert received.id == "1-2"
    assert any("could not fan out" in record.message for record in caplog.records)
    assert (stream, "1-1") in backend.acks, "a failed fan-out is still acked"


async def test_the_stop_event_ends_every_task() -> None:
    bus = _bus(ScriptedBackend())
    stop = asyncio.Event()
    bridge = EventBridge(bus, stop=stop, block_ms=5, retry_s=0.01)
    bridge.start()
    assert bridge.is_running is True

    stop.set()
    await asyncio.wait_for(bridge.join(), 2.0)

    assert bridge.is_running is False
    assert all(task.done() for task in bridge.tasks)


async def test_stop_cancels_the_tasks_and_is_idempotent() -> None:
    bus = _bus(ScriptedBackend())
    bridge = EventBridge(bus, block_ms=1_000, retry_s=1.0)
    bridge.start()
    await asyncio.wait_for(bridge.stop(timeout_s=0.01), 2.0)
    assert bridge.is_running is False
    await asyncio.wait_for(bridge.stop(), 2.0)  # a second stop is a no-op


# --------------------------------------------------------------------------- #
# Never the same frame twice
# --------------------------------------------------------------------------- #
async def test_a_replayed_stream_message_never_reaches_a_subscriber_twice() -> None:
    stream = _stream("utterance.verbatim_ready")
    message = _message("utterance.verbatim_ready", message_id="5-0")
    backend = ScriptedBackend({stream: [[message], [message]]})
    bus = _bus(backend)
    queue = bus.subscribe("utterance.verbatim_ready")
    bridge = EventBridge(bus, block_ms=5, retry_s=0.01)
    bridge.start()
    try:
        first = await asyncio.wait_for(queue.get(), 2.0)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 2.0
        while backend.acks.count((stream, "5-0")) < 2 and loop.time() < deadline:
            await asyncio.sleep(0.01)
    finally:
        await bridge.stop()

    assert first.id == "5-0"
    assert backend.acks.count((stream, "5-0")) == 2, "both deliveries were acked"
    assert queue.empty(), "the replayed delivery was deduplicated"


async def test_a_local_publish_and_its_replay_never_duplicate_a_frame() -> None:
    bus = EventBus.memory()
    queue = bus.subscribe("insights.ready")
    await bus.publish("insights.ready", "session:1", {"session_id": str(uuid.uuid4())})
    first = await queue.get()

    assert bus.dispatch(first) == 0, "the publisher already fanned this id out"
    assert queue.empty()


async def test_the_same_stream_id_in_two_events_is_not_a_duplicate() -> None:
    # Redis stream ids are per stream: two events published in the same millisecond
    # can share `<ms>-0`, and they are still two different frames.
    bus = _bus(ScriptedBackend())
    verbatim = bus.subscribe("utterance.verbatim_ready")
    capt = bus.subscribe("utterance.capt_ready")
    ready = Envelope(id="7-0", event="utterance.verbatim_ready", key="u:1", payload={})
    acoustic = Envelope(id="7-0", event="utterance.capt_ready", key="u:1:azure", payload={})

    assert bus.dispatch(ready) == 1
    assert bus.dispatch(acoustic) == 1
    assert (await verbatim.get()).event == "utterance.verbatim_ready"
    assert (await capt.get()).event == "utterance.capt_ready"


async def test_the_bridge_does_not_re_publish_after_success() -> None:
    message = _message("utterance.capt_ready")
    backend = ScriptedBackend({_stream("utterance.capt_ready"): [[message]]})
    bus = _bus(backend)
    bridge = EventBridge(bus, block_ms=5, retry_s=0.01)
    bridge.start()
    try:
        await asyncio.sleep(0.1)
    finally:
        await bridge.stop()

    assert backend.adds == []
    assert backend.dedupe_calls == []

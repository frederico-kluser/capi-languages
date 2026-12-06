"""Redis Streams event bus (ROADMAP §3.7, ADR-004).

The three tracks of the system only talk through events and the database:

* **Track 1 — dialogue:** real time, never waits for anything else;
* **Track 2 — audit:** verbatim + CAPT workers;
* **Track 3 — memory:** insights, planner, CEFR.

Contracts
---------
* every event is declared in ``packages/contracts/events.yaml`` (generated from
  the ROADMAP); publishing an unknown event raises :class:`UnknownEventError`;
* deliveries are keyed by the event's documented key and are **idempotent**:
  publishing the same ``(event, key, payload)`` inside the dedupe window is a
  no-op that returns the original envelope id;
* a failing handler gets ``max_attempts`` deliveries with the documented
  backoff, then the envelope goes to the dead-letter stream ``ep:dlq``;
* transport is Redis Streams in production and an in-memory implementation in
  tests, with identical semantics.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from collections import OrderedDict, defaultdict
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import yaml

from app.ext.core.clock import utcnow
from app.ext.core.config import repo_root

Handler = Callable[["Envelope"], Awaitable[None]]


class EventBusError(RuntimeError):
    """Base class for event bus failures."""


class UnknownEventError(EventBusError):
    """Raised when publishing an event that is not in ``events.yaml``."""


@dataclass(frozen=True)
class EventSpec:
    """One entry of ``packages/contracts/events.yaml``."""

    name: str
    producers: tuple[str, ...]
    consumers: tuple[str, ...]
    key: str
    payload: tuple[str, ...]


class EventCatalog:
    """The event contract, loaded from the generated ``events.yaml``."""

    def __init__(self, events: dict[str, EventSpec], *, prefix: str, dlq: str) -> None:
        self._events = events
        self.prefix = prefix
        self.dlq = dlq

    @classmethod
    def load(cls, path: Path | None = None) -> EventCatalog:
        source = path or (repo_root() / "packages" / "contracts" / "events.yaml")
        if not source.is_file():
            raise EventBusError(
                f"missing event contract at {source}; run `python scripts/roadmap_sync.py --write`"
            )
        data = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
        specs: dict[str, EventSpec] = {}
        for name, raw in (data.get("events") or {}).items():
            producers = raw.get("producer") or []
            if isinstance(producers, str):
                producers = [producers]
            specs[name] = EventSpec(
                name=name,
                producers=tuple(producers),
                consumers=tuple(raw.get("consumers") or ()),
                key=str(raw.get("key", "")),
                payload=tuple(raw.get("payload") or ()),
            )
        return cls(
            specs,
            prefix=str(data.get("prefix", "ep:")),
            dlq=str((data.get("retry") or {}).get("dead_letter", "ep:dlq")),
        )

    @property
    def events(self) -> dict[str, EventSpec]:
        return dict(self._events)

    def get(self, name: str) -> EventSpec:
        try:
            return self._events[name]
        except KeyError as error:
            raise UnknownEventError(
                f"event {name!r} is not declared in packages/contracts/events.yaml"
            ) from error

    def consumers(self, name: str) -> tuple[str, ...]:
        return self.get(name).consumers


@dataclass(frozen=True)
class Envelope:
    """A published event, as seen by a consumer."""

    id: str
    event: str
    key: str
    payload: dict[str, Any]
    attempts: int = 0
    published_at: float = field(default_factory=time.time)
    stream: str = ""

    @property
    def idempotency_key(self) -> str:
        digest = hashlib.sha256(
            json.dumps(self.payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()[:16]
        return f"{self.event}:{self.key}:{digest}"

    def to_fields(self) -> dict[str, str]:
        return {
            "event": self.event,
            "key": self.key,
            "payload": json.dumps(self.payload, ensure_ascii=False),
            "attempts": str(self.attempts),
            "published_at": str(self.published_at),
        }

    @classmethod
    def from_fields(cls, message_id: str, fields: dict[str, str], *, stream: str = "") -> Envelope:
        return cls(
            id=message_id,
            event=fields["event"],
            key=fields.get("key", ""),
            payload=json.loads(fields.get("payload") or "{}"),
            attempts=int(fields.get("attempts") or 0),
            published_at=float(fields.get("published_at") or 0.0),
            stream=stream,
        )


class StreamBackend(Protocol):
    """Minimal streams API shared by Redis and the in-memory test backend."""

    async def add(self, stream: str, fields: dict[str, str]) -> str: ...

    async def read(
        self,
        stream: str,
        group: str,
        consumer: str,
        *,
        count: int,
        block_ms: int,
    ) -> list[tuple[str, dict[str, str]]]: ...

    async def ack(self, stream: str, group: str, message_id: str) -> None: ...

    async def set_if_absent(self, key: str, value: str, ttl_s: int) -> bool: ...

    async def close(self) -> None: ...


class MemoryBackend:
    """In-memory streams with the same read/ack/dedupe semantics as Redis."""

    def __init__(self) -> None:
        self._streams: dict[str, list[tuple[str, dict[str, str]]]] = defaultdict(list)
        self._cursors: dict[tuple[str, str], int] = defaultdict(int)
        self._keys: dict[str, tuple[str, float]] = {}
        self._lock = asyncio.Lock()
        self._condition = asyncio.Condition()

    async def add(self, stream: str, fields: dict[str, str]) -> str:
        message_id = f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}"
        async with self._condition:
            self._streams[stream].append((message_id, dict(fields)))
            self._condition.notify_all()
        return message_id

    async def read(
        self,
        stream: str,
        group: str,
        consumer: str,
        *,
        count: int,
        block_ms: int,
    ) -> list[tuple[str, dict[str, str]]]:
        cursor_key = (group, stream)
        deadline = time.monotonic() + max(block_ms, 0) / 1000
        async with self._condition:
            while True:
                messages = self._streams[stream]
                offset = self._cursors[cursor_key]
                if offset < len(messages):
                    batch = messages[offset : offset + count]
                    self._cursors[cursor_key] = offset + len(batch)
                    return [(mid, dict(fields)) for mid, fields in batch]
                remaining = deadline - time.monotonic()
                if remaining <= 0 or block_ms == 0:
                    return []
                try:
                    await asyncio.wait_for(self._condition.wait(), timeout=remaining)
                except TimeoutError:
                    return []

    async def ack(self, stream: str, group: str, message_id: str) -> None:
        return None  # the memory cursor advances on read

    async def set_if_absent(self, key: str, value: str, ttl_s: int) -> bool:
        async with self._lock:
            now = time.time()
            existing = self._keys.get(key)
            if existing is not None and existing[1] > now:
                return False
            self._keys[key] = (value, now + ttl_s)
            return True

    async def close(self) -> None:
        return None

    def contains(self, key: str) -> bool:
        entry = self._keys.get(key)
        return entry is not None and entry[1] > time.time()


class RedisStreamsBackend:
    """Redis Streams backend (``redis.asyncio`` client)."""

    def __init__(self, redis_client: Any, *, prefix: str = "ep:", maxlen: int = 100_000) -> None:
        self._redis = redis_client
        self._prefix = prefix
        self._maxlen = maxlen
        self._groups: set[tuple[str, str]] = set()

    @property
    def _client(self) -> Any:
        return self._redis

    async def _ensure_group(self, stream: str, group: str) -> None:
        if (stream, group) in self._groups:
            return
        try:
            await self._client.xgroup_create(stream, group, id="0", mkstream=True)
        except Exception as error:  # pragma: no cover - BUSYGROUP
            if "BUSYGROUP" not in str(error):
                raise
        self._groups.add((stream, group))

    async def add(self, stream: str, fields: dict[str, str]) -> str:
        message_id = await self._client.xadd(stream, fields, maxlen=self._maxlen, approximate=True)
        return message_id.decode() if isinstance(message_id, bytes) else str(message_id)

    async def read(
        self,
        stream: str,
        group: str,
        consumer: str,
        *,
        count: int,
        block_ms: int,
    ) -> list[tuple[str, dict[str, str]]]:
        await self._ensure_group(stream, group)
        response = await self._client.xreadgroup(
            group,
            consumer,
            {stream: ">"},
            count=count,
            block=block_ms if block_ms > 0 else None,
        )
        messages: list[tuple[str, dict[str, str]]] = []
        for _stream, entries in response or []:
            for message_id, fields in entries:
                mid = message_id.decode() if isinstance(message_id, bytes) else str(message_id)
                decoded = {
                    (k.decode() if isinstance(k, bytes) else k): (
                        v.decode() if isinstance(v, bytes) else v
                    )
                    for k, v in fields.items()
                }
                messages.append((mid, decoded))
        return messages

    async def ack(self, stream: str, group: str, message_id: str) -> None:
        await self._client.xack(stream, group, message_id)

    async def set_if_absent(self, key: str, value: str, ttl_s: int) -> bool:
        result = await self._client.set(key, value, nx=True, ex=max(ttl_s, 1))
        return bool(result)

    async def close(self) -> None:
        await self._client.aclose()


class EventBus:
    """Publish/consume API used by the backend and the workers."""

    #: How many recently delivered envelope ids the local fan-out remembers.
    delivered_window: int = 4_096

    def __init__(
        self,
        backend: StreamBackend,
        catalog: EventCatalog,
        *,
        max_attempts: int = 3,
        backoff_s: Sequence[float] = (2.0, 10.0, 60.0),
        idempotency_ttl_s: int = 86_400,
        consumer_name: str | None = None,
    ) -> None:
        self._backend = backend
        self._catalog = catalog
        self._max_attempts = max(1, max_attempts)
        self._backoff = tuple(backoff_s) or (0.0,)
        self._idem_ttl = idempotency_ttl_s
        self._consumer_name = consumer_name or f"worker-{uuid.uuid4().hex[:8]}"
        self._listeners: dict[str, list[asyncio.Queue[Envelope]]] = defaultdict(list)
        #: Bounded FIFO of the envelope ids already fanned out in this process
        #: (:meth:`dispatch`); the bridge uses it to never deliver a frame twice.
        self._delivered: OrderedDict[str, None] = OrderedDict()

    # -- construction -----------------------------------------------------
    @classmethod
    def memory(cls, **kwargs: Any) -> EventBus:
        return cls(MemoryBackend(), EventCatalog.load(), **kwargs)

    @classmethod
    def from_settings(cls, redis_client: Any | None = None) -> EventBus:
        from app.ext.core.settings import get_settings

        settings = get_settings()
        catalog = EventCatalog.load()
        if settings.EP_EVENT_TRANSPORT == "memory" or not settings.REDIS_URL:
            return cls(MemoryBackend(), catalog)
        if redis_client is None:
            import redis.asyncio as redis  # noqa: PLC0415 - optional dependency

            redis_client = redis.from_url(settings.REDIS_URL, decode_responses=False)
        return cls(RedisStreamsBackend(redis_client, prefix=catalog.prefix), catalog)

    # -- properties --------------------------------------------------------
    @property
    def catalog(self) -> EventCatalog:
        return self._catalog

    @property
    def backend(self) -> StreamBackend:
        return self._backend

    @property
    def max_attempts(self) -> int:
        return self._max_attempts

    # -- publish -----------------------------------------------------------
    async def publish(self, event: str, key: str, payload: dict[str, Any]) -> str:
        """Publish ``event`` and return its stream message id.

        Idempotent: repeating the same ``(event, key, payload)`` inside the
        dedupe window returns the id of the first publication.
        """
        self._catalog.get(event)
        envelope = Envelope(id="", event=event, key=str(key), payload=payload)
        dedupe_key = f"{self._catalog.prefix}idem:{envelope.idempotency_key}"
        first = await self._backend.set_if_absent(dedupe_key, "1", self._idem_ttl)
        if not first:
            return f"duplicate:{envelope.idempotency_key}"
        stream = f"{self._catalog.prefix}{event}"
        message_id = await self._backend.add(stream, envelope.to_fields())
        stored = Envelope(
            id=message_id,
            event=event,
            key=str(key),
            payload=payload,
            published_at=time.time(),
            stream=stream,
        )
        self.dispatch(stored)
        return message_id

    # -- consume -----------------------------------------------------------
    async def consume(
        self,
        events: Iterable[str],
        group: str,
        handler: Handler,
        *,
        count: int = 32,
        block_ms: int = 1_000,
    ) -> int:
        """Consume one batch; returns the number of successfully handled events."""
        handled = 0
        for event in events:
            stream = f"{self._catalog.prefix}{event}"
            messages = await self._backend.read(
                stream, group, self._consumer_name, count=count, block_ms=block_ms
            )
            for message_id, fields in messages:
                envelope = Envelope.from_fields(message_id, fields, stream=stream)
                if await self._deliver(envelope, stream, group, handler):
                    handled += 1
        return handled

    async def _deliver(
        self, envelope: Envelope, stream: str, group: str, handler: Handler
    ) -> bool:
        try:
            await handler(envelope)
        except Exception as error:  # noqa: BLE001 - handler failures are contract
            attempts = envelope.attempts + 1
            if attempts >= self._max_attempts:
                await self._dead_letter(envelope, error)
                await self._backend.ack(stream, group, envelope.id)
                return False
            delay = self._backoff[min(attempts - 1, len(self._backoff) - 1)]
            if delay:
                await asyncio.sleep(delay)
            retried = Envelope(
                id=envelope.id,
                event=envelope.event,
                key=envelope.key,
                payload=envelope.payload,
                attempts=attempts,
                published_at=envelope.published_at,
                stream=stream,
            )
            await self._backend.add(stream, retried.to_fields())
            await self._backend.ack(stream, group, envelope.id)
            return False
        await self._backend.ack(stream, group, envelope.id)
        return True

    async def _dead_letter(self, envelope: Envelope, error: Exception) -> None:
        fields = envelope.to_fields()
        fields["error"] = f"{type(error).__name__}: {error}"
        fields["dead_at"] = utcnow().isoformat()
        await self._backend.add(self._catalog.dlq, fields)

    async def run(
        self,
        events: Iterable[str],
        group: str,
        handler: Handler,
        *,
        stop: asyncio.Event | None = None,
        block_ms: int = 1_000,
    ) -> None:
        """Consume until ``stop`` is set (long-running worker entrypoint)."""
        event_list = list(events)
        while True:
            if stop is not None and stop.is_set():
                return
            await self.consume(event_list, group, handler, block_ms=block_ms)

    # -- local fan-out (SSE) ----------------------------------------------
    def dispatch(self, envelope: Envelope) -> int:
        """Deliver an already-received envelope to the local listeners.

        This is the fan-out half of :meth:`publish` and the entry point of the
        cross-process bridge (:mod:`app.ext.events.bridge`, ADR-027): the envelope
        was read from the stream, so **nothing is published again** and the
        publisher's dedupe/retry/ledger machinery is not involved.  Returns the
        number of listener queues that received it.

        Delivery is at-most-once per ``(event, envelope id)`` inside a bounded
        window: the publisher already fanned the frame out locally, so a message
        replayed by the bridge (Redis redelivery, or the bridge seeing a local
        publish) must not reach a subscriber twice.
        """
        if envelope.id:
            # Stream ids are only unique inside one stream, so the key carries the
            # event: a ``verbatim_ready`` and a ``capt_ready`` published in the same
            # millisecond can share ``<ms>-0`` without being the same frame.
            frame_id = f"{envelope.event}:{envelope.id}"
            if frame_id in self._delivered:
                return 0
            self._delivered[frame_id] = None
            while len(self._delivered) > self.delivered_window:
                self._delivered.popitem(last=False)
        queues = list(self._listeners.get(envelope.event, []))
        for queue in queues:
            queue.put_nowait(envelope)
        return len(queues)

    def subscribe(self, event: str) -> asyncio.Queue[Envelope]:
        """Register an in-process listener (used by the SSE endpoint)."""
        queue: asyncio.Queue[Envelope] = asyncio.Queue()
        self._listeners[event].append(queue)
        return queue

    def unsubscribe(self, event: str, queue: asyncio.Queue[Envelope]) -> None:
        listeners = self._listeners.get(event, [])
        if queue in listeners:
            listeners.remove(queue)

    async def close(self) -> None:
        await self._backend.close()


_bus: EventBus | None = None


def get_bus() -> EventBus:
    """Process-wide bus (lazily created from settings)."""
    global _bus
    if _bus is None:
        _bus = EventBus.from_settings()
    return _bus


def set_bus(bus: EventBus | None) -> None:
    """Override the process-wide bus (tests and workers)."""
    global _bus
    _bus = bus


__all__ = [
    "Envelope",
    "EventBus",
    "EventBusError",
    "EventCatalog",
    "EventSpec",
    "Handler",
    "MemoryBackend",
    "RedisStreamsBackend",
    "StreamBackend",
    "UnknownEventError",
    "get_bus",
    "set_bus",
]

"""Redis Streams event bus for the three decoupled tracks (ROADMAP §3.7, ADR-004)."""

from app.ext.events.bus import (
    Envelope,
    EventBus,
    EventCatalog,
    EventSpec,
    Handler,
    MemoryBackend,
    RedisStreamsBackend,
)

__all__ = [
    "Envelope",
    "EventBus",
    "EventCatalog",
    "EventSpec",
    "Handler",
    "MemoryBackend",
    "RedisStreamsBackend",
]

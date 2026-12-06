"""Redis Streams event bus for the three decoupled tracks (ROADMAP §3.7, ADR-004)."""

from app.ext.events.bridge import (
    BRIDGE_GROUP,
    SSE_EVENTS,
    EventBridge,
    install_stream_bridge,
)
from app.ext.events.bus import (
    Envelope,
    EventBus,
    EventCatalog,
    EventSpec,
    Handler,
    MemoryBackend,
    RedisStreamsBackend,
    get_bus,
    set_bus,
)

__all__ = [
    "BRIDGE_GROUP",
    "SSE_EVENTS",
    "Envelope",
    "EventBus",
    "EventBridge",
    "EventCatalog",
    "EventSpec",
    "Handler",
    "MemoryBackend",
    "RedisStreamsBackend",
    "get_bus",
    "install_stream_bridge",
    "set_bus",
]

"""Per-turn spans and usage records produced by the worker (ROADMAP T2.3, §R4.1).

Two shapes travel to ``POST /internal/usage``:

* :class:`TurnSpans` — the five kinds T2.3 measures (``stt``, ``eot``,
  ``llm_ttft``, ``tts_ttfb``, ``network``) plus the total; the backend turns them
  into p50/p95 for §R4.1;
* :class:`UsageRecord` — one paid call (STT audio seconds, TTS characters), with
  ``cost_usd`` left to the backend: prices live in ``config/providers.yaml`` and
  the worker must not carry a copy of them (preâmbulo, rule 5).

LLM tokens are *not* reported from here: ``llm_router.stream`` yields text only
and does not expose per-call usage.  That gap is recorded in
``.work/roadmap/T3.3.md``; the token cost of a turn is measured by the router on
the backend side when T2.1 exposes a usage hook.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

#: Span kinds of T2.3 (``app.ext.telemetry.spans.SPAN_KINDS``); kept in sync by
#: the ``/internal/usage`` validator, which rejects anything else.
SPAN_KINDS: tuple[str, ...] = ("stt", "eot", "llm_ttft", "tts_ttfb", "network")


@dataclass(frozen=True)
class TurnSpans:
    """Latencies of one voice turn, in milliseconds."""

    stt: float | None = None
    eot: float | None = None
    llm_ttft: float | None = None
    tts_ttfb: float | None = None
    network: float | None = None
    total: float | None = None

    def as_wire(self) -> dict[str, float]:
        """The five kinds T2.3 stores (``total`` is ours, kept for the log)."""
        values: dict[str, float] = {}
        for kind in SPAN_KINDS:
            value = getattr(self, kind)
            if value is not None:
                values[kind] = round(float(value), 3)
        return values


@dataclass(frozen=True)
class UsageRecord:
    """One metered provider call, ready for ``POST /internal/usage``."""

    provider: str
    model: str
    unit: str
    qty: float
    profile: str = ""
    latency_ms: int | None = None
    meta: Mapping[str, Any] = field(default_factory=dict)

    def as_wire(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "provider": self.provider,
            "model": self.model,
            "unit": self.unit,
            "qty": round(float(self.qty), 6),
            "profile": self.profile,
            "meta": dict(self.meta),
        }
        if self.latency_ms is not None:
            payload["latency_ms"] = int(self.latency_ms)
        return payload


def stt_usage(
    *,
    profile: str,
    provider: str,
    model: str,
    audio_ms: float,
    latency_ms: int | None = None,
) -> UsageRecord | None:
    """``audio_seconds`` billed for one turn; ``None`` when nothing was streamed."""
    if audio_ms <= 0:
        return None
    return UsageRecord(
        provider=provider,
        model=model,
        unit="audio_seconds",
        qty=audio_ms / 1000.0,
        profile=profile,
        latency_ms=latency_ms,
        meta={"mode": "A", "stream": True},
    )


def tts_usage(
    *,
    profile: str,
    provider: str,
    model: str,
    characters: int,
    latency_ms: int | None = None,
) -> UsageRecord | None:
    """``characters`` billed for one answer; ``None`` when nothing was spoken."""
    if characters <= 0:
        return None
    return UsageRecord(
        provider=provider,
        model=model,
        unit="characters",
        qty=float(characters),
        profile=profile,
        latency_ms=latency_ms,
        meta={"mode": "A"},
    )


class Stopwatch:
    """Monotonic marks in milliseconds (injectable clock, so tests stay exact)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._start = clock()

    def mark(self) -> float:
        """Milliseconds since the stopwatch was created."""
        return (self._clock() - self._start) * 1000.0

    def lap(self) -> float:
        """Milliseconds since the previous :meth:`lap`, and restart."""
        now = self._clock()
        elapsed = (now - self._start) * 1000.0
        self._start = now
        return elapsed


__all__ = [
    "SPAN_KINDS",
    "Stopwatch",
    "TurnSpans",
    "UsageRecord",
    "stt_usage",
    "tts_usage",
]

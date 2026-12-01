"""Per-turn voice latency spans and their p50/p95 by mode A/B (ROADMAP T2.3).

The voice pipeline needs four numbers per turn to be tunable: how long the STT
took (``stt``), how long after the end of the learner's speech the end-of-turn
detector fired (``eot``), the LLM's time-to-first-token (``llm_ttft``), the TTS's
time-to-first-byte (``tts_ttfb``) and the network hop (``network``).

Two stores, as the task allows:

* the spans that belong to a paid call ride along in that call's
  ``ep.provider_usage.meta`` (:func:`span_meta`) and are therefore durable;
* everything else (EOT and network have no paid call) goes to an in-process ring
  buffer that feeds :func:`latency_report` and ``GET /api/ext/usage``.

The statistics are plain Python — no numpy, no external dependency — and are
deterministic: :func:`percentile` is the *nearest-rank* definition, so a p50 over
``[100, 200, 300, 400]`` is exactly ``200``.
"""

from __future__ import annotations

import math
import threading
from collections import deque
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.ext.core.clock import utcnow

#: The spans measured per voice turn (STT/EOT, LLM TTFT, TTS TTFB, network).
SPAN_KINDS: tuple[str, ...] = ("stt", "eot", "llm_ttft", "tts_ttfb", "network")

#: Conversation engines of ROADMAP §2.5/§3.3: A = cascade, B = realtime.
VOICE_MODES: tuple[str, ...] = ("A", "B")

#: How many samples the in-process ring keeps (memory only, never on disk).
DEFAULT_CAPACITY = 1024


class SpanError(ValueError):
    """A span does not satisfy the telemetry contract."""


@dataclass(frozen=True)
class VoiceSpan:
    """One measured latency of one voice turn."""

    kind: str
    ms: float
    mode: str = "A"
    session_id: str | None = None
    turn_index: int | None = None
    ts: datetime = field(default_factory=utcnow)

    def __post_init__(self) -> None:
        kind = str(self.kind).strip().lower()
        if kind not in SPAN_KINDS:
            raise SpanError(f"unknown span kind {self.kind!r}; expected one of {SPAN_KINDS}")
        mode = str(self.mode).strip().upper()
        if mode not in VOICE_MODES:
            raise SpanError(f"unknown voice mode {self.mode!r}; expected one of {VOICE_MODES}")
        milliseconds = float(self.ms)
        if not math.isfinite(milliseconds) or milliseconds < 0:
            raise SpanError(f"span milliseconds must be finite and non-negative, got {self.ms!r}")
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "mode", mode)
        object.__setattr__(self, "ms", milliseconds)
        if self.session_id is not None:
            object.__setattr__(self, "session_id", str(self.session_id))
        if self.turn_index is not None:
            object.__setattr__(self, "turn_index", int(self.turn_index))

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "ms": self.ms,
            "mode": self.mode,
            "session_id": self.session_id,
            "turn_index": self.turn_index,
            "ts": self.ts.isoformat(),
        }


@dataclass(frozen=True)
class LatencySummary:
    """Distribution of one span kind: count and the p50/p95 the task asks for."""

    count: int
    p50_ms: float
    p95_ms: float
    mean_ms: float
    min_ms: float
    max_ms: float

    @classmethod
    def from_samples(cls, samples: Sequence[float]) -> LatencySummary:
        values = [float(value) for value in samples]
        if not values:
            raise SpanError("cannot summarise an empty sample set")
        return cls(
            count=len(values),
            p50_ms=percentile(values, 50),
            p95_ms=percentile(values, 95),
            mean_ms=round(sum(values) / len(values), 3),
            min_ms=min(values),
            max_ms=max(values),
        )

    def to_dict(self) -> dict[str, float | int]:
        return {
            "count": self.count,
            "p50_ms": self.p50_ms,
            "p95_ms": self.p95_ms,
            "mean_ms": self.mean_ms,
            "min_ms": self.min_ms,
            "max_ms": self.max_ms,
        }


def percentile(samples: Sequence[float], q: float) -> float:
    """Nearest-rank percentile of ``samples`` (pure, deterministic).

    The rank is ``ceil(q/100 * n)``, clamped to the sample range, so no
    interpolation ever invents a value that was not measured.
    """
    values = sorted(float(value) for value in samples)
    if not values:
        raise SpanError("cannot compute a percentile of an empty sample set")
    if not 0.0 <= float(q) <= 100.0:
        raise SpanError(f"percentile must be within 0..100, got {q!r}")
    rank = math.ceil(float(q) / 100.0 * len(values))
    index = min(max(rank - 1, 0), len(values) - 1)
    return values[index]


def p50(samples: Sequence[float]) -> float:
    """Median (nearest-rank) of ``samples``."""
    return percentile(samples, 50)


def p95(samples: Sequence[float]) -> float:
    """95th percentile (nearest-rank) of ``samples``."""
    return percentile(samples, 95)


class SpanRing:
    """Bounded in-process ring of :class:`VoiceSpan` (metrics only, no audio)."""

    def __init__(self, capacity: int = DEFAULT_CAPACITY) -> None:
        if capacity <= 0:
            raise SpanError(f"capacity must be positive, got {capacity!r}")
        self._capacity = int(capacity)
        self._spans: deque[VoiceSpan] = deque(maxlen=self._capacity)
        self._lock = threading.Lock()

    @property
    def capacity(self) -> int:
        return self._capacity

    def add(self, span: VoiceSpan) -> VoiceSpan:
        with self._lock:
            self._spans.append(span)
        return span

    def extend(self, spans: Iterable[VoiceSpan]) -> None:
        for span in spans:
            self.add(span)

    def clear(self) -> None:
        with self._lock:
            self._spans.clear()

    def spans(self) -> list[VoiceSpan]:
        with self._lock:
            return list(self._spans)

    def samples(self, kind: str | None = None, mode: str | None = None) -> list[float]:
        wanted_kind = str(kind).strip().lower() if kind else None
        wanted_mode = str(mode).strip().upper() if mode else None
        return [
            span.ms
            for span in self.spans()
            if (wanted_kind is None or span.kind == wanted_kind)
            and (wanted_mode is None or span.mode == wanted_mode)
        ]

    def summary(self) -> dict[str, dict[str, LatencySummary]]:
        """``{mode: {kind: LatencySummary}}`` for every mode and kind with samples."""
        return latency_by_mode(self.spans())

    def __len__(self) -> int:
        return len(self._spans)

    def __iter__(self) -> Iterator[VoiceSpan]:
        return iter(self.spans())


def latency_by_mode(
    spans: Iterable[VoiceSpan], kinds: Sequence[str] | None = None
) -> dict[str, dict[str, LatencySummary]]:
    """Group spans into ``{mode: {kind: LatencySummary}}`` (pure)."""
    wanted = tuple(str(kind).strip().lower() for kind in (kinds or SPAN_KINDS))
    buckets: dict[str, dict[str, list[float]]] = {mode: {} for mode in VOICE_MODES}
    for span in spans:
        buckets.setdefault(span.mode, {}).setdefault(span.kind, []).append(span.ms)
    report: dict[str, dict[str, LatencySummary]] = {}
    for mode, per_kind in buckets.items():
        report[mode] = {
            kind: LatencySummary.from_samples(per_kind[kind])
            for kind in wanted
            if per_kind.get(kind)
        }
    return report


_DEFAULT_RING = SpanRing()


def get_span_ring() -> SpanRing:
    """The process-wide ring the API report reads from."""
    return _DEFAULT_RING


def reset_span_ring(capacity: int = DEFAULT_CAPACITY) -> SpanRing:
    """Replace the process-wide ring (tests and worker restarts)."""
    global _DEFAULT_RING
    _DEFAULT_RING = SpanRing(capacity=capacity)
    return _DEFAULT_RING


def record_span(
    kind: str,
    ms: float,
    *,
    mode: str = "A",
    session_id: str | None = None,
    turn_index: int | None = None,
    ring: SpanRing | None = None,
) -> VoiceSpan:
    """Measure one span and push it into the ring (returns it for ``meta``)."""
    span = VoiceSpan(
        kind=kind,
        ms=ms,
        mode=mode,
        session_id=session_id,
        turn_index=turn_index,
    )
    target = get_span_ring() if ring is None else ring
    target.add(span)
    return span


def record_turn(
    *,
    mode: str = "A",
    session_id: str | None = None,
    turn_index: int | None = None,
    stt_ms: float | None = None,
    eot_ms: float | None = None,
    llm_ttft_ms: float | None = None,
    tts_ttfb_ms: float | None = None,
    network_ms: float | None = None,
    ring: SpanRing | None = None,
) -> list[VoiceSpan]:
    """Record every measured span of one voice turn, in pipeline order."""
    measured = {
        "stt": stt_ms,
        "eot": eot_ms,
        "llm_ttft": llm_ttft_ms,
        "tts_ttfb": tts_ttfb_ms,
        "network": network_ms,
    }
    return [
        record_span(
            kind,
            value,
            mode=mode,
            session_id=session_id,
            turn_index=turn_index,
            ring=ring,
        )
        for kind, value in measured.items()
        if value is not None
    ]


def span_meta(spans: Iterable[VoiceSpan]) -> dict[str, Any]:
    """Shape spans to be merged into ``ep.provider_usage.meta`` (durable store).

    ``{"latency": {"A": {"stt": 120.0, "llm_ttft": 340.0}}}`` — the mode is kept
    because a session can switch engines mid-conversation.
    """
    grouped: dict[str, dict[str, float]] = {}
    for span in spans:
        grouped.setdefault(span.mode, {})[span.kind] = span.ms
    return {"latency": grouped}


def latency_report(
    spans: Iterable[VoiceSpan] | None = None,
) -> dict[str, dict[str, LatencySummary]]:
    """p50/p95 by mode and kind; reads the process-wide ring by default."""
    return latency_by_mode(get_span_ring().spans() if spans is None else spans)


__all__ = [
    "DEFAULT_CAPACITY",
    "LatencySummary",
    "SPAN_KINDS",
    "SpanError",
    "SpanRing",
    "VOICE_MODES",
    "VoiceSpan",
    "get_span_ring",
    "latency_by_mode",
    "latency_report",
    "p50",
    "p95",
    "percentile",
    "record_span",
    "record_turn",
    "reset_span_ring",
    "span_meta",
]

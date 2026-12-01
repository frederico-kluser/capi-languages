"""The five thin protocols the pipeline talks to (ROADMAP T3.3).

The cascade of §3.4 is:

    mic → Transport → VAD → STT (Deepgram Flux) → LLM (llm_router) → TTS → Transport → speaker

Each hop is a protocol here, so the pipeline can be driven end-to-end offline
with fakes (``tests/fakes.py``) while the real implementations stay in
:mod:`voice_engine.pipecat_adapters` and :mod:`voice_engine.livekit_transport`
behind a lazy ``import``.  Audio is always PCM16 little-endian (ADR-006):
:class:`AudioFrame` and :class:`AudioChunk` compute their own duration from the
byte count, which is what makes the silence accounting of the VAD gate and the
end-of-turn policy deterministic in tests (no wall clock involved).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

#: Bytes per sample of PCM16 audio.
BYTES_PER_SAMPLE = 2


@dataclass(frozen=True)
class AudioFrame:
    """One PCM16 frame coming from the transport (the learner's microphone)."""

    data: bytes
    sample_rate: int = 16_000
    num_channels: int = 1
    timestamp_ms: float = 0.0

    @property
    def duration_ms(self) -> float:
        """Frame duration derived from the payload, not from a clock."""
        if not self.data or self.sample_rate <= 0 or self.num_channels <= 0:
            return 0.0
        samples = len(self.data) / BYTES_PER_SAMPLE / self.num_channels
        return samples / self.sample_rate * 1000.0


@dataclass(frozen=True)
class AudioChunk:
    """One PCM16 chunk produced by the TTS and written to the transport."""

    data: bytes
    sample_rate: int = 16_000
    num_channels: int = 1
    format: str = "pcm16"

    @property
    def duration_ms(self) -> float:
        if not self.data or self.sample_rate <= 0 or self.num_channels <= 0:
            return 0.0
        samples = len(self.data) / BYTES_PER_SAMPLE / self.num_channels
        return samples / self.sample_rate * 1000.0


@runtime_checkable
class Transport(Protocol):
    """LiveKit room I/O (real: ``livekit.rtc``; fake: scripted frames)."""

    def frames(self) -> AsyncIterator[AudioFrame]:
        """Yield the learner's microphone frames until the room closes."""
        ...

    async def write_audio(self, chunk: AudioChunk) -> None:
        """Publish one TTS chunk to the room."""
        ...

    async def clear_audio(self) -> None:
        """Flush everything already published: the transport side of barge-in."""
        ...

    async def publish_data(self, topic: str, payload: Mapping[str, Any]) -> None:
        """Send a data message to the room (subtitle, evidence, turn marker)."""
        ...

    async def close(self) -> None:
        """Leave the room and release the track."""
        ...


@runtime_checkable
class VAD(Protocol):
    """Voice activity detector (real: Silero in Pipecat, local, never billed)."""

    async def speech_probability(self, frame: AudioFrame) -> float:
        """Probability that ``frame`` contains speech, in ``0.0..1.0``."""
        ...


@runtime_checkable
class STT(Protocol):
    """Streaming speech-to-text of the *dialogue* (Deepgram Flux).

    Its transcript is display and routing only: the evidence is the verbatim
    pass of T4.2 (``ep.utterances.transcript_verbatim``).
    """

    profile: str
    provider: str
    model: str

    async def start(self) -> None:
        """Open the provider stream for a new turn."""
        ...

    async def push(self, frame: AudioFrame) -> None:
        """Send one speech frame; silence never reaches this method."""
        ...

    async def finalize(self) -> str:
        """Close the stream and return the best transcript of the turn."""
        ...

    @property
    def audio_ms(self) -> float:
        """Audio actually sent to the provider, for cost accounting (T2.3)."""
        ...

    async def aclose(self) -> None:
        """Release the provider connection."""
        ...


@runtime_checkable
class TurnDetector(Protocol):
    """Semantic end-of-turn detector (Smart Turn v3.2, T3.3)."""

    def push_audio(self, frame: AudioFrame, *, is_speech: bool) -> None:
        """Feed the detector; the model scores the accumulated segment."""
        ...

    async def turn_complete(self, *, transcript: str, silence_ms: float) -> float | None:
        """Probability (``0..1``) that the learner finished, or ``None`` if unknown."""
        ...


@runtime_checkable
class TTS(Protocol):
    """Streaming text-to-speech (Cartesia Sonic)."""

    profile: str
    provider: str
    model: str

    def stream(self, text: str) -> AsyncIterator[AudioChunk]:
        """Yield the audio of ``text`` as soon as the provider produces it."""
        ...

    async def aclose(self) -> None:
        """Release the provider connection."""
        ...


__all__ = [
    "BYTES_PER_SAMPLE",
    "AudioChunk",
    "AudioFrame",
    "STT",
    "TTS",
    "Transport",
    "TurnDetector",
    "VAD",
]

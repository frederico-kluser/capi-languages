"""Deterministic fakes of the five protocols (ROADMAP T3.3).

The suite never imports Pipecat, LiveKit or a provider SDK: every hop of the
cascade is replaced by a fake that records what it was asked to do.  Speech and
silence are encoded in the frame payload (non-zero samples are speech), so the
fake VAD is *content based* and independent of the order in which the pipeline
and the barge-in reader call it.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from voice_engine.adapters import AudioChunk, AudioFrame
from voice_engine.config import Settings
from voice_engine.context import ProviderRef, SessionContext, SessionFlags, SessionProfile
from voice_engine.telemetry import TurnSpans, UsageRecord

SAMPLE_RATE = 16_000
FRAME_MS = 20.0


def frame_bytes(ms: float, *, sample: bytes = b"\x10\x00") -> bytes:
    """PCM16 payload of ``ms`` milliseconds at 16 kHz, mono."""
    samples = max(int(SAMPLE_RATE * ms / 1000), 1)
    return sample * samples


def speech_frame(ms: float = FRAME_MS) -> AudioFrame:
    return AudioFrame(data=frame_bytes(ms), sample_rate=SAMPLE_RATE)


def silence_frame(ms: float = FRAME_MS) -> AudioFrame:
    return AudioFrame(data=frame_bytes(ms, sample=b"\x00\x00"), sample_rate=SAMPLE_RATE)


def frames(pattern: str, *, count: int, ms: float = FRAME_MS) -> list[AudioFrame]:
    """``frames("s", count=5)`` → five speech frames; ``"q"`` → silence."""
    if pattern not in {"s", "q"}:
        raise ValueError("pattern must be 's' (speech) or 'q' (silence)")
    builder = speech_frame if pattern == "s" else silence_frame
    return [builder(ms) for _ in range(count)]


class FakeVAD:
    """Content-based VAD: any non-zero sample is speech."""

    def __init__(self, *, speech: float = 0.9, silence: float = 0.02) -> None:
        self._speech = speech
        self._silence = silence
        self.calls = 0

    async def speech_probability(self, frame: AudioFrame) -> float:
        self.calls += 1
        return self._speech if any(frame.data) else self._silence


class FakeSTT:
    """Streaming STT that records every frame it is given."""

    profile = "stt_stream"
    provider = "deepgram"
    model = "flux-general-en"

    def __init__(self, transcripts: Sequence[str] = ("I want to discuss the deadline.",)) -> None:
        self._transcripts = list(transcripts)
        self.starts = 0
        self.finalized = 0
        self.pushes: list[AudioFrame] = []
        self._audio_ms = 0.0
        self.closed = 0

    async def start(self) -> None:
        self.starts += 1
        self._audio_ms = 0.0

    async def push(self, frame: AudioFrame) -> None:
        self.pushes.append(frame)
        self._audio_ms += frame.duration_ms

    async def finalize(self) -> str:
        self.finalized += 1
        return self._transcripts.pop(0) if self._transcripts else ""

    @property
    def audio_ms(self) -> float:
        return self._audio_ms

    @property
    def pushed_ms(self) -> float:
        return sum(frame.duration_ms for frame in self.pushes)

    async def aclose(self) -> None:
        self.closed += 1


class FakeTTS:
    """Streaming TTS: one audio chunk per ``chunk_chars`` characters."""

    profile = "tts_reference"
    provider = "cartesia"
    model = "sonic-3.6"

    def __init__(self, *, chunk_chars: int = 8, chunk_ms: float = 20.0) -> None:
        self._chunk_chars = max(int(chunk_chars), 1)
        self._chunk_ms = chunk_ms
        self.texts: list[str] = []
        self.chunks = 0
        self.closed = 0

    async def stream(self, text: str) -> AsyncIterator[AudioChunk]:
        self.texts.append(text)
        for _ in range(0, len(text), self._chunk_chars):
            await asyncio.sleep(0)
            self.chunks += 1
            yield AudioChunk(data=frame_bytes(self._chunk_ms), sample_rate=SAMPLE_RATE)

    async def aclose(self) -> None:
        self.closed += 1


class BlockingTTS(FakeTTS):
    """TTS whose first chunk waits for an event: the barge-in window.

    ``started`` is set as soon as the provider was asked for audio, so a test can
    wait for the tutor to be speaking and then release the pipeline.
    """

    def __init__(self, *, chunk_chars: int = 8, chunk_ms: float = 20.0) -> None:
        super().__init__(chunk_chars=chunk_chars, chunk_ms=chunk_ms)
        self.release = asyncio.Event()
        self.started = asyncio.Event()
        self.blocked = False

    async def stream(self, text: str) -> AsyncIterator[AudioChunk]:
        self.texts.append(text)
        self.started.set()
        if not self.blocked:
            self.blocked = True
            await self.release.wait()
        for _ in range(0, len(text), self._chunk_chars):
            await asyncio.sleep(0)
            self.chunks += 1
            yield AudioChunk(data=frame_bytes(self._chunk_ms), sample_rate=SAMPLE_RATE)


class FakeTransport:
    """Scripted microphone plus a recorder of everything written to the room."""

    def __init__(
        self,
        script: Sequence[AudioFrame] = (),
        *,
        frame_delay_s: float = 0.0,
    ) -> None:
        self._script = list(script)
        self._delay_s = frame_delay_s
        self.written: list[AudioChunk] = []
        self.clears = 0
        self.closed = 0
        self.data: list[tuple[str, Mapping[str, Any]]] = []

    async def frames(self) -> AsyncIterator[AudioFrame]:
        for frame in self._script:
            if self._delay_s:
                await asyncio.sleep(self._delay_s)
            yield frame

    async def write_audio(self, chunk: AudioChunk) -> None:
        self.written.append(chunk)

    async def clear_audio(self) -> None:
        self.clears += 1

    async def publish_data(self, topic: str, payload: Mapping[str, Any]) -> None:
        self.data.append((topic, payload))

    async def close(self) -> None:
        self.closed += 1

    @property
    def written_ms(self) -> float:
        return sum(chunk.duration_ms for chunk in self.written)


class BlockingTransport(FakeTransport):
    """Transport whose first write blocks: the window where a barge-in happens.

    ``first_write`` is set when the writer is parked and ``write_release`` frees
    it, so a test can prove that the audio produced meanwhile was dropped instead
    of being played.
    """

    def __init__(self, script: Sequence[AudioFrame] = (), *, frame_delay_s: float = 0.0) -> None:
        super().__init__(script, frame_delay_s=frame_delay_s)
        self.first_write = asyncio.Event()
        self.write_release = asyncio.Event()

    async def write_audio(self, chunk: AudioChunk) -> None:
        self.first_write.set()
        await self.write_release.wait()
        self.written.append(chunk)


class FakeDetector:
    """Scripted semantic end-of-turn scores (``None`` = no opinion)."""

    def __init__(self, scores: Sequence[float | None] | float | None = None) -> None:
        if isinstance(scores, (int, float)) or scores is None:
            self._scores: list[float | None] = []
            self._default: float | None = scores  # type: ignore[assignment]
        else:
            self._scores = list(scores)
            self._default = None
        self.pushed: list[bool] = []
        self.calls = 0

    def push_audio(self, frame: AudioFrame, *, is_speech: bool) -> None:
        self.pushed.append(is_speech)

    async def turn_complete(self, *, transcript: str, silence_ms: float) -> float | None:
        self.calls += 1
        if self._scores:
            return self._scores.pop(0)
        return self._default


class FakeLLM:
    """LLM stub that counts ``stream`` calls (one per turn is the contract)."""

    profile = "voice_fast"

    def __init__(self, answers: Sequence[str] = ("Let's look at the numbers.",)) -> None:
        self._answers = list(answers)
        self.calls: list[list[Any]] = []
        self.session_ids: list[str | None] = []
        self.closed = 0

    def stream(
        self, messages: Sequence[Any], *, session_id: str | None = None
    ) -> AsyncIterator[str]:
        self.calls.append(list(messages))
        self.session_ids.append(session_id)
        answer = self._answers.pop(0) if self._answers else "Right."

        async def generator() -> AsyncIterator[str]:
            for index, word in enumerate(answer.split(" ")):
                await asyncio.sleep(0)
                yield word if index == 0 else f" {word}"

        return generator()


class FakeBackend:
    """The ``/internal`` calls, recorded instead of sent (T3.3 + T4.2 uploads)."""

    def __init__(
        self,
        context: SessionContext,
        *,
        fail_turns: bool = False,
        fail_usage: bool = False,
        fail_end: bool = False,
        fail_utterances: bool = False,
        fail_keys: bool = False,
        upload_delay_s: float = 0.0,
        verbatim: Mapping[int, Mapping[str, Any]] | None = None,
        provider_keys: Mapping[str, str] | None = None,
    ) -> None:
        self.context = context
        self.fail_turns = fail_turns
        self.fail_usage = fail_usage
        self.fail_end = fail_end
        self.fail_utterances = fail_utterances
        self.fail_keys = fail_keys
        #: Answer of ``GET /internal/providers/keys`` (BYOK plan §1).
        self.provider_keys: dict[str, str] = dict(provider_keys or {})
        self.keys_calls = 0
        #: Answers of the turn-verbatim route, keyed by ``turn_index`` (T5.3).
        self.verbatim: dict[int, Mapping[str, Any]] = {
            int(turn): dict(payload) for turn, payload in (verbatim or {}).items()
        }
        #: How long ``post_utterance`` pretends the network takes (T4.2 overhead test).
        self.upload_delay_s = upload_delay_s
        self.turns: list[list[dict[str, Any]]] = []
        self.usage: list[dict[str, Any]] = []
        self.utterances: list[dict[str, Any]] = []
        #: Order of the calls, so a test can prove the fork drained before the end.
        self.order: list[str] = []
        self.ended = 0
        self.closed = 0

    async def get_context(self, session_id: str) -> SessionContext:
        return self.context

    async def post_turns(
        self, session_id: str, turns: Sequence[Mapping[str, Any]]
    ) -> Mapping[str, Any]:
        from voice_engine.errors import BackendError

        if self.fail_turns:
            raise BackendError("turns endpoint down")
        self.turns.append([dict(turn) for turn in turns])
        self.order.append("turns")
        return {"recorded": len(turns)}

    async def post_usage(
        self,
        *,
        session_id: str,
        mode: str,
        records: Sequence[UsageRecord],
        spans: TurnSpans,
        turn_index: int | None = None,
    ) -> Mapping[str, Any]:
        from voice_engine.errors import BackendError

        if self.fail_usage:
            raise BackendError("usage endpoint down")
        self.usage.append(
            {
                "session_id": session_id,
                "mode": mode,
                "records": [record.as_wire() for record in records],
                "spans": spans.as_wire(),
                "turn_index": turn_index,
            }
        )
        self.order.append("usage")
        return {"recorded": len(records)}

    async def end_session(self, session_id: str) -> Mapping[str, Any]:
        from voice_engine.errors import BackendError

        if self.fail_end:
            raise BackendError("end endpoint down")
        self.ended += 1
        self.order.append("end")
        return {"session_id": session_id, "already_ended": self.ended > 1}

    async def post_utterance(
        self,
        session_id: str,
        *,
        turn_index: int,
        speaker: str,
        wav: bytes,
        duration_ms: float | None = None,
        content_type: str = "audio/wav",
    ) -> Mapping[str, Any]:
        """Record one forked turn (T4.2); ``fail_utterances`` simulates MinIO down."""
        from voice_engine.errors import BackendError

        if self.upload_delay_s:
            await asyncio.sleep(self.upload_delay_s)
        if self.fail_utterances:
            raise BackendError("utterances endpoint down")
        self.order.append("utterance")
        self.utterances.append(
            {
                "session_id": session_id,
                "turn_index": turn_index,
                "speaker": speaker,
                "wav": wav,
                "duration_ms": duration_ms,
                "content_type": content_type,
            }
        )
        return {"utterance_id": f"utt-{turn_index}", "created": True}

    async def get_utterance_verbatim(
        self, session_id: str, turn_index: int, *, speaker: str = "learner"
    ) -> Mapping[str, Any]:
        """Serve one turn's verbatim (T5.3); a turn without a row is a 404."""
        from voice_engine.errors import SessionNotFound

        payload = self.verbatim.get(int(turn_index))
        if payload is None:
            raise SessionNotFound(f"utterance {turn_index} of session {session_id} is pending")
        return dict(payload)

    async def fetch_provider_keys(self) -> Mapping[str, str]:
        """Serve the BYOK provider keys (plan §1); ``fail_keys`` simulates an outage."""
        from voice_engine.errors import BackendError

        self.keys_calls += 1
        if self.fail_keys:
            raise BackendError("providers keys endpoint down")
        return dict(self.provider_keys)

    async def aclose(self) -> None:
        self.closed += 1


PREFIX = "You are Coach, a demanding conversation partner.\n"


def make_context(**overrides: Any) -> SessionContext:
    """A valid :class:`SessionContext` whose prefix hash is consistent."""
    prefix = overrides.pop("prefix", PREFIX)
    values: dict[str, Any] = {
        "session_id": "8d1c0a2e-4f3b-4a5c-9d6e-7f8091a2b3c4",
        "user_id": 7,
        "kind": "roleplay",
        "engine": "cascade",
        "mode": "A",
        "persona": "sceptical_director",
        "scenario": "prag_refuse_01",
        "prefix": prefix,
        "prefix_sha256": hashlib.sha256(prefix.encode("utf-8")).hexdigest(),
        "tail": "[SESSION_CONTEXT]\nengine: A\n\n[HIDDEN_TARGETS]\n- (none)\n\n"
        "[ACOUSTIC_EVIDENCE]\nnone\n",
        "profile": SessionProfile(
            mode="A",
            llm=ProviderRef(profile="voice_fast", provider="openrouter", model="fake/fast"),
            stt=ProviderRef(profile="stt_stream", provider="deepgram", model="flux-general-en"),
            tts=ProviderRef(profile="tts_reference", provider="cartesia", model="sonic-3.6"),
        ),
        "flags": SessionFlags(active_profile="lite", voice_profile="voice_fast"),
    }
    values.update(overrides)
    return SessionContext(**values)


def make_settings(**overrides: Any) -> Settings:
    """Small, fast settings: short endpoints so tests never wait on wall time."""
    values: dict[str, Any] = {
        "endpoint_min_silence_ms": 100.0,
        "hesitation_ms": 2000.0,
        "hard_endpoint_ms": 3000.0,
        "vad_preroll_frames": 2,
        "vad_min_speech_frames": 2,
        "tts_sentence_max_chars": 40,
    }
    values.update(overrides)
    return replace(Settings(), **values)


async def wait_until(
    predicate: Callable[[], bool], *, timeout_s: float = 10.0, interval_s: float = 0.001
) -> None:
    """Busy-wait (with ``await``) until ``predicate`` is true; fail on timeout.

    The generous default is for CI: these predicates complete in microseconds on an
    idle machine, but a 2-core shared runner can starve the event loop while other
    jobs build the same repository.  The wait still fails fast when the pipeline is
    genuinely broken.
    """
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(interval_s)
    raise AssertionError(f"condition not met within {timeout_s}s")


@dataclass
class Recorder:
    """Shared counters for assertions across fakes."""

    values: dict[str, float] = field(default_factory=dict)

    def add(self, name: str, amount: float = 1.0) -> None:
        self.values[name] = self.values.get(name, 0.0) + amount

    def get(self, name: str) -> float:
        return self.values.get(name, 0.0)

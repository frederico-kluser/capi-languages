"""Mode B (full-duplex Realtime) offline: ROADMAP T4.1 acceptance criteria.

There is no network and no key here: the provider is a *scripted* WebSocket
(``ScriptedRealtimeSocket``) and the room is a *demand-driven* transport, so the
suite decides exactly how much audio is appended before each server event.  That
is what makes the real-time state machine (turn ledger, barge-in, out-of-band
responses) deterministic instead of timing-dependent.

The rules under test are the ones §7 T4.1 lists: the §R1 handshake shape, the
A.1b prompt, "the transcript is display-only", "out-of-band never pollutes the
conversation", "the fork still sees every learner turn", the graceful fallback to
Mode A and the A↔B switch.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

import pytest

from tests.fakes import (
    FakeBackend,
    FakeDetector,
    FakeLLM,
    FakeSTT,
    FakeTransport,
    FakeTTS,
    FakeVAD,
    frame_bytes,
    frames,
)
from voice_engine.adapters import AudioChunk, AudioFrame
from voice_engine.app import build_pipeline
from voice_engine.config import Settings
from voice_engine.context import (
    Message,
    ProviderRef,
    SessionContext,
    SessionFlags,
    SessionProfile,
)
from voice_engine.errors import EngineDependencyError, PipelineError
from voice_engine.pipelines.live import LiveVoicePipeline
from voice_engine.pipelines.mode_a_cascade import ModeACascadePipeline
from voice_engine.pipelines.mode_b_realtime import (
    MEASURED_FROM_TODO,
    REALTIME_PROFILE,
    Diagnosis,
    Engine,
    LearnerTurnAudio,
    ModeBRealtimePipeline,
    RealtimeError,
    RealtimeProfile,
    build_instructions,
    load_catalog,
    load_realtime_instructions,
    realtime_url,
    select_engine,
)

SAMPLE_RATE = 16_000
FRAME_MS = 20.0
FRAME_BYTES = len(frame_bytes(FRAME_MS))  # 640 bytes = 20 ms of PCM16 @ 16 kHz
MODEL_BASE_URL = "https://api.openai.com/v1"


# --------------------------------------------------------------------------- #
# Fakes: a scripted provider socket and a demand-driven room
# --------------------------------------------------------------------------- #
class GatedTransport:
    """Room whose microphone only produces what the test feeds it.

    The pipeline's reader task blocks on the queue, so a scripted server event can
    never race the audio: :class:`Feed` puts the frames in and waits until the
    socket has received exactly that many bytes.
    """

    def __init__(self) -> None:
        self._frames: asyncio.Queue[AudioFrame | None] = asyncio.Queue()
        self.written: list[AudioChunk] = []
        self.clears = 0
        self.closed = 0
        self.data: list[tuple[str, dict[str, Any]]] = []

    async def frames(self) -> AsyncIterator[AudioFrame]:
        while True:
            frame = await self._frames.get()
            if frame is None:
                return
            yield frame

    async def feed(self, scripted: Sequence[AudioFrame]) -> None:
        for frame in scripted:
            self._frames.put_nowait(frame)

    async def end_input(self) -> None:
        self._frames.put_nowait(None)

    async def write_audio(self, chunk: AudioChunk) -> None:
        self.written.append(chunk)

    async def clear_audio(self) -> None:
        self.clears += 1

    async def publish_data(self, topic: str, payload: Mapping[str, Any]) -> None:
        self.data.append((topic, dict(payload)))

    async def close(self) -> None:
        self.closed += 1

    @property
    def written_ms(self) -> float:
        return sum(chunk.duration_ms for chunk in self.written)


@dataclass(frozen=True)
class Feed:
    """Script step: feed ``speech`` + ``silence`` frames and wait until sent."""

    speech: int = 0
    silence: int = 0


@dataclass(frozen=True)
class WaitFor:
    """Script step: let the pipeline run until ``predicate`` holds."""

    predicate: Callable[[ScriptedRealtimeSocket], bool]


@dataclass(frozen=True)
class EndInput:
    """Script step: the LiveKit room stops producing microphone frames."""


class ScriptedRealtimeSocket:
    """The fake WebSocket: records client events and plays a scripted server side."""

    def __init__(
        self,
        script: Sequence[Any] = (),
        *,
        transport: GatedTransport | None = None,
    ) -> None:
        self.sent: list[dict[str, Any]] = []
        self.closed = 0
        self._script = list(script)
        self._transport = transport
        self._closed_event = asyncio.Event()

    # -- client side ---------------------------------------------------------
    async def send(self, payload: Mapping[str, Any]) -> None:
        self.sent.append(dict(payload))

    async def close(self) -> None:
        self.closed += 1
        self._closed_event.set()

    # -- server side ---------------------------------------------------------
    async def events(self) -> AsyncIterator[Mapping[str, Any]]:
        for step in self._script:
            if isinstance(step, Feed):
                await self._feed(step)
            elif isinstance(step, WaitFor):
                await self._wait_until(step.predicate)
            elif isinstance(step, EndInput):
                if self._transport is not None:
                    await self._transport.end_input()
            elif step is None:
                await self._closed_event.wait()
                return
            else:
                yield step

    async def _feed(self, step: Feed) -> None:
        if self._transport is None:
            raise AssertionError("the script feeds audio but no transport was given")
        before = self.audio_bytes
        await self._transport.feed(frames("s", count=step.speech) + frames("q", count=step.silence))
        expected = before + (step.speech + step.silence) * FRAME_BYTES
        await self._wait_until(lambda socket: socket.audio_bytes >= expected)

    async def _wait_until(self, predicate: Callable[[ScriptedRealtimeSocket], bool]) -> None:
        for _ in range(4000):
            if predicate(self):
                return
            await asyncio.sleep(0.001)
        raise AssertionError("the pipeline did not reach the scripted point in time")

    # -- assertion helpers ---------------------------------------------------
    @property
    def types(self) -> list[str]:
        return [str(event.get("type") or "") for event in self.sent]

    @property
    def appended(self) -> list[dict[str, Any]]:
        return [event for event in self.sent if event.get("type") == "input_audio_buffer.append"]

    @property
    def appended_pcm16(self) -> bytes:
        return b"".join(base64.b64decode(str(event["audio"])) for event in self.appended)

    @property
    def audio_bytes(self) -> int:
        return len(self.appended_pcm16)

    def first(self, kind: str) -> dict[str, Any]:
        for event in self.sent:
            if event.get("type") == kind:
                return event
        raise AssertionError(f"the worker never sent {kind}: {self.types}")

    def of(self, kind: str) -> list[dict[str, Any]]:
        return [event for event in self.sent if event.get("type") == kind]


class FakeConnector:
    """Records the handshake arguments instead of opening a socket."""

    def __init__(self, socket: ScriptedRealtimeSocket) -> None:
        self._socket = socket
        self.calls: list[tuple[str, str]] = []

    async def connect(self, *, url: str, api_key: str) -> ScriptedRealtimeSocket:
        self.calls.append((url, api_key))
        return self._socket


class FailingConnector:
    """Handshake that never completes (the provider is unreachable)."""

    def __init__(self, error: BaseException) -> None:
        self._error = error
        self.calls = 0

    async def connect(self, *, url: str, api_key: str) -> ScriptedRealtimeSocket:
        self.calls += 1
        raise self._error


class RecordingFork:
    """The T4.2 seam: records every learner turn the pipeline hands over."""

    def __init__(self) -> None:
        self.turns: list[LearnerTurnAudio] = []
        self.drains = 0

    async def on_learner_turn(self, turn: LearnerTurnAudio) -> None:
        self.turns.append(turn)

    async def drain(self) -> None:
        self.drains += 1


# --------------------------------------------------------------------------- #
# Fixtures, context and the server scripts
# --------------------------------------------------------------------------- #
def _catalog() -> dict[str, Any]:
    """The real ``config/providers.yaml`` (read-only, no copy of the ids here)."""
    return dict(load_catalog(Settings.from_env({})))


def _realtime_model() -> str:
    profiles = _catalog()["profiles"]
    return str(profiles[REALTIME_PROFILE]["model"])


PREFIX = "You are Coach, a demanding conversation partner.\n"
TAIL = (
    "[SESSION_CONTEXT]\nengine: realtime\npersona: sceptical_director\n\n"
    "[HIDDEN_TARGETS]\n- (none)\n\n[ACOUSTIC_EVIDENCE]\nnone\n"
)


def _context(**overrides: Any) -> SessionContext:
    """A Mode B session context, as ``GET /internal/sessions/{id}/context`` sends it."""
    prefix = overrides.pop("prefix", PREFIX)
    values: dict[str, Any] = {
        "session_id": "3f6c1a54-9b21-4b9f-8f4e-1a2b3c4d5e6f",
        "user_id": 7,
        "kind": "roleplay",
        "engine": "realtime",
        "mode": "B",
        "persona": "sceptical_director",
        "scenario": "prag_refuse_01",
        "prefix": prefix,
        "prefix_sha256": hashlib.sha256(prefix.encode("utf-8")).hexdigest(),
        "tail": overrides.pop("tail", TAIL),
        "profile": SessionProfile(
            mode="B",
            llm=ProviderRef(profile=REALTIME_PROFILE, provider="openai", model=_realtime_model()),
        ),
        "flags": SessionFlags(active_profile="elite", voice_profile="voice_nuance", realtime=True),
    }
    values.update(overrides)
    return SessionContext(**values)


def _settings(**overrides: Any) -> Settings:
    """Worker settings with the real providers.yaml mounted and a fake key."""
    base = replace(
        Settings.from_env({}),
        openai_api_key="sk-test-key",
        endpoint_min_silence_ms=100.0,
        hesitation_ms=2000.0,
        hard_endpoint_ms=3000.0,
        vad_preroll_frames=2,
        vad_min_speech_frames=2,
        tts_sentence_max_chars=40,
    )
    return replace(base, **overrides)


def _profile(settings: Settings | None = None) -> RealtimeProfile:
    settings = settings or _settings()
    return RealtimeProfile.from_catalog(load_catalog(settings), model=_realtime_model())


def _pipeline(
    script: Sequence[Any],
    *,
    transport: GatedTransport | None = None,
    context: SessionContext | None = None,
    settings: Settings | None = None,
    profile: RealtimeProfile | None = None,
    backend: FakeBackend | None = None,
    fork: Any = None,
    connector: Any = None,
    diagnostic: Callable[[Any], dict[str, Any] | None] | None = None,
) -> tuple[
    ModeBRealtimePipeline, ScriptedRealtimeSocket, GatedTransport, Any, FakeBackend
]:
    """Build a Mode B pipeline wired to the scripted socket and the gated room."""
    context = context or _context()
    settings = settings or _settings()
    transport = transport or GatedTransport()
    socket = ScriptedRealtimeSocket(script, transport=transport)
    resolved_connector: Any = connector if connector is not None else FakeConnector(socket)
    backend = backend or FakeBackend(context)
    resolved_fork: Any = fork if fork is not None else RecordingFork()
    pipeline = ModeBRealtimePipeline(
        transport=transport,
        context=context,
        settings=settings,
        backend=backend,
        profile=profile or _profile(settings),
        instructions=build_instructions(load_realtime_instructions(settings), context.tail),
        url=realtime_url(settings.openai_base_url or MODEL_BASE_URL, _realtime_model()),
        api_key=settings.openai_api_key,
        connector=resolved_connector,
        vad=FakeVAD(),
        fork=resolved_fork,
        diagnostic=diagnostic,
    )
    return pipeline, socket, transport, resolved_connector, backend


def _created(*, response_id: str = "resp_1", conversation_id: str | None = "conv_1") -> dict[str, Any]:
    return {
        "type": "response.created",
        "response": {"id": response_id, "conversation_id": conversation_id},
    }


def _audio_delta(
    *, response_id: str = "resp_1", delta_ms: float = FRAME_MS
) -> dict[str, Any]:
    payload = base64.b64encode(frame_bytes(delta_ms)).decode("ascii")
    return {"type": "response.audio.delta", "response_id": response_id, "delta": payload}


def _done(*, response_id: str = "resp_1", conversation_id: str | None = "conv_1") -> dict[str, Any]:
    return {
        "type": "response.done",
        "response": {
            "id": response_id,
            "conversation_id": conversation_id,
            "usage": {"input_tokens": 128, "output_tokens": 64},
        },
    }


def _turn_steps(
    *,
    learner: str,
    answer: str,
    response_id: str = "resp_1",
    speech: int = 30,
    silence: int = 12,
    deltas: int = 3,
) -> list[Any]:
    """One complete learner turn, in the order the provider emits it."""
    return [
        Feed(speech=speech, silence=silence),
        {"type": "input_audio_buffer.speech_started"},
        {"type": "input_audio_buffer.speech_stopped"},
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "transcript": learner,
        },
        _created(response_id=response_id),
        {"type": "response.audio_transcript.delta", "response_id": response_id, "delta": answer},
        *[_audio_delta(response_id=response_id) for _ in range(deltas)],
        {
            "type": "response.audio_transcript.done",
            "response_id": response_id,
            "transcript": answer,
        },
        _done(response_id=response_id),
    ]


LEARNER_ONE = "I want to discuss the deadline."
ANSWER_ONE = "Which number matters most?"
LEARNER_TWO = "The one on the second page."
ANSWER_TWO = "Then defend it."


def _session_created() -> dict[str, Any]:
    return {"type": "session.created", "session": {"id": "sess_1"}}


def _one_turn_script() -> list[Any]:
    return [
        _session_created(),
        *_turn_steps(learner=LEARNER_ONE, answer=ANSWER_ONE),
    ]


def _two_turn_script() -> list[Any]:
    return [
        _session_created(),
        *_turn_steps(learner=LEARNER_ONE, answer=ANSWER_ONE, response_id="resp_1"),
        *_turn_steps(learner=LEARNER_TWO, answer=ANSWER_TWO, response_id="resp_2"),
    ]


# --------------------------------------------------------------------------- #
# 1. Handshake: the shape §R1 verified
# --------------------------------------------------------------------------- #
async def test_the_session_update_uses_the_verified_turn_detection_shape() -> None:
    pipeline, socket, _transport, connector, _backend = _pipeline(_one_turn_script())

    await pipeline.run()

    update = socket.sent[0]
    assert update["type"] == "session.update"
    session = update["session"]
    assert session["type"] == "realtime"
    assert session["model"] == _realtime_model()
    # §R1: `semantic_vad` with `eagerness: auto` lives in audio.input.turn_detection.
    assert session["audio"]["input"]["turn_detection"] == {
        "type": "semantic_vad",
        "eagerness": "auto",
    }
    assert "turn_detection" not in session, "turn_detection is not a session-level field (§R1)"
    # §R1: `conversation: "none"` belongs to response.create, never to the handshake.
    assert "conversation" not in session
    assert session["audio"]["input"]["format"] == {"type": "audio/pcm", "rate": SAMPLE_RATE}
    assert session["audio"]["output"]["format"] == {"type": "audio/pcm", "rate": SAMPLE_RATE}
    # ADR-009: the key travels in the connector call (Authorization header), nowhere else.
    assert connector.calls == [
        (f"wss://api.openai.com/v1/realtime?model={_realtime_model()}", "sk-test-key")
    ]
    assert "sk-test-key" not in json.dumps(socket.sent)


async def test_the_instructions_are_appendix_a1b_plus_the_session_tail() -> None:
    pipeline, socket, _transport, _connector, _backend = _pipeline(_one_turn_script())

    await pipeline.run()

    instructions = socket.sent[0]["session"]["instructions"]
    variant = load_realtime_instructions()
    assert instructions.startswith(variant)
    assert instructions.endswith(TAIL), "the A.2 tail must stay the last block (A.1b parity)"
    # The A.1b variant replaces A.1 for Realtime: the A.1 prefix is never sent.
    assert PREFIX.strip() not in instructions


def test_the_realtime_variant_keeps_the_mode_a_rules() -> None:
    """A.1b is shorter than A.1, not laxer (ROADMAP T4.1 acceptance)."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    core = (root / "content" / "prompts" / "tutor_core.txt").read_text(encoding="utf-8")
    variant = load_realtime_instructions()
    for rule in (
        "praise the learner's English, fluency, accent or progress",
        "at most ONE critical error per turn",
        "END SESSION",
        "self-repair",
        "English only",
    ):
        assert rule.lower() in core.lower(), rule
        assert rule.lower() in variant.lower(), rule


# --------------------------------------------------------------------------- #
# 2. Audio framing and the fork (parity with Mode A / T4.2)
# --------------------------------------------------------------------------- #
async def test_audio_is_appended_as_base64_pcm16_in_order() -> None:
    fork = RecordingFork()
    pipeline, socket, _transport, _connector, _backend = _pipeline(
        _one_turn_script(), fork=fork
    )

    await pipeline.run()

    appended = socket.appended
    assert len(appended) == 42  # 30 speech + 12 silence, one event per frame
    assert all(len(base64.b64decode(event["audio"])) == FRAME_BYTES for event in appended)
    assert len(fork.turns) == 1
    # Byte-for-byte: what the provider received is what the fork will turn into a WAV.
    assert socket.appended_pcm16 == fork.turns[0].pcm16


async def test_the_fork_sees_every_learner_turn_like_mode_a() -> None:
    fork = RecordingFork()
    pipeline, socket, _transport, _connector, backend = _pipeline(
        _two_turn_script(), fork=fork
    )

    result = await pipeline.run()

    # Same script through the Mode A cascade: the turn count must match.
    mode_a = ModeACascadePipeline(
        transport=FakeTransport(frames("s", count=30) + frames("q", count=12)
                                + frames("s", count=30) + frames("q", count=12)),
        vad=FakeVAD(),
        barge_in_vad=FakeVAD(),
        stt=FakeSTT([LEARNER_ONE, LEARNER_TWO]),
        tts=FakeTTS(),
        llm=FakeLLM([ANSWER_ONE, ANSWER_TWO]),
        context=_context(engine="cascade", mode="A"),
        settings=_settings(),
        backend=FakeBackend(_context()),
        detector=FakeDetector(0.9),
    )
    mode_a_result = await mode_a.run()

    assert len(result.turns) == 2
    assert len(mode_a_result.turns) == 2, "Mode A and Mode B must produce the same turns"
    assert [turn.turn_index for turn in fork.turns] == [0, 1]
    # The two forked windows are the whole appended stream, in order, with no gaps.
    assert fork.turns[0].pcm16 + fork.turns[1].pcm16 == socket.appended_pcm16
    assert [turn.transcript for turn in fork.turns] == [LEARNER_ONE, LEARNER_TWO]
    assert fork.turns[0].sample_rate == SAMPLE_RATE
    assert fork.turns[0].session_id == pipeline.session_id
    # One fork per learner turn, exactly like the turn record.
    assert len(backend.turns) == 2


async def test_the_real_t4_2_fork_receives_one_wav_per_learner_turn() -> None:
    """Wiring proof with ``pipelines/fork.py`` (T4.2), not just the protocol."""
    from voice_engine.pipelines.fork import AudioFork, ForkSettings

    class WavSink:
        def __init__(self) -> None:
            self.uploads: list[dict[str, Any]] = []

        async def post_utterance(
            self,
            session_id: str,
            *,
            turn_index: int,
            speaker: str,
            wav: bytes,
            duration_ms: float | None = None,
            content_type: str = "audio/wav",
        ) -> dict[str, Any]:
            self.uploads.append(
                {
                    "session_id": session_id,
                    "turn_index": turn_index,
                    "speaker": speaker,
                    "wav": wav,
                    "duration_ms": duration_ms,
                }
            )
            return {"utterance_id": f"utt_{turn_index}"}

    sink = WavSink()
    fork = AudioFork(session_id=_context().session_id, sink=sink, settings=ForkSettings())
    pipeline, socket, _transport, _connector, _backend = _pipeline(_two_turn_script(), fork=fork)

    await pipeline.run()

    # close() drained the fork *before* ending the session: nothing is pending here.
    assert fork.pending_uploads == 0
    assert [upload["turn_index"] for upload in sink.uploads] == [0, 1]
    assert all(upload["wav"][:4] == b"RIFF" for upload in sink.uploads)
    assert all(upload["speaker"] == "learner" for upload in sink.uploads)
    assert all(upload["session_id"] == pipeline.session_id for upload in sink.uploads)
    # The WAV of each turn is exactly the audio the provider received for it.
    payloads = [upload["wav"][44:] for upload in sink.uploads]  # 44-byte RIFF header
    assert payloads[0] + payloads[1] == socket.appended_pcm16


# --------------------------------------------------------------------------- #
# 3. The transcript is display-only and never evidence
# --------------------------------------------------------------------------- #
async def test_the_realtime_transcript_is_display_only_and_never_evidence() -> None:
    pipeline, socket, _transport, _connector, backend = _pipeline(_one_turn_script())

    await pipeline.run()

    learner, tutor = backend.turns[0]
    # The only payload the worker is allowed to send: the T3.3 display turn.
    display_keys = {"turn_index", "speaker", "text", "duration_ms", "barge_in", "timings"}
    assert set(learner) == display_keys
    assert set(tutor) == {"turn_index", "speaker", "text", "duration_ms"}
    assert learner["speaker"] == "learner" and tutor["speaker"] == "tutor"
    assert learner["text"] == LEARNER_ONE  # Realtime's transcript, for display
    assert tutor["text"] == ANSWER_ONE
    # Not a single evidence field exists on the wire (T4.2 owns the verbatim pass).
    wire = json.dumps({"turns": backend.turns, "sent": socket.sent})
    for forbidden in ("verbatim", "words_json", "azure", "capt", "transcript_verbatim"):
        assert forbidden not in wire, forbidden
    # The pipeline's own history is the conversation, not the evidence.
    assert pipeline.history == (Message("user", LEARNER_ONE), Message("assistant", ANSWER_ONE))


# --------------------------------------------------------------------------- #
# 4. Out-of-band responses never enter the conversation
# --------------------------------------------------------------------------- #
async def test_out_of_band_response_never_enters_the_conversation() -> None:
    def diagnostic(outcome: Any) -> dict[str, Any]:
        return {
            "instructions": "Return only a JSON object with the metrics.",
            "text": f"turn {outcome.turn_index}: {outcome.answer}",
        }

    script = [
        *_one_turn_script(),
        WaitFor(lambda socket: bool(socket.of("response.create"))),
        _created(response_id="resp_oob", conversation_id=None),
        {"type": "response.text.delta", "response_id": "resp_oob", "delta": '{"wpm": 112}'},
        _audio_delta(response_id="resp_oob"),
        {
            "type": "response.done",
            "response": {
                "id": "resp_oob",
                "conversation_id": None,
                "usage": {"input_tokens": 12, "output_tokens": 8},
            },
        },
    ]
    pipeline, socket, transport, _connector, backend = _pipeline(script, diagnostic=diagnostic)

    await pipeline.run()

    request = socket.first("response.create")
    assert request["response"]["conversation"] == "none", "§R1: out-of-band response"
    assert request["response"]["modalities"] == ["text"]
    assert request["response"]["instructions"].startswith("Return only a JSON object")
    assert request["response"]["input"][0]["content"][0]["type"] == "input_text"

    # The diagnosis is telemetry: kept, never spoken and never turned into a turn.
    assert pipeline.diagnoses == (
        Diagnosis(
            response_id="resp_oob",
            text='{"wpm": 112}',
            usage={"input_tokens": 12, "output_tokens": 8},
        ),
    )
    assert len(backend.turns) == 1, "the out-of-band response is not a conversation turn"
    assert len(pipeline.turns) == 1
    assert transport.written_ms == 3 * FRAME_MS, "out-of-band audio never reaches the room"
    assert all("wpm" not in message.content for message in pipeline.history)
    assert pipeline.history == (Message("user", LEARNER_ONE), Message("assistant", ANSWER_ONE))


# --------------------------------------------------------------------------- #
# 5. Barge-in
# --------------------------------------------------------------------------- #
async def test_barge_in_cancels_the_response_and_records_the_interrupted_turn() -> None:
    script = [
        _session_created(),
        Feed(speech=30, silence=12),
        {"type": "input_audio_buffer.speech_started"},
        {"type": "input_audio_buffer.speech_stopped"},
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "transcript": LEARNER_ONE,
        },
        _created(),
        {"type": "response.audio_transcript.delta", "response_id": "resp_1", "delta": ANSWER_ONE},
        _audio_delta(),
        _audio_delta(),
        # The learner speaks over the tutor: the server reports speech again.
        {"type": "input_audio_buffer.speech_started"},
        _done(response_id="resp_1"),
        Feed(speech=26, silence=12),
        {"type": "input_audio_buffer.speech_started"},
        {"type": "input_audio_buffer.speech_stopped"},
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "transcript": LEARNER_TWO,
        },
        _created(response_id="resp_2"),
        _audio_delta(response_id="resp_2"),
        {"type": "response.audio_transcript.done", "response_id": "resp_2", "transcript": ANSWER_TWO},
        _done(response_id="resp_2"),
    ]
    pipeline, socket, transport, _connector, backend = _pipeline(script)

    result = await pipeline.run()

    assert transport.clears == 1, "the room must drop the audio already buffered"
    assert "response.cancel" in socket.types
    first, second = result.turns
    assert first.turn_index == 0 and first.barge_in is True
    assert first.end_reason == "barge_in"
    assert first.answer == ANSWER_ONE  # what had been transcribed before the cut
    assert second.turn_index == 1 and second.barge_in is False
    assert second.end_reason == "semantic"
    assert second.transcript == LEARNER_TWO
    assert len(backend.turns) == 2
    assert backend.turns[0][0]["barge_in"] is True


# --------------------------------------------------------------------------- #
# 6. Engine switch and graceful fallback (A↔B without a page reload)
# --------------------------------------------------------------------------- #
def test_the_engine_comes_from_the_session_context() -> None:
    assert Engine.from_context(_context()) is Engine.REALTIME
    assert Engine.from_context(_context(engine="cascade", mode="A")) is Engine.CASCADE
    # `engine` is authoritative; `mode` is only the fallback of an older backend.
    assert Engine.from_context(_context(engine="")) is Engine.REALTIME
    assert Engine.from_context(_context(engine="", mode="A", profile=SessionProfile(mode="A"))) is (
        Engine.CASCADE
    )
    with pytest.raises(PipelineError, match="not a voice conversation"):
        Engine.from_context(_context(engine="text"))


def test_a_missing_openai_key_falls_back_to_mode_a_with_a_reason() -> None:
    settings = _settings(openai_api_key="")
    context = _context()

    selection = select_engine(context, settings=settings)

    assert selection.requested is Engine.REALTIME
    assert selection.engine is Engine.CASCADE
    assert selection.fallback is True
    assert "OPENAI_API_KEY" in selection.reason

    pipeline = build_pipeline(
        context=context,
        transport=GatedTransport(),
        settings=settings,
        backend=FakeBackend(context),
        vad=FakeVAD(),
        barge_in_vad=FakeVAD(),
        stt=FakeSTT(),
        tts=FakeTTS(),
        llm=FakeLLM(),
        detector=FakeDetector(0.9),
    )
    assert isinstance(pipeline, ModeACascadePipeline)


def test_a_disabled_budget_profile_falls_back_to_mode_a() -> None:
    settings = _settings()
    context = _context(flags=SessionFlags(active_profile="lite", realtime=False))

    selection = select_engine(context, settings=settings)

    assert selection.engine is Engine.CASCADE
    assert "lite" in selection.reason and "§2.5" in selection.reason


def test_switching_the_engine_selects_the_pipeline_without_restarting() -> None:
    settings = _settings()
    cascade_context = _context(
        engine="cascade", mode="A", profile=SessionProfile(mode="A", llm=ProviderRef(profile="voice_fast", provider="openrouter", model="fake/fast"))
    )

    # The canonical catalogue is a BYOK live profile: an explicit cascade session is
    # redirected to the live engine (BYOK plan decision 2), never silently downgraded.
    cascade_selection = select_engine(cascade_context, settings=settings)
    assert cascade_selection.engine is Engine.LIVE
    assert "cascade" in cascade_selection.reason
    assert select_engine(_context(), settings=settings).engine is Engine.LIVE

    cascade = build_pipeline(
        context=cascade_context,
        transport=GatedTransport(),
        settings=settings,
        backend=FakeBackend(cascade_context),
        vad=FakeVAD(),
        barge_in_vad=FakeVAD(),
        stt=FakeSTT(),
        tts=FakeTTS(),
        llm=FakeLLM(),
        detector=FakeDetector(0.9),
    )
    realtime = build_pipeline(
        context=_context(),
        transport=GatedTransport(),
        settings=settings,
        backend=FakeBackend(_context()),
        vad=FakeVAD(),
    )
    assert isinstance(cascade, LiveVoicePipeline)
    assert isinstance(realtime, LiveVoicePipeline)


# --------------------------------------------------------------------------- #
# 7. Config: URL, profile, prompt
# --------------------------------------------------------------------------- #
def test_the_realtime_url_comes_from_openai_base_url_and_the_profile_model() -> None:
    model = _realtime_model()
    assert realtime_url("https://api.openai.com/v1", model) == (
        f"wss://api.openai.com/v1/realtime?model={model}"
    )
    assert realtime_url("http://127.0.0.1:8080/v1/", model) == (
        f"ws://127.0.0.1:8080/v1/realtime?model={model}"
    )
    with pytest.raises(EngineDependencyError, match="http"):
        realtime_url("api.openai.com", model)


def test_the_profile_is_read_from_providers_yaml_and_validated() -> None:
    profile = _profile()
    assert profile.provider == "openai"
    assert profile.turn_detection == {"type": "semantic_vad", "eagerness": "auto"}

    with pytest.raises(EngineDependencyError, match="turn_detection"):
        RealtimeProfile.from_catalog(
            {"profiles": {"realtime": {"provider": "openai", "model": "x", "params": {}}}}
        )
    with pytest.raises(EngineDependencyError, match="no model"):
        RealtimeProfile.from_catalog({"profiles": {"realtime": {"provider": "openai"}}})
    with pytest.raises(EngineDependencyError, match="realtime"):
        RealtimeProfile.from_catalog({"profiles": {}})


def test_the_transcription_model_is_wired_when_configured() -> None:
    settings = _settings(realtime_transcription_model="gpt-transcribe")
    profile = RealtimeProfile.from_catalog(
        load_catalog(settings),
        model=_realtime_model(),
        transcription_model=settings.realtime_transcription_model,
    )
    pipeline, _socket, _transport, _connector, _backend = _pipeline(
        _one_turn_script(), settings=settings, profile=profile
    )

    update = pipeline.session_update()
    assert update["session"]["audio"]["input"]["transcription"] == {"model": "gpt-transcribe"}


# --------------------------------------------------------------------------- #
# 8. Latency instrumentation (§R4.1) and the honest gaps
# --------------------------------------------------------------------------- #
async def test_spans_measure_the_worker_side_and_leave_the_sp_run_empty() -> None:
    pipeline, _socket, _transport, _connector, backend = _pipeline(_one_turn_script())

    result = await pipeline.run()

    spans = pipeline.spans
    assert spans.realtime_connect is not None and spans.realtime_connect >= 0
    assert spans.first_audio_delta is not None and spans.first_audio_delta >= 0
    assert spans.total is not None and spans.total >= spans.first_audio_delta
    # Measured-from-SP is a human run: empty plus a TODO marker, never a guess.
    assert spans.measured_from == ""
    assert spans.measured_from_todo == MEASURED_FROM_TODO
    assert "São Paulo" in MEASURED_FROM_TODO

    # Only the spans that exist in Mode B are reported: no invented STT/TTS hops.
    turn = result.turns[0]
    assert turn.spans.eot == pytest.approx(240.0)  # 12 frames of local silence
    assert turn.spans.llm_ttft is not None
    assert turn.spans.stt is None and turn.spans.tts_ttfb is None
    usage = backend.usage[0]
    assert usage["mode"] == "B"
    assert set(usage["spans"]) == {"eot", "llm_ttft"}
    assert usage["records"] == []  # no price for audio tokens yet (documented gap)


# --------------------------------------------------------------------------- #
# 9. Lifecycle and resilience
# --------------------------------------------------------------------------- #
async def test_the_session_ends_once_and_the_adapters_are_released() -> None:
    pipeline, socket, transport, _connector, backend = _pipeline(_one_turn_script())

    result = await pipeline.run()
    await pipeline.close()  # idempotent: a second close must not end the session twice

    assert result.closed is True
    assert backend.ended == 1
    assert backend.closed == 1
    assert transport.closed == 1
    assert socket.closed == 1
    assert result.end_state == {"session_id": pipeline.session_id, "already_ended": False}


async def test_a_provider_error_event_is_logged_and_the_turn_still_completes() -> None:
    script = [
        _session_created(),
        {
            "type": "error",
            "error": {"code": "unknown_parameter", "message": "unknown parameter 'foo'"},
        },
        *_turn_steps(learner=LEARNER_ONE, answer=ANSWER_ONE),
    ]
    pipeline, _socket, _transport, _connector, backend = _pipeline(script)

    result = await pipeline.run()

    assert pipeline.errors == ("unknown parameter 'foo'",)
    assert len(result.turns) == 1
    assert len(backend.turns) == 1


async def test_max_turns_stops_the_session_without_losing_the_recorded_turns() -> None:
    pipeline, _socket, _transport, _connector, backend = _pipeline(
        _two_turn_script(), settings=_settings(max_turns=1)
    )

    result = await pipeline.run()

    assert len(result.turns) == 1
    assert backend.ended == 1


async def test_the_idle_watchdog_ends_a_session_whose_room_is_gone() -> None:
    script = [_session_created(), EndInput(), None]
    pipeline, socket, _transport, _connector, backend = _pipeline(
        script, settings=_settings(realtime_idle_timeout_s=0.05)
    )

    result = await asyncio.wait_for(pipeline.run(), timeout=5.0)

    assert result.closed is True
    assert result.turns == ()
    assert backend.ended == 1
    assert socket.closed == 1


async def test_a_failed_handshake_ends_the_session_instead_of_hanging() -> None:
    connector = FailingConnector(RealtimeError("the provider refused the WebSocket"))
    pipeline, _socket, transport, _connector, backend = _pipeline(
        [], connector=connector
    )

    with pytest.raises(RealtimeError, match="refused"):
        await pipeline.run()

    assert connector.calls == 1
    assert backend.ended == 1, "a session that never connected must still be ended"
    assert transport.closed == 1
    assert pipeline.turns == ()


async def test_requesting_a_diagnosis_before_connecting_is_refused() -> None:
    pipeline, _socket, _transport, _connector, _backend = _pipeline([])

    with pytest.raises(PipelineError, match="not connected"):
        await pipeline.request_diagnosis(text="x")

"""The audio fork of T4.2: one valid WAV per turn, and no latency on the dialogue.

The suite drives the fork two ways:

* through :class:`voice_engine.pipelines.mode_a_cascade.ModeACascadePipeline`, to
  prove the branch is wired to the frames the dialogue STT actually received and
  that the last turn lands before ``session.ended``;
* directly, with a fake clock and a sink that blocks, to measure the only thing
  that matters for the acceptance criterion — the time the fork adds to the
  dialogue path (budget: 20 ms, ROADMAP T4.2) — and to prove the upload is not
  awaited there.

No provider, no SDK and no socket: the sink is the same ``FakeBackend`` the rest
of the suite uses.
"""

from __future__ import annotations

import asyncio
import io
import time
import wave
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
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
    make_context,
    make_settings,
)
from voice_engine.adapters import AudioFrame
from voice_engine.pipelines import fork as fork_module
from voice_engine.pipelines.fork import (
    AudioFork,
    AudioTurn,
    ForkSettings,
    build_fork,
)
from voice_engine.pipelines.mode_a_cascade import ModeACascadePipeline

ANSWER = "Which number matters most?"
SESSION_ID = "8d1c0a2e-4f3b-4a5c-9d6e-7f8091a2b3c4"

#: One ``AudioFrame`` of the fake transport is 20 ms of PCM16 at 16 kHz (640 bytes).
FRAME_BYTES = len(frame_bytes(20.0))


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
class FakeClock:
    """A nanosecond clock that only moves when the test says so."""

    def __init__(self) -> None:
        self._now = 0

    def __call__(self) -> int:
        return self._now

    def advance_ms(self, milliseconds: float) -> None:
        self._now += int(milliseconds * 1_000_000)


class BlockingSink:
    """Sink that parks inside ``post_utterance`` until the test releases it."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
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
    ) -> Mapping[str, Any]:
        self.started.set()
        await self.release.wait()
        self.uploads.append(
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


class CountingSink:
    """Sink that always fails and counts the attempts (retry contract)."""

    def __init__(self) -> None:
        self.attempts = 0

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
        self.attempts += 1
        raise RuntimeError("MinIO is down")


@dataclass(frozen=True)
class ModeBTurn:
    """Structural ``LearnerTurnAudio`` of T4.1 (no import of the Mode B module)."""

    session_id: str
    turn_index: int
    frames: tuple[AudioFrame, ...]
    sample_rate: int = 16_000
    num_channels: int = 1

    @property
    def pcm16(self) -> bytes:
        return b"".join(frame.data for frame in self.frames)

    @property
    def duration_ms(self) -> float:
        return sum(frame.duration_ms for frame in self.frames)


def _read_wav(data: bytes) -> tuple[Any, bytes]:
    with wave.open(io.BytesIO(data), "rb") as reader:
        return reader.getparams(), reader.readframes(reader.getnframes())


def _pipeline(
    *,
    script: Sequence[AudioFrame],
    backend: FakeBackend,
    fork: AudioFork | None,
    stt: FakeSTT | None = None,
    settings: Any | None = None,
    clock: Any | None = None,
) -> ModeACascadePipeline:
    context = make_context()
    kwargs: dict[str, Any] = {}
    if clock is not None:
        kwargs["clock"] = clock
    return ModeACascadePipeline(
        transport=FakeTransport(script),
        vad=FakeVAD(),
        barge_in_vad=FakeVAD(),
        stt=stt or FakeSTT(),
        tts=FakeTTS(),
        llm=FakeLLM([ANSWER]),
        context=context,
        settings=settings or make_settings(),
        backend=backend,
        detector=FakeDetector(0.9),
        fork=fork,
        **kwargs,
    )


# --------------------------------------------------------------------------- #
# One turn → one WAV of exactly the frames the dialogue STT received
# --------------------------------------------------------------------------- #
async def test_each_turn_becomes_a_valid_wav_through_the_backend() -> None:
    context = make_context()
    backend = FakeBackend(context)
    stt = FakeSTT(["I want to discuss the deadline."])
    fork = AudioFork(session_id=context.session_id, sink=backend)
    pipeline = _pipeline(script=frames("s", count=30) + frames("q", count=12), backend=backend, fork=fork, stt=stt)

    result = await pipeline.run()

    assert len(result.turns) == 1
    assert len(backend.utterances) == 1
    upload = backend.utterances[0]
    assert upload["session_id"] == context.session_id
    assert upload["turn_index"] == 0
    assert upload["speaker"] == "learner"
    assert upload["content_type"] == "audio/wav"

    params, payload = _read_wav(upload["wav"])
    assert (params.nchannels, params.sampwidth, params.framerate) == (1, 2, 16_000)
    # The fork's audio is exactly what the paid STT was billed for — no silence.
    assert payload == b"".join(frame.data for frame in stt.pushes)
    assert len(stt.pushes) == 30
    assert fork.stats.pushed_frames == 30
    assert fork.stats.turns_cut == 1
    assert fork.stats.turns_uploaded == 1
    assert upload["duration_ms"] == pytest.approx(FRAME_BYTES * 30 / 32.0, rel=1e-3)


async def test_silence_is_never_forked() -> None:
    context = make_context()
    backend = FakeBackend(context)
    fork = AudioFork(session_id=context.session_id, sink=backend)
    pipeline = _pipeline(script=frames("q", count=200), backend=backend, fork=fork)

    result = await pipeline.run()

    assert result.turns == ()
    assert backend.utterances == []
    assert fork.stats.pushed_frames == 0
    assert fork.stats.turns_uploaded == 0


async def test_a_turn_whose_transcript_is_empty_is_discarded() -> None:
    context = make_context()
    backend = FakeBackend(context)
    fork = AudioFork(session_id=context.session_id, sink=backend)
    pipeline = _pipeline(
        script=frames("s", count=30) + frames("q", count=12),
        backend=backend,
        fork=fork,
        stt=FakeSTT(["", ""]),
    )

    await pipeline.run()

    assert backend.utterances == [], "a turn the dialogue dropped is not evidence"
    assert fork.stats.turns_discarded == 1
    assert fork.stats.turns_cut == 0


async def test_the_last_turn_is_drained_before_session_ended() -> None:
    context = make_context()
    backend = FakeBackend(context, upload_delay_s=0.02)
    fork = AudioFork(session_id=context.session_id, sink=backend)
    pipeline = _pipeline(script=frames("s", count=30) + frames("q", count=12), backend=backend, fork=fork)

    await pipeline.run()

    assert backend.order.index("utterance") < backend.order.index("end")
    assert fork.pending_uploads == 0


# --------------------------------------------------------------------------- #
# The acceptance criterion: the dialogue path is not slowed down
# --------------------------------------------------------------------------- #
async def test_upload_is_not_awaited_on_the_dialogue_path() -> None:
    sink = BlockingSink()
    clock = FakeClock()
    fork = AudioFork(session_id=SESSION_ID, sink=sink, clock=clock)

    for index in range(100):
        fork.push(AudioFrame(data=frame_bytes(20.0), timestamp_ms=index * 20.0))
    task = fork.cut(turn_index=0)

    assert task is not None
    assert sink.started.is_set() is False, "the upload must not start inside push/cut"
    assert fork.stats.push_overhead_ms == 0.0
    assert fork.stats.cut_ns_max == 0

    # The test now "spends" 500 ms on the network; the dialogue path already moved on.
    clock.advance_ms(500)
    sink.release.set()
    await fork.drain()

    assert len(sink.uploads) == 1
    assert clock() == 500_000_000


async def test_the_fork_adds_less_than_20ms_to_the_dialogue_path() -> None:
    sink = BlockingSink()
    clock = FakeClock()
    settings = ForkSettings(max_turn_bytes=fork_module.DEFAULT_MAX_TURN_BYTES)
    fork = AudioFork(session_id=SESSION_ID, sink=sink, settings=settings, clock=clock)

    started = time.perf_counter()
    for index in range(250):  # 5 s of audio, pushed frame by frame
        fork.push(AudioFrame(data=frame_bytes(20.0), timestamp_ms=index * 20.0))
    task = fork.cut(turn_index=3)
    elapsed_ms = (time.perf_counter() - started) * 1000.0

    assert fork.stats.push_overhead_ms < 20.0
    assert fork.stats.cut_ns_max < 20_000_000
    assert elapsed_ms < 20.0, f"250 frames went through the dialogue path in {elapsed_ms:.2f} ms"

    sink.release.set()
    assert task is not None
    await task
    await fork.aclose()


async def test_a_failed_upload_is_retried_once_and_never_raised() -> None:
    sink = CountingSink()
    fork = AudioFork(
        session_id=SESSION_ID,
        sink=sink,
        settings=ForkSettings(upload_retries=1, retry_delay_s=0.0),
    )
    fork.push(AudioFrame(data=frame_bytes(20.0)))
    task = fork.cut(turn_index=0)
    assert task is not None
    await task

    assert sink.attempts == 2, "one retry, then the failure is logged"
    assert fork.stats.upload_failures == 1
    assert fork.stats.turns_uploaded == 0


async def test_a_failure_of_the_upload_does_not_break_the_session() -> None:
    context = make_context()
    backend = FakeBackend(context, fail_utterances=True)
    fork = AudioFork(session_id=context.session_id, sink=backend, settings=ForkSettings(upload_retries=0))
    pipeline = _pipeline(script=frames("s", count=30) + frames("q", count=12), backend=backend, fork=fork)

    result = await pipeline.run()

    assert len(result.turns) == 1 and result.turns[0].recorded is True
    assert backend.ended == 1
    assert fork.stats.upload_failures == 1


# --------------------------------------------------------------------------- #
# Mode B seam (T4.1) and the disabled switch
# --------------------------------------------------------------------------- #
async def test_mode_b_turns_produce_the_same_wav() -> None:
    sink = BlockingSink()
    sink.release.set()
    fork = AudioFork(session_id=SESSION_ID, sink=sink)
    turn = ModeBTurn(
        session_id=SESSION_ID,
        turn_index=4,
        frames=tuple(frames("s", count=10)),
    )

    await fork.on_learner_turn(turn)
    await fork.drain()

    assert len(sink.uploads) == 1
    upload = sink.uploads[0]
    assert upload["turn_index"] == 4
    params, payload = _read_wav(upload["wav"])
    assert (params.nchannels, params.sampwidth, params.framerate) == (1, 2, 16_000)
    assert payload == turn.pcm16
    assert upload["duration_ms"] == pytest.approx(200.0)
    assert fork.stats.turns_uploaded == 1


async def test_a_capped_turn_stays_a_valid_wav() -> None:
    sink = BlockingSink()
    sink.release.set()
    fork = AudioFork(
        session_id=SESSION_ID,
        sink=sink,
        settings=ForkSettings(max_turn_bytes=4 * FRAME_BYTES + 1),
    )
    for index in range(10):
        fork.push(AudioFrame(data=frame_bytes(20.0), timestamp_ms=index * 20.0))
    task = fork.cut(turn_index=0)
    assert task is not None
    await task

    assert fork.stats.truncated_turns == 1
    assert fork.stats.dropped_frames == 6
    params, payload = _read_wav(sink.uploads[0]["wav"])
    assert params.nframes == 4 * 320
    assert len(payload) == 4 * FRAME_BYTES


def test_build_fork_respects_the_environment_switch() -> None:
    assert build_fork(session_id=SESSION_ID, sink=BlockingSink(), settings=ForkSettings(enabled=False)) is None
    assert build_fork(session_id=SESSION_ID, sink=BlockingSink(), settings=ForkSettings()) is not None
    assert ForkSettings.from_env({"EP_FORK_ENABLED": "false"}).enabled is False
    assert ForkSettings.from_env({"EP_FORK_ENABLED": "1"}).enabled is True
    assert ForkSettings.from_env({"EP_FORK_MAX_TURN_BYTES": "8192"}).max_turn_bytes == 8192
    assert ForkSettings.from_env({"EP_FORK_UPLOAD_RETRIES": "3"}).upload_retries == 3


def test_the_session_id_is_taken_from_the_context_on_build() -> None:
    fork = build_fork(session_id=SESSION_ID, sink=BlockingSink(), settings=ForkSettings())
    assert fork is not None
    assert fork.session_id == SESSION_ID


async def test_an_odd_frame_is_dropped_instead_of_corrupting_the_wav() -> None:
    sink = BlockingSink()
    sink.release.set()
    fork = AudioFork(session_id=SESSION_ID, sink=sink)
    fork.push(AudioFrame(data=b"\x00"))
    fork.push(AudioFrame(data=frame_bytes(20.0)))
    task = fork.cut(turn_index=0)
    assert task is not None
    await task

    assert fork.stats.dropped_frames == 1
    _params, payload = _read_wav(sink.uploads[0]["wav"])
    assert len(payload) == FRAME_BYTES


def test_a_turn_without_audio_produces_nothing() -> None:
    fork = AudioFork(session_id=SESSION_ID, sink=BlockingSink())
    assert fork.cut(turn_index=0) is None
    assert fork.stats.turns_discarded == 1


def test_the_turn_duration_is_derived_from_the_payload() -> None:
    turn = AudioTurn(
        session_id=SESSION_ID,
        turn_index=0,
        speaker="learner",
        pcm=frame_bytes(20.0) * 3,
    )
    assert turn.duration_ms == pytest.approx(60.0)
    assert len(turn.to_wav()) == 44 + 3 * FRAME_BYTES


def test_an_empty_turn_cannot_become_a_wav() -> None:
    turn = AudioTurn(session_id=SESSION_ID, turn_index=0, speaker="learner", pcm=b"")
    with pytest.raises(fork_module.ForkError):
        turn.to_wav()

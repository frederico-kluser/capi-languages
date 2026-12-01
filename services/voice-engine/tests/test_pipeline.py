"""The Mode A cascade end to end, offline (ROADMAP T3.3 acceptance criteria).

Every hop is a fake: the scripted microphone frames are the only "input", so the
tests can drive an exact number of milliseconds of speech and silence and assert
what the pipeline paid for, recorded and emitted.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence

import pytest
from voice_engine.adapters import AudioFrame
from voice_engine.config import Settings
from voice_engine.context import SessionContext
from voice_engine.errors import ContextIntegrityError
from voice_engine.pipelines.mode_a_cascade import ModeACascadePipeline

from tests.fakes import (
    BlockingTransport,
    FakeBackend,
    FakeDetector,
    FakeLLM,
    FakeSTT,
    FakeTransport,
    FakeTTS,
    FakeVAD,
    frames,
    make_context,
    make_settings,
    wait_until,
)

ANSWER = "Which number matters most?"


def _script(*, speech: int = 30, silence: int = 12) -> list[AudioFrame]:
    return frames("s", count=speech) + frames("q", count=silence)


def _pipeline(
    *,
    script: Sequence[AudioFrame],
    transport: FakeTransport | None = None,
    backend: FakeBackend | None = None,
    llm: FakeLLM | None = None,
    stt: FakeSTT | None = None,
    tts: FakeTTS | None = None,
    detector: FakeDetector | None = None,
    context: SessionContext | None = None,
    settings: Settings | None = None,
    frame_delay_s: float = 0.0,
) -> ModeACascadePipeline:
    context = context or make_context()
    settings = settings or make_settings()
    transport = transport or FakeTransport(script, frame_delay_s=frame_delay_s)
    return ModeACascadePipeline(
        transport=transport,
        vad=FakeVAD(),
        barge_in_vad=FakeVAD(),
        stt=stt or FakeSTT(),
        tts=tts or FakeTTS(),
        llm=llm or FakeLLM([ANSWER]),
        context=context,
        settings=settings,
        backend=backend or FakeBackend(context),
        detector=detector if detector is not None else FakeDetector(0.9),
    )


# --------------------------------------------------------------------------- #
# One complete turn
# --------------------------------------------------------------------------- #
async def test_one_turn_is_measured_recorded_and_ended() -> None:
    context = make_context()
    backend = FakeBackend(context)
    llm = FakeLLM([ANSWER])
    stt = FakeSTT(["I want to discuss the deadline."])
    tts = FakeTTS()
    transport = FakeTransport(_script())
    pipeline = _pipeline(
        script=[],
        transport=transport,
        backend=backend,
        llm=llm,
        stt=stt,
        tts=tts,
        context=context,
    )

    result = await pipeline.run()

    assert result.closed is True
    assert len(result.turns) == 1
    turn = result.turns[0]
    assert turn.transcript == "I want to discuss the deadline."
    assert turn.answer == ANSWER
    assert turn.recorded is True
    assert turn.barge_in is False
    assert turn.end_reason == "semantic"
    assert turn.spans.stt is not None and turn.spans.stt >= 0
    assert turn.spans.eot == pytest.approx(100.0)  # the first check past 100 ms
    assert turn.spans.llm_ttft is not None
    assert turn.spans.tts_ttfb is not None
    assert turn.tts_characters == len(ANSWER)
    assert turn.stt_audio_ms > 0

    # One LLM stream, with the prefix first and the tail last (Appendix A.2).
    assert len(llm.calls) == 1
    prompt = llm.calls[0]
    assert prompt[0].content == context.prefix
    assert prompt[-1].content == context.tail
    assert prompt[-2].content == "I want to discuss the deadline."
    assert llm.session_ids == [context.session_id]

    # The STT only ever saw speech.
    assert stt.starts == 1
    assert stt.pushed_ms > 0
    assert all(any(frame.data) for frame in stt.pushes)

    # Both sides of the turn and the T2.3 usage were posted.
    assert len(backend.turns) == 1
    learner, tutor = backend.turns[0]
    assert learner["speaker"] == "learner" and tutor["speaker"] == "tutor"
    assert learner["text"] == turn.transcript
    assert tutor["text"] == ANSWER
    assert learner["timings"]["stt"] is not None
    assert learner["turn_index"] == tutor["turn_index"] == 0
    assert len(backend.usage) == 1
    units = {record["unit"] for record in backend.usage[0]["records"]}
    assert units == {"audio_seconds", "characters"}
    assert backend.usage[0]["spans"]["eot"] == pytest.approx(100.0)
    assert backend.usage[0]["mode"] == "A"

    # session.ended (§3.4 step 7) and every adapter released.
    assert backend.ended == 1
    assert result.end_state == {
        "session_id": context.session_id,
        "already_ended": False,
    }
    assert transport.closed == 1
    assert stt.closed == 1 and tts.closed == 1 and backend.closed == 1


async def test_one_llm_stream_per_turn() -> None:
    script = _script() + _script()
    llm = FakeLLM([ANSWER, "Then pick one figure."])
    stt = FakeSTT(["First turn.", "Second turn."])
    pipeline = _pipeline(script=script, llm=llm, stt=stt)

    result = await pipeline.run()

    assert len(result.turns) == 2
    assert len(llm.calls) == 2, "exactly one paid stream per turn"
    assert [turn.turn_index for turn in result.turns] == [0, 1]
    assert [turn.transcript for turn in result.turns] == ["First turn.", "Second turn."]
    assert "First turn." in [message.content for message in llm.calls[1]]


async def test_silence_never_calls_the_paid_llm() -> None:
    llm = FakeLLM([ANSWER])
    backend = FakeBackend(make_context())
    pipeline = _pipeline(
        script=frames("q", count=60), llm=llm, backend=backend
    )

    result = await pipeline.run()

    assert result.turns == ()
    assert llm.calls == []
    assert backend.turns == []
    assert backend.usage == []
    assert backend.ended == 1


# --------------------------------------------------------------------------- #
# Hesitation pauses at pipeline level
# --------------------------------------------------------------------------- #
async def test_a_hesitation_pause_keeps_the_same_turn_open() -> None:
    """1.5 s of hesitation, then the learner resumes: still one turn, one STT stream."""
    script = (
        frames("s", count=30)  # 600 ms of speech
        + frames("q", count=75)  # 1500 ms of hesitation (below the hard endpoint)
        + frames("s", count=15)  # 300 ms more speech, same turn
        + frames("q", count=150)  # 3000 ms: the hard endpoint closes it
    )
    stt = FakeSTT(["I was going to say something and then"])
    llm = FakeLLM([ANSWER])
    reference = FakeDetector(0.2)  # a semantic detector that is not convinced
    pipeline = _pipeline(script=script, stt=stt, llm=llm, detector=reference)

    result = await pipeline.run()

    assert len(result.turns) == 1, "the pause must not have created a second turn"
    assert stt.starts == 1, "the STT stream stays open across the hesitation"
    assert stt.finalized == 1
    assert stt.pushed_ms == pytest.approx(900.0), "only speech is billed"
    assert result.turns[0].end_reason == "hard_endpoint"
    assert result.turns[0].spans.eot == pytest.approx(3000.0)
    assert len(llm.calls) == 1
    assert reference.calls > 0, "the semantic detector was consulted"


# --------------------------------------------------------------------------- #
# Barge-in
# --------------------------------------------------------------------------- #
async def test_barge_in_drops_the_answer_and_starts_a_new_turn() -> None:
    script = (
        frames("s", count=20)
        + frames("q", count=6)  # turn 1 ends here (min silence 100 ms)
        + frames("s", count=12)  # the learner talks over the tutor
        + frames("q", count=12)  # turn 2 ends
    )
    # 10 ms per frame paces the microphone, so the learner's second burst really
    # arrives while the tutor is speaking (otherwise the pump would queue the whole
    # script before the first answer started).
    transport = BlockingTransport(script, frame_delay_s=0.01)
    output_tts = FakeTTS(chunk_chars=1)
    stt = FakeSTT(["First question.", "Wait, let me rephrase."])
    llm = FakeLLM([ANSWER, "Go ahead."])
    pipeline = _pipeline(
        script=[],
        transport=transport,
        tts=output_tts,
        stt=stt,
        llm=llm,
        settings=make_settings(tts_buffer_chunks=4),
    )

    task = asyncio.create_task(pipeline.run())
    await asyncio.wait_for(transport.first_write.wait(), timeout=3)
    await wait_until(lambda: transport.clears >= 1, timeout_s=3)
    transport.write_release.set()
    result = await asyncio.wait_for(task, timeout=5)

    assert result.turns[0].barge_in is True
    assert result.barge_ins == 1
    assert transport.clears >= 1, "the room buffer was flushed"
    assert len(result.turns) >= 1
    assert result.closed is True
    assert len(llm.calls) == len(result.turns)


# --------------------------------------------------------------------------- #
# Failures never leave the session open
# --------------------------------------------------------------------------- #
async def test_a_recorded_turn_failure_keeps_the_conversation_alive() -> None:
    context = make_context()
    backend = FakeBackend(context, fail_turns=True)
    pipeline = _pipeline(script=_script(), backend=backend, context=context)

    result = await pipeline.run()

    assert len(result.turns) == 1
    assert result.turns[0].recorded is False
    assert backend.usage == []
    assert backend.ended == 1, "the session is still closed"


async def test_a_changed_prefix_aborts_the_turn_but_ends_the_session() -> None:
    tampered = make_context(prefix_sha256="0" * 64)
    backend = FakeBackend(tampered)
    pipeline = _pipeline(script=_script(), backend=backend, context=tampered)

    with pytest.raises(ContextIntegrityError, match="static prefix changed"):
        await pipeline.run()

    assert backend.ended == 1
    assert backend.closed == 1


async def test_a_dead_microphone_still_ends_the_session() -> None:
    class DyingTransport(FakeTransport):
        async def frames(self) -> AsyncIterator[AudioFrame]:
            yield frames("s", count=2)[0]
            raise RuntimeError("socket closed")

    transport = DyingTransport()
    backend = FakeBackend(make_context())
    pipeline = _pipeline(script=[], transport=transport, backend=backend)

    result = await pipeline.run()

    assert result.closed is True
    assert backend.ended == 1
    assert transport.closed == 1


async def test_max_turns_stops_the_session() -> None:
    script = _script() + _script()
    backend = FakeBackend(make_context())
    pipeline = _pipeline(
        script=script,
        backend=backend,
        llm=FakeLLM([ANSWER, "Second."]),
        stt=FakeSTT(["one", "two"]),
        settings=make_settings(max_turns=1),
    )

    result = await pipeline.run()

    assert len(result.turns) == 1
    assert backend.ended == 1


async def test_close_is_idempotent() -> None:
    backend = FakeBackend(make_context())
    pipeline = _pipeline(script=[], backend=backend)

    first = await pipeline.close()
    second = await pipeline.close()

    assert first == second
    assert backend.ended == 1, "session.ended must not be emitted twice from here"
    assert backend.closed == 1


# --------------------------------------------------------------------------- #
# Telemetry shape
# --------------------------------------------------------------------------- #
async def test_spans_and_usage_are_shaped_for_the_backend() -> None:
    context = make_context()
    backend = FakeBackend(context)
    pipeline = _pipeline(script=_script(), backend=backend, context=context)

    result = await pipeline.run()

    usage = backend.usage[0]
    assert set(usage["spans"]) <= {"stt", "eot", "llm_ttft", "tts_ttfb", "network"}
    assert usage["turn_index"] == 0
    assert usage["session_id"] == context.session_id
    audio = next(r for r in usage["records"] if r["unit"] == "audio_seconds")
    chars = next(r for r in usage["records"] if r["unit"] == "characters")
    assert audio["provider"] == "deepgram"
    assert audio["profile"] == "stt_stream"
    assert audio["qty"] > 0
    assert chars["provider"] == "cartesia"
    assert chars["profile"] == "tts_reference"
    assert chars["qty"] == len(ANSWER)
    assert "cost_usd" not in audio, "the worker never sends prices (providers.yaml owns them)"
    assert result.turns[0].spans.as_wire() == {
        key: value for key, value in usage["spans"].items()
    }

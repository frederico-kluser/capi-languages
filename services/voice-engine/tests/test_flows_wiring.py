"""The 4/3/2 protocol driven by the Mode A pipeline (ROADMAP T5.3, seam §3.4).

This is the integration the previous slice left open: ``FourThreeTwoSession`` was
ready and tested, but nothing in the worker started it, ticked it or closed its
rounds.  The suite here drives the real :class:`ModeACascadePipeline` with the
fakes of T3.3 (VAD, STT, TTS, LLM, transport, backend) plus a fake clock, and
asserts:

* the round lifecycle is *begin → tick → round end* in that order, one fork cut
  per delivery, three deliveries, then the self-assessment phase;
* silence never closes a delivery — even past the hard endpoint — while a round
  is open, and the same script does close a turn without the protocol;
* ``build_pipeline`` wires the protocol only for a ``four_three_two`` context,
  from the real objects of the worker (fork, backend, speech output, room data
  channel, LLM, clock), and a session without a topic plan degrades to the
  standard tutor instead of failing the room.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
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
    frames,
    make_context,
    make_settings,
)
from voice_engine import app as worker
from voice_engine.flows.four_three_two import (
    KIND,
    FlowSettings,
    FourThreeTwoFlow,
    Phase,
    ProtocolData,
    RoundSpec,
)
from voice_engine.flows.runtime import (
    FourThreeTwoSession,
    ProtocolPlan,
    RoundTurnPolicy,
)
from voice_engine.flows.verbatim import BackendRoundVerbatim
from voice_engine.pipelines.mode_a_cascade import ModeACascadePipeline
from voice_engine.turn import TurnPolicy

ANGLES = ("scope", "risk", "recommendation")
CHUNKS = ("what we're optimising for", "the trade-off is", "my recommendation is")
PLAN = ProtocolPlan(topic="quarterly planning", angles=ANGLES, chunks=CHUNKS)


class StepClock:
    """Monotonic clock advanced by one ``step`` per *read* of the pipeline.

    The pipeline reads the clock once per processed frame (the protocol tick), so
    time is a deterministic function of the frames the loop consumed — not of the
    speed of the microphone task.  That is what makes the round boundaries exact.
    """

    def __init__(self, step: float = 1.0) -> None:
        self.step = float(step)
        self.now = 0.0

    def __call__(self) -> float:
        current = self.now
        self.now += self.step
        return current


class FakeFork:
    """The slice of the T4.2 fork the protocol uses (one cut per delivery)."""

    def __init__(self) -> None:
        self.cuts: list[int] = []
        self.drained = 0

    def cut(self, *, turn_index: int) -> None:
        self.cuts.append(turn_index)

    async def drain(self) -> None:
        self.drained += 1


class FakeTutor:
    def __init__(self) -> None:
        self.says: list[tuple[str, str]] = []

    async def say(self, text: str, *, kind: str = "") -> None:
        self.says.append((text, kind))


class FakeCues:
    """The room data channel (``Transport.publish_data``)."""

    def __init__(self) -> None:
        self.messages: list[tuple[str, Mapping[str, Any]]] = []

    async def publish_data(self, topic: str, payload: Mapping[str, Any]) -> None:
        self.messages.append((topic, payload))


def _short_flow(clock: StepClock) -> FourThreeTwoFlow:
    """The canonical protocol with 4/3/2 *seconds* instead of minutes (fast suite)."""
    data = ProtocolData(
        modes={
            "full": (
                RoundSpec(round=1, seconds=4.0),
                RoundSpec(round=2, seconds=3.0),
                RoundSpec(round=3, seconds=2.0),
            ),
            "short": (
                RoundSpec(round=1, seconds=3.0),
                RoundSpec(round=2, seconds=2.0),
                RoundSpec(round=3, seconds=1.0),
            ),
        }
    )
    return FourThreeTwoFlow(
        protocol=data,
        settings=FlowSettings(signal_seconds=(2.0,)),
        clock=clock,
    )


def _protocol(
    clock: StepClock,
    *,
    verbatim: Mapping[int, Mapping[str, Any]] | None = None,
) -> tuple[FourThreeTwoSession, FakeBackend, FakeFork, FakeTutor, FakeCues]:
    context = make_context(kind=KIND)
    backend = FakeBackend(context, verbatim=verbatim)
    fork = FakeFork()
    tutor = FakeTutor()
    cues = FakeCues()
    session = FourThreeTwoSession(
        context=context,
        backend=backend,
        fork=fork,
        verbatim=BackendRoundVerbatim(client=backend),
        tutor=tutor,
        cues=cues,
        settings=make_settings(),
        flow=_short_flow(clock),
        clock=clock,
    )
    session.plan(topic=PLAN.topic, angles=PLAN.angles, chunks=PLAN.chunks)
    return session, backend, fork, tutor, cues


def _pipeline(
    session: FourThreeTwoSession,
    backend: FakeBackend,
    clock: StepClock,
    transport: FakeTransport,
    *,
    llm: FakeLLM | None = None,
    stt: FakeSTT | None = None,
    detector: FakeDetector | None = None,
) -> ModeACascadePipeline:
    return ModeACascadePipeline(
        transport=transport,
        vad=FakeVAD(),
        stt=stt or FakeSTT(["I was thinking about the scope."]),
        tts=FakeTTS(),
        llm=llm or FakeLLM(["Let's look at the numbers."]),
        context=session.context,
        settings=make_settings(),
        backend=backend,
        detector=detector if detector is not None else FakeDetector(0.9),
        protocol=session,
        clock=clock,
    )


def _tags(cues: FakeCues) -> list[str]:
    """The ordered event stream of the room data channel (``event``/``cue``)."""
    tags: list[str] = []
    for _, payload in cues.messages:
        event = str(payload.get("event", ""))
        tags.append(f"cue:{payload.get('cue')}" if event == "cue" else event)
    return tags


# --------------------------------------------------------------------------- #
# Begin → tick → round end, one delivery at a time
# --------------------------------------------------------------------------- #
def test_the_pipeline_begins_ticks_and_closes_the_three_rounds_in_order() -> None:
    clock = StepClock(step=1.0)
    session, backend, fork, tutor, cues = _protocol(
        clock,
        verbatim={
            0: {
                "verbatim_pending": False,
                "transcript_verbatim": "um the scope is too big for this sprint",
                "duration_ms": 4_000,
                "words": [
                    {"text": "um", "start": 100.0, "end": 300.0},
                    {"text": "the", "start": 350.0, "end": 450.0},
                    {"text": "scope", "start": 500.0, "end": 900.0},
                ],
            }
        },
    )
    # Twelve frames, one second apart: the 4/3/2-second rounds close exactly.
    transport = FakeTransport(frames("q", count=12))
    pipeline = _pipeline(session, backend, clock, transport)

    asyncio.run(pipeline.run())

    flow = session.flow
    assert flow.phase is Phase.SELF_ASSESSMENT, "round 3 closes into the rubric"
    assert [row.round for row in flow.rounds] == [1, 2, 3]
    assert fork.cuts == [0, 1, 2], "one recorded turn per delivery"
    assert pipeline.turns == (), "a delivery is not a tutor turn"
    assert backend.turns == [], "no dialogue turn was recorded during the protocol"

    tags = _tags(cues)
    assert tags[0] == "cue:round_start", "the protocol begins before the first frame"
    assert tags.index("cue:round_start") < tags.index("cue:time_signal")
    assert tags.index("cue:time_signal") < tags.index("cue:round_over")
    assert tags.index("cue:round_over") < tags.index("round")
    assert tags.count("cue:round_start") == 3
    assert tags.count("cue:round_over") == 3
    assert tags.count("round") == 3
    assert tags.count("cue:time_signal") == 3, "one signal per round (2 s left)"

    # The evidence of round 1 comes back from the backend through the protocol.
    first = flow.rounds[0]
    assert first.turn_index == 0
    assert first.metrics.words == 3
    assert first.metrics.wpm == pytest.approx(45.0), "3 words in the 4-second round"
    round_payload = next(
        payload for _, payload in cues.messages if payload.get("event") == "round"
    )
    assert round_payload["verbatim_pending"] is False

    # Every tutor line inside a delivery is a time signal (the silence rule).
    inside = [kind for _, kind in tutor.says if kind in {"time_signal", "round_over"}]
    assert inside == ["time_signal", "round_over"] * 3
    assert [kind for _, kind in tutor.says].count("round_start") == 3
    assert backend.ended == 1, "closing the room ends the session exactly once"


def test_the_round_timer_and_not_silence_closes_the_delivery() -> None:
    """The turn policy of the protocol keeps a delivery open past the hard endpoint."""
    clock = StepClock(step=0.01)
    session, backend, fork, _, _ = _protocol(clock)
    # 10 speech frames open the STT turn; 200 silence frames are 4 s of silence,
    # above the 3 s hard endpoint, while the clock only advances 2.1 s (< 4 s).
    script = frames("s", count=10) + frames("q", count=200)
    transport = FakeTransport(script)
    llm = FakeLLM(["This answer must never be spoken during a delivery."])
    pipeline = _pipeline(session, backend, clock, transport, llm=llm)

    result = asyncio.run(pipeline.run())

    assert session.flow.speaking is True, "the round is still open"
    assert fork.cuts == [], "only the protocol's round timer can cut a delivery"
    assert pipeline.turns == ()
    assert result.turns == ()
    assert llm.calls == [], "silence never triggers an LLM answer mid-delivery"
    assert backend.turns == []
    assert isinstance(pipeline.policy, RoundTurnPolicy)


def test_without_the_protocol_the_same_silence_ends_the_turn() -> None:
    """Control: the fixture really does cross the end-of-turn threshold."""
    clock = StepClock(step=0.01)
    context = make_context()
    backend = FakeBackend(context)
    script = frames("s", count=10) + frames("q", count=200)
    transport = FakeTransport(script)
    pipeline = ModeACascadePipeline(
        transport=transport,
        vad=FakeVAD(),
        stt=FakeSTT(["I was thinking about the scope."]),
        tts=FakeTTS(),
        llm=FakeLLM(["Sure."]),
        context=context,
        settings=make_settings(),
        backend=backend,
        detector=FakeDetector(0.99),
        clock=clock,
    )

    result = asyncio.run(pipeline.run())

    assert len(result.turns) == 1, "the standard T3.3 policy closes the turn on silence"
    assert result.turns[0].end_reason == "semantic"
    assert pipeline.protocol is None
    assert isinstance(pipeline.policy, TurnPolicy)


# --------------------------------------------------------------------------- #
# build_pipeline: the protocol is wired only for kind four_three_two
# --------------------------------------------------------------------------- #
def _build(
    context: Any,
    backend: FakeBackend,
    clock: StepClock,
    *,
    transport: FakeTransport | None = None,
    **overrides: Any,
):
    return worker.build_pipeline(
        context=context,
        transport=transport if transport is not None else FakeTransport(),
        settings=make_settings(),
        backend=backend,
        vad=FakeVAD(),
        stt=FakeSTT(["I was thinking about the scope."]),
        tts=FakeTTS(),
        llm=FakeLLM(["Let's look at the numbers."]),
        detector=FakeDetector(0.9),
        clock=clock,
        **overrides,
    )


def test_build_pipeline_wires_the_protocol_only_for_a_four_three_two_context() -> None:
    clock = StepClock(step=1.0)
    conversation = make_context()
    conversation_pipeline = _build(conversation, FakeBackend(conversation), clock)
    assert isinstance(conversation_pipeline, ModeACascadePipeline)
    assert conversation_pipeline.protocol is None

    protocol_context = make_context(kind=KIND)
    protocol_pipeline = _build(
        protocol_context, FakeBackend(protocol_context), clock, protocol_plan=PLAN
    )
    assert isinstance(protocol_pipeline, ModeACascadePipeline)
    session = protocol_pipeline.protocol
    assert isinstance(session, FourThreeTwoSession)
    assert session.context.kind == KIND
    assert session.flow.phase is Phase.CHUNKS, "the topic plan was applied"
    assert isinstance(protocol_pipeline.policy, RoundTurnPolicy)
    # Real objects, not stubs: the protocol and the pipeline share the same fork.
    assert protocol_pipeline.fork is not None
    assert protocol_pipeline.fork.session_id == protocol_context.session_id
    assert session.fork is protocol_pipeline.fork


def test_a_four_three_two_room_starts_the_protocol_from_build_pipeline() -> None:
    clock = StepClock(step=1.0)
    context = make_context(kind=KIND)
    backend = FakeBackend(context)
    transport = FakeTransport()
    pipeline = _build(context, backend, clock, transport=transport, protocol_plan=PLAN)

    asyncio.run(pipeline.run())

    session = pipeline.protocol
    assert isinstance(session, FourThreeTwoSession)
    assert session.flow.phase is Phase.SPEAKING, "round 1 was started by the pipeline"
    messages = [payload for topic, payload in transport.data if topic == "ep.432"]
    assert messages and messages[0]["event"] == "cue"
    assert messages[0]["cue"] == "round_start"
    assert transport.written, "the round-start line is spoken through the pipeline TTS"
    assert backend.ended == 1


def test_a_four_three_two_without_a_plan_degrades_to_the_standard_tutor() -> None:
    """The plan transport is a deployment item: the room must not crash meanwhile."""
    clock = StepClock(step=0.01)
    context = make_context(kind=KIND)
    backend = FakeBackend(context)
    session = FourThreeTwoSession(
        context=context,
        backend=backend,
        settings=make_settings(),
        clock=clock,
    )
    transport = FakeTransport(frames("s", count=10) + frames("q", count=10))
    pipeline = _pipeline(
        session,
        backend,
        clock,
        transport,
        stt=FakeSTT(["hello there"]),
        llm=FakeLLM(["Sure."]),
        detector=FakeDetector(0.99),
    )

    result = asyncio.run(pipeline.run())

    assert session.flow.phase is Phase.TOPIC, "the protocol never started"
    assert len(result.turns) == 1, "the standard tutor answered instead"
    assert result.turns[0].transcript == "hello there"
    assert backend.ended == 1

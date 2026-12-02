"""The runtime that joins the 4/3/2 to fork, tutor, room and backend (T5.3).

The whole protocol is driven offline: a fake clock moves the rounds, the fake fork
records one cut per delivery, the fake tutor records every word (so the silence
rule is asserted, not assumed) and the fake backend records the end of the session
(the call that publishes ``session.ended`` with ``kind = four_three_two``).
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import pytest

from tests.fakes import FakeBackend, make_context, make_settings
from voice_engine.flows.corrections import Correction
from voice_engine.flows.fluency_metrics import TimedWord
from voice_engine.flows.four_three_two import (
    KIND,
    SELF_ASSESSMENT_CRITERIA,
    FlowError,
    Phase,
)
from voice_engine.flows.runtime import (
    FourThreeTwoSession,
    RoundTranscript,
    RoundTurnPolicy,
)

ANGLES = ("scope", "risk", "recommendation")
CHUNKS = ("what we're optimising for", "the trade-off is", "my recommendation is")
SPOKEN = "um I was thinking the scope is maybe too big for this sprint"


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@dataclass
class FakeFork:
    cuts: list[int]
    drained: int = 0

    def __init__(self) -> None:
        self.cuts = []
        self.drained = 0

    def cut(self, *, turn_index: int) -> None:
        self.cuts.append(turn_index)

    async def drain(self) -> None:
        self.drained += 1


class FakeTutor:
    def __init__(self, *, fail: bool = False) -> None:
        self.says: list[tuple[str, str]] = []
        self.fail = fail

    async def say(self, text: str, *, kind: str = "") -> None:
        if self.fail:
            raise RuntimeError("TTS down")
        self.says.append((text, kind))


class FakeCues:
    def __init__(self) -> None:
        self.messages: list[tuple[str, Mapping[str, Any]]] = []

    async def publish_data(self, topic: str, payload: Mapping[str, Any]) -> None:
        self.messages.append((topic, payload))


class FakeVerbatim:
    def __init__(self, transcripts: Mapping[int, RoundTranscript] | None = None) -> None:
        self._transcripts = dict(transcripts or {})
        self.calls: list[int] = []

    async def fetch(self, *, turn_index: int, session_id: str) -> RoundTranscript | None:
        self.calls.append(turn_index)
        return self._transcripts.get(turn_index)


class FakeCorrections:
    def __init__(self, corrections: tuple[Correction, ...] = (), *, fail: bool = False) -> None:
        self._corrections = corrections
        self.fail = fail
        self.calls: list[str] = []

    async def pick(self, *, verbatim: str, session_id: str) -> tuple[Correction, ...]:
        self.calls.append(verbatim)
        if self.fail:
            raise RuntimeError("llm_router down")
        return self._corrections


def _words(count: int, *, step_ms: float = 400.0) -> tuple[TimedWord, ...]:
    return tuple(
        TimedWord(f"w{index}", index * step_ms, index * step_ms + 300.0) for index in range(count)
    )


def _transcripts() -> dict[int, RoundTranscript]:
    return {
        0: RoundTranscript(words=_words(40), text=SPOKEN),
        1: RoundTranscript(words=_words(60), text="round two about risk"),
        2: RoundTranscript(words=_words(80), text="round three"),
    }


def _session(
    *,
    kind: str = KIND,
    engine: str = "cascade",
    verbatim: FakeVerbatim | None = None,
    corrections: FakeCorrections | None = None,
    fail_end: bool = False,
    fail_tutor: bool = False,
) -> tuple[FourThreeTwoSession, FakeBackend, FakeFork, FakeTutor, FakeCues]:
    context = make_context(kind=kind, engine=engine)
    backend = FakeBackend(context, fail_end=fail_end)
    fork = FakeFork()
    tutor = FakeTutor(fail=fail_tutor)
    cues = FakeCues()
    session = FourThreeTwoSession(
        context=context,
        backend=backend,
        fork=fork,
        verbatim=verbatim if verbatim is not None else FakeVerbatim(_transcripts()),
        tutor=tutor,
        cues=cues,
        corrections=corrections,
        settings=make_settings(),
        clock=FakeClock(),
    )
    session.plan(topic="quarterly planning", angles=ANGLES, chunks=CHUNKS)
    return session, backend, fork, tutor, cues


def _events(cues: FakeCues) -> list[str]:
    return [str(payload.get("event")) for _, payload in cues.messages]


def test_the_runtime_refuses_a_session_that_is_not_the_protocol() -> None:
    context = make_context(kind="conversation")
    with pytest.raises(FlowError, match="kind"):
        FourThreeTwoSession(
            context=context,
            backend=FakeBackend(context),
            settings=make_settings(),
        )


def test_the_full_protocol_runs_offline_with_synthetic_audio() -> None:
    corrections = FakeCorrections(
        (
            Correction("I was thinking the scope", "Which tense follows 'was'?"),
            Correction("maybe too big", "What is the comparative of 'big'?"),
        )
    )
    session, backend, fork, tutor, cues = _session(corrections=corrections)

    asyncio.run(session.begin(now=0.0))
    assert session.flow.phase is Phase.SPEAKING
    assert fork.cuts == [] and backend.ended == 0

    # Round 1: only the time signals are spoken.
    for now in (180.0, 210.0, 230.0):
        cues_before = len(cues.messages)
        payloads = asyncio.run(session.on_tick(now=now))
        assert len(payloads) == 1
        assert cues.messages[cues_before][1]["cue"] == "time_signal"

    asyncio.run(session.end_round(now=240.0))
    assert fork.cuts == [0], "one recorded turn per delivery"
    assert session.flow.phase is Phase.SPEAKING and session.flow.round_index == 2
    assert len(session.flow.corrections) == 2
    assert corrections.calls == [SPOKEN], "the corrections come from the round-1 verbatim"

    # Round 2 closes and round 3 starts in the same step (no feedback there).
    for now in (360.0, 390.0, 410.0):
        asyncio.run(session.on_tick(now=now))
    asyncio.run(session.end_round(now=420.0))
    assert fork.cuts == [0, 1] and session.flow.round_index == 3

    for now in (480.0, 510.0, 530.0):
        asyncio.run(session.on_tick(now=now))
    asyncio.run(session.end_round(now=540.0))
    assert fork.cuts == [0, 1, 2]
    assert session.flow.phase is Phase.SELF_ASSESSMENT

    scores = {criterion: 3 for criterion in SELF_ASSESSMENT_CRITERIA}
    asyncio.run(session.submit_self_assessment(scores))
    summary = asyncio.run(session.finish())

    assert backend.ended == 1, "session.ended is published exactly once"
    assert fork.drained == 1
    assert summary["kind"] == KIND
    assert [row["round"] for row in summary["rounds"]] == [1, 2, 3]
    assert summary["self_assessment"]["mean"] == pytest.approx(3.0)
    assert "ended" in _events(cues)
    assert summary["engine"] == "cascade"
    ended = next(payload for _, payload in cues.messages if payload.get("event") == "ended")
    assert ended["kind"] == KIND
    assert ended["session_id"] == session.context.session_id
    assert ended["turns"] == 3, "one recorded delivery per round"

    # The silence rule: every tutor word inside a delivery was a time signal.
    kinds = [kind for _, kind in tutor.says]
    assert kinds.count("round_start") == 3
    assert kinds.count("corrections") == 1
    assert kinds.count("time_signal") == 9
    corrections_says = [text for text, kind in tutor.says if kind == "corrections"]
    assert len(corrections_says) == 1
    assert "Which tense follows" in corrections_says[0]
    assert corrections_says[0].count("?") == 2, "2 self-repair prompts, no recast"


def test_round_metrics_come_from_the_verbatim_of_each_cut() -> None:
    session, _, _, _, _ = _session()
    asyncio.run(session.begin(now=0.0))
    asyncio.run(session.end_round(now=240.0))

    first = session.flow.rounds[0]
    assert first.turn_index == 0
    assert first.metrics.words == 40
    assert first.metrics.wpm == pytest.approx(10.0), "40 words in the 4-minute round"
    assert first.metrics.fillers == 0


def test_a_missing_verbatim_moves_on_without_inventing_numbers() -> None:
    corrections = FakeCorrections((Correction("x", "Which article?"),))
    session, _, fork, tutor, cues = _session(
        verbatim=FakeVerbatim({}), corrections=corrections
    )

    asyncio.run(session.begin(now=0.0))
    asyncio.run(session.end_round(now=240.0))

    assert fork.cuts == [0]
    assert session.flow.round_index == 2
    assert session.flow.corrections == (), "without evidence there is no correction"
    assert corrections.calls == [], "the provider is not even asked without a verbatim"
    round_payload = next(
        payload for _, payload in cues.messages if payload.get("event") == "round"
    )
    assert round_payload["verbatim_pending"] is True
    assert round_payload["metrics"]["words"] == 0
    assert any("No self-repair prompts" in text for text, _ in tutor.says)


def test_a_failing_correction_provider_does_not_stop_the_protocol() -> None:
    session, _, _, _, _ = _session(
        corrections=FakeCorrections(fail=True),
        verbatim=FakeVerbatim({0: RoundTranscript(words=_words(10), text=SPOKEN)}),
    )
    asyncio.run(session.begin(now=0.0))
    asyncio.run(session.end_round(now=240.0))

    assert session.flow.phase is Phase.SPEAKING
    assert session.flow.round_index == 2
    assert session.flow.corrections == ()


def test_a_dead_tts_never_stops_the_protocol() -> None:
    session, _, _, _, _ = _session(fail_tutor=True)
    asyncio.run(session.begin(now=0.0))
    asyncio.run(session.on_tick(now=180.0))
    asyncio.run(session.end_round(now=240.0))
    assert session.flow.round_index == 2


def test_the_rubric_cannot_be_submitted_out_of_phase_and_finish_needs_it() -> None:
    session, _, _, _, _ = _session()
    asyncio.run(session.begin(now=0.0))
    with pytest.raises(FlowError, match="rubric"):
        asyncio.run(session.submit_self_assessment({}))
    with pytest.raises(FlowError, match="not finished"):
        asyncio.run(session.finish())


def test_a_backend_failure_at_the_end_is_recorded_not_raised() -> None:
    session, backend, _, _, _ = _session(fail_end=True)
    asyncio.run(session.begin(now=0.0))
    asyncio.run(session.end_round(now=240.0))
    asyncio.run(session.end_round(now=420.0))
    asyncio.run(session.end_round(now=540.0))
    asyncio.run(
        session.submit_self_assessment(
            {criterion: 2 for criterion in SELF_ASSESSMENT_CRITERIA}
        )
    )
    summary = asyncio.run(session.finish())

    assert backend.ended == 0
    assert "error" in session.end_state
    assert summary["kind"] == KIND


def test_the_round_turn_policy_keeps_the_delivery_open_past_the_hard_endpoint() -> None:
    session, _, _, _, _ = _session()
    policy = session.turn_policy
    assert isinstance(policy, RoundTurnPolicy)

    asyncio.run(session.begin(now=0.0))
    decision = policy.decide(
        silence_ms=10_000.0,
        semantic_score=0.99,
        turn_ms=30_000.0,
        heard_speech=True,
    )
    assert decision.ended is False

    asyncio.run(session.end_round(now=240.0))
    assert session.flow.round_index == 2
    decision = policy.decide(
        silence_ms=10_000.0,
        semantic_score=0.99,
        turn_ms=30_000.0,
        heard_speech=True,
    )
    assert decision.ended is False, "round 2 is already open when the feedback ends"

    asyncio.run(session.end_round(now=420.0))
    asyncio.run(session.end_round(now=540.0))
    asyncio.run(
        session.submit_self_assessment(
            {criterion: 3 for criterion in SELF_ASSESSMENT_CRITERIA}
        )
    )
    decision = policy.decide(
        silence_ms=10_000.0,
        semantic_score=0.99,
        turn_ms=30_000.0,
        heard_speech=True,
    )
    assert decision.ended is True, "outside the protocol rounds the T3.3 policy applies again"

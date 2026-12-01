"""The modified 4/3/2 state machine (ROADMAP T5.3, §7 acceptance criteria).

Everything here is deterministic: a fake clock moves only when the test says so,
the timed words are synthetic and the canonical YAML of ``content/protocols`` is
read (never edited) to prove the code and the pedagogy data agree.
"""

from __future__ import annotations

import pytest

from voice_engine.flows.corrections import Correction
from voice_engine.flows.fluency_metrics import TimedWord
from voice_engine.flows.four_three_two import (
    ROUND_SECONDS,
    SELF_ASSESSMENT_CRITERIA,
    FlowCue,
    FlowError,
    FlowSettings,
    FourThreeTwoFlow,
    Phase,
    ProtocolMode,
    load_protocol,
)

ANGLES = ("scope", "risk", "recommendation")
CHUNKS = ("what we're optimising for", "the trade-off is", "my recommendation is")


class FakeClock:
    """A monotonic clock that only moves when the test says so."""

    def __init__(self, start: float = 0.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += seconds
        return self.now


def _flow(mode: ProtocolMode = ProtocolMode.FULL, clock: FakeClock | None = None) -> FourThreeTwoFlow:
    return FourThreeTwoFlow(
        mode=mode,
        clock=clock or FakeClock(),
        protocol=load_protocol(),
        settings=FlowSettings(),
    )


def _planned_flow(
    mode: ProtocolMode = ProtocolMode.FULL, clock: FakeClock | None = None
) -> FourThreeTwoFlow:
    flow = _flow(mode, clock)
    flow.choose_topic("quarterly planning", angles=ANGLES)
    flow.plan_chunks(CHUNKS)
    return flow


def _round_words(count: int, *, start_ms: float = 0.0) -> list[TimedWord]:
    return [
        TimedWord(f"word{index}", start_ms + index * 400.0, start_ms + index * 400.0 + 300.0)
        for index in range(count)
    ]


# --------------------------------------------------------------------------- #
# Canonical data and setup
# --------------------------------------------------------------------------- #
def test_the_protocol_yaml_and_the_code_agree() -> None:
    protocol = load_protocol()

    assert tuple(spec.seconds for spec in protocol.rounds(ProtocolMode.FULL)) == (240.0, 180.0, 120.0)
    assert tuple(spec.seconds for spec in protocol.rounds(ProtocolMode.SHORT)) == (180.0, 120.0, 60.0)
    assert ROUND_SECONDS["full"] == (240.0, 180.0, 120.0)
    assert protocol.chunks_min == 3 and protocol.chunks_max == 5
    assert (protocol.corrections_min, protocol.corrections_max) == (2, 3)
    assert protocol.criteria == SELF_ASSESSMENT_CRITERIA
    assert (protocol.scale_min, protocol.scale_max) == (1, 4)


def test_the_topic_takes_exactly_three_different_angles_and_is_interleaved() -> None:
    flow = _flow()
    with pytest.raises(FlowError, match="three angles"):
        flow.choose_topic("quarterly planning", angles=("scope", "risk"))
    with pytest.raises(FlowError, match="different"):
        flow.choose_topic("quarterly planning", angles=("scope", "scope", "risk"))

    flow.choose_topic("quarterly planning", angles=ANGLES)
    assert flow.phase is Phase.CHUNKS
    assert flow.topic is not None and flow.topic.angle(2) == "risk"

    repeated = FourThreeTwoFlow(
        clock=FakeClock(), protocol=load_protocol(), recent_topics=("quarterly planning",)
    )
    with pytest.raises(FlowError, match="interleaves"):
        repeated.choose_topic("Quarterly Planning", angles=ANGLES)


def test_the_chunks_are_three_to_five_and_unique() -> None:
    flow = _flow()
    flow.choose_topic("quarterly planning", angles=ANGLES)
    with pytest.raises(FlowError, match="3 to 5 chunks"):
        flow.plan_chunks(("only one", "and two"))
    with pytest.raises(FlowError, match="3 to 5 chunks"):
        flow.plan_chunks(("a", "b", "c", "d", "e", "f"))
    with pytest.raises(FlowError, match="different"):
        flow.plan_chunks(("a", "a", "b"))
    assert flow.plan_chunks(CHUNKS) == CHUNKS


# --------------------------------------------------------------------------- #
# The full variant: 4 -> corrections -> 3 -> 2 -> rubric
# --------------------------------------------------------------------------- #
def test_the_full_protocol_runs_four_three_two_with_feedback_between_rounds() -> None:
    clock = FakeClock()
    flow = _planned_flow(clock=clock)

    start = flow.start()
    assert start.kind.value == "round_start"
    assert flow.phase is Phase.SPEAKING and flow.round_index == 1

    timer = flow.timer(clock.advance(60))
    assert timer is not None
    assert timer.remaining_s == pytest.approx(180.0)

    first = flow.end_round(words=_round_words(40), transcript="um I think the scope is clear")
    assert first.result.round == 1
    assert first.result.metrics.words == 40
    assert flow.phase is Phase.CORRECTIONS
    assert flow.tutor_can_speak is True
    assert flow.timer() is None, "the timer exists only while a delivery is open"

    corrections = (
        Correction("I think the scope is clear", "Which subject does 'I think' need?", "pro_drop"),
        Correction("um I think", "What do you do with the hesitation before the clause?", "filler"),
    )
    assert flow.set_corrections(corrections) == corrections
    cue = flow.resume(clock.advance(2 * 60))
    assert cue.kind.value == "round_start" and flow.round_index == 2

    second = flow.end_round(words=_round_words(60))
    assert second.result.round == 2
    assert flow.phase is Phase.SPEAKING and flow.round_index == 3, "round 3 starts directly"

    third = flow.end_round(words=_round_words(80))
    assert third.result.round == 3
    assert flow.phase is Phase.SELF_ASSESSMENT

    scores = {criterion: 3 for criterion in SELF_ASSESSMENT_CRITERIA}
    assessment = flow.submit_self_assessment(scores)
    assert assessment.mean == pytest.approx(3.0)
    assert flow.phase is Phase.DONE

    summary = flow.summary()
    assert [result.round for result in summary.rounds] == [1, 2, 3]
    assert [result.seconds for result in summary.rounds] == [240.0, 180.0, 120.0]
    assert len(summary.corrections) == 2
    assert summary.self_assessment is not None
    # 40 words in 4 min = 10 wpm; 80 words in 2 min = 40 wpm: the last round wins.
    assert summary.comparison[0].metric == "wpm"
    assert summary.comparison[0].first == pytest.approx(10.0)
    assert summary.comparison[0].last == pytest.approx(40.0)
    assert summary.comparison[0].improved is True


def test_the_short_variant_is_the_three_two_one_of_short_days() -> None:
    clock = FakeClock()
    flow = _planned_flow(ProtocolMode.SHORT, clock)
    flow.start()
    for words in (30, 40, 50):
        flow.end_round(words=_round_words(words))
        if flow.phase is Phase.CORRECTIONS:
            flow.set_corrections((Correction("word0", "What comes before the noun?"),))
            flow.resume()
    assert [result.seconds for result in flow.rounds] == [180.0, 120.0, 60.0]
    assert flow.phase is Phase.SELF_ASSESSMENT


def test_the_round_order_cannot_be_skipped() -> None:
    flow = _planned_flow()
    with pytest.raises(FlowError, match="no delivery"):
        flow.end_round()
    flow.start()
    with pytest.raises(FlowError, match="corrections"):
        flow.set_corrections(())
    flow.end_round(words=_round_words(5))
    with pytest.raises(FlowError, match="decide the corrections"):
        flow.resume()
    flow.skip_corrections("the verbatim was not available")
    flow.resume()
    assert flow.round_index == 2


# --------------------------------------------------------------------------- #
# Timing signals and the silence rule
# --------------------------------------------------------------------------- #
def test_the_time_signals_fire_once_each_and_the_tutor_is_silent_otherwise() -> None:
    clock = FakeClock()
    flow = _planned_flow(clock=clock)
    start = flow.start()
    assert start.spoken_by_tutor is True, "the round announcement happens when not speaking"
    assert flow.tutor_can_speak is False

    assert flow.tick(clock.advance(60)) == ()  # 3:00 left of 4:00

    cues = flow.tick(clock.advance(120))  # 1:00 left: the first signal
    assert [cue.kind.value for cue in cues] == ["time_signal"]
    assert cues[0].remaining_s == pytest.approx(60.0)
    assert all(cue.kind.value == "time_signal" for cue in cues)
    assert flow.tick(clock.advance(0)) == (), "the same signal never fires twice"

    cues = flow.tick(clock.advance(30))
    assert [cue.kind.value for cue in cues] == ["time_signal"]
    cues = flow.tick(clock.advance(20))  # 10 s left
    assert [cue.kind.value for cue in cues] == ["time_signal"]
    assert cues[0].remaining_s == pytest.approx(10.0)

    over = flow.tick(clock.advance(10))
    assert [cue.kind.value for cue in over] == ["round_over"]
    assert flow.tick(clock.advance(10)) == ()
    assert all(isinstance(cue, FlowCue) for cue in over)


def test_every_cue_while_speaking_is_a_time_signal() -> None:
    clock = FakeClock()
    flow = _planned_flow(clock=clock)
    flow.start()
    seen: list[str] = []
    for _ in range(240):
        for cue in flow.tick(clock.advance(1.1)):
            seen.append(cue.kind.value)
            assert flow.tutor_can_speak is False
            assert cue.kind.value in {"time_signal", "round_over"}
    assert "time_signal" in seen and seen[-1] == "round_over"


def test_the_timer_is_visible_and_never_negative() -> None:
    clock = FakeClock()
    flow = _planned_flow(clock=clock)
    assert flow.timer() is None
    flow.start()
    timer = flow.timer(clock.advance(300))
    assert timer is not None
    assert timer.progress == pytest.approx(1.0)
    assert timer.overrun_s == pytest.approx(60.0)
    assert timer.angle == "scope"


# --------------------------------------------------------------------------- #
# The correction budget and the verbatim evidence
# --------------------------------------------------------------------------- #
def test_the_corrections_are_capped_at_three_and_quoted_from_the_verbatim() -> None:
    flow = _planned_flow()
    flow.start()
    verbatim = "um I was thinking the scope is maybe too big for this sprint"
    flow.end_round(words=_round_words(10), transcript=verbatim)

    candidates = (
        Correction("I was thinking the scope", "Which tense do you need after 'was'?"),
        Correction("maybe too big", "What is the comparative of 'big'?"),
        Correction("for this sprint", "Which preposition introduces the interval?"),
        Correction("something never said", "This one must be dropped: not verbatim."),
    )
    accepted = flow.set_corrections(candidates, verbatim=verbatim)

    assert len(accepted) == 3, "the fourth candidate is dropped by the evidence or the cap"
    assert all(correction.quote in verbatim for correction in accepted)
    assert flow.corrections == accepted


def test_corrections_after_the_feedback_phase_are_rejected() -> None:
    flow = _planned_flow()
    flow.start()
    flow.end_round(words=_round_words(10), transcript="the scope is clear")
    flow.set_corrections(())
    flow.resume()
    with pytest.raises(FlowError, match="corrections"):
        flow.set_corrections((Correction("the scope", "Which article?"),))


# --------------------------------------------------------------------------- #
# The rubric and the summary payload
# --------------------------------------------------------------------------- #
def test_the_rubric_requires_all_four_criteria_on_the_one_to_four_scale() -> None:
    flow = _planned_flow()
    flow.start()
    flow.end_round(words=_round_words(10))
    flow.set_corrections(())
    flow.resume()
    flow.end_round(words=_round_words(10))
    flow.end_round(words=_round_words(10))

    with pytest.raises(FlowError, match="missing rubric"):
        flow.submit_self_assessment({"speech_rate": 2})
    with pytest.raises(FlowError, match="between 1 and 4"):
        flow.submit_self_assessment({criterion: 5 for criterion in SELF_ASSESSMENT_CRITERIA})
    with pytest.raises(FlowError, match="unknown rubric"):
        flow.submit_self_assessment(
            {**{criterion: 3 for criterion in SELF_ASSESSMENT_CRITERIA}, "extra": 2}
        )
    with pytest.raises(FlowError, match="integer"):
        flow.submit_self_assessment(
            {criterion: 3.0 for criterion in SELF_ASSESSMENT_CRITERIA}  # type: ignore[dict-item]
        )


def test_the_live_payload_carries_kind_timer_rounds_and_silence() -> None:
    clock = FakeClock()
    flow = _planned_flow(clock=clock)
    flow.start()
    payload = flow.as_payload(clock.advance(100))

    assert payload["kind"] == "four_three_two"
    assert payload["phase"] == "speaking"
    assert payload["tutor_silent"] is True
    assert payload["timer"]["round"] == 1
    assert payload["timer"]["remaining_s"] == pytest.approx(140.0)
    assert payload["rounds_total"] == 3
    assert payload["chunks"] == list(CHUNKS)

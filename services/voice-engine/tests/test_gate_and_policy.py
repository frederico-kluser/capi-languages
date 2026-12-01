"""The two acceptance rules of T3.3 that are pure logic.

* the local VAD gate keeps silence away from the paid STT;
* hesitation pauses up to 2 s never end a turn (10/10 scripted pauses).
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from voice_engine.adapters import AudioFrame
from voice_engine.turn import SentenceChunker, TurnPolicy, VADGate

from tests.fakes import FakeVAD, silence_frame, speech_frame


# --------------------------------------------------------------------------- #
# VAD gate: never send silence to the paid STT
# --------------------------------------------------------------------------- #
async def test_pure_silence_is_never_forwarded() -> None:
    gate = VADGate(FakeVAD(), threshold=0.5, preroll_frames=4, min_speech_frames=2)
    forwarded: list[AudioFrame] = []

    for _ in range(50):  # one second of silence
        decision = await gate.process(silence_frame())
        forwarded.extend(decision.frames)

    assert forwarded == []
    assert gate.forwarded_frames == 0
    assert gate.forwarded_ms == 0.0
    assert gate.dropped_ms == pytest.approx(1000.0)
    assert gate.open is False


async def test_a_single_blip_does_not_open_the_gate() -> None:
    gate = VADGate(FakeVAD(), threshold=0.5, preroll_frames=4, min_speech_frames=3)
    blip = await gate.process(speech_frame())
    assert blip.speech is True
    assert blip.forwarding is False
    after = await gate.process(silence_frame())
    assert after.forwarding is False
    assert gate.open is False


async def test_speech_opens_the_gate_with_a_bounded_preroll() -> None:
    gate = VADGate(FakeVAD(), threshold=0.5, preroll_frames=4, min_speech_frames=2)
    for _ in range(3):  # silence before the onset
        await gate.process(silence_frame())

    first = await gate.process(speech_frame())
    assert first.forwarding is False, "one speech frame is not enough to open"

    opened = await gate.process(speech_frame())
    assert opened.forwarding is True
    assert gate.open is True

    silence_ms = sum(f.duration_ms for f in opened.frames if not any(f.data))
    speech_ms = sum(f.duration_ms for f in opened.frames if any(f.data))
    assert speech_ms == pytest.approx(40.0), "both speech frames are forwarded"
    assert silence_ms <= 4 * 20.0, "the pre-roll is bounded by EP_VAD_PREROLL_FRAMES"
    assert gate.forwarded_ms == pytest.approx(80.0)


async def test_trailing_silence_stays_local_while_the_gate_is_open() -> None:
    gate = VADGate(FakeVAD(), threshold=0.5, preroll_frames=2, min_speech_frames=1)
    await gate.process(speech_frame())
    assert gate.open
    before = gate.dropped_ms

    for _ in range(10):
        decision = await gate.process(silence_frame())
        assert decision.forwarding is False

    assert gate.dropped_ms == pytest.approx(before + 200.0)
    assert gate.forwarded_ms == pytest.approx(20.0), "only speech was billed"


async def test_close_turn_resets_the_gate() -> None:
    gate = VADGate(FakeVAD(), threshold=0.5, preroll_frames=2, min_speech_frames=2)
    await gate.process(speech_frame())
    await gate.process(speech_frame())
    assert gate.open

    gate.close_turn()
    assert gate.open is False
    again = await gate.process(speech_frame())
    assert again.forwarding is False, "a new turn needs its own speech confirmation"


async def test_the_gate_calls_the_vad_exactly_once_per_frame() -> None:
    vad = FakeVAD()
    gate = VADGate(vad, threshold=0.5, preroll_frames=2, min_speech_frames=1)
    for _ in range(5):
        await gate.process(speech_frame())
    assert vad.calls == 5


# --------------------------------------------------------------------------- #
# Turn policy: hesitation is not the end of a turn
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "pause_ms",
    [300, 400, 600, 800, 1000, 1200, 1400, 1600, 1800, 2000],
)
def test_ten_scripted_hesitation_pauses_never_end_the_turn(pause_ms: int) -> None:
    """T3.3 acceptance: 10/10 hesitation pauses of up to 2 s keep the turn open."""
    policy = TurnPolicy(
        min_silence_ms=350, hesitation_ms=2000, hard_endpoint_ms=3500
    )
    verdict = policy.decide(silence_ms=pause_ms, semantic_score=0.2, turn_ms=10_000)
    assert verdict.ended is False, f"a {pause_ms} ms hesitation ended the turn"


def test_semantic_completion_ends_the_turn_early() -> None:
    policy = TurnPolicy(min_silence_ms=350, hesitation_ms=2000, hard_endpoint_ms=3500)
    verdict = policy.decide(silence_ms=400, semantic_score=0.9, turn_ms=3000)
    assert verdict.ended is True
    assert verdict.reason == "semantic"


def test_short_silence_never_ends_even_with_a_confident_detector() -> None:
    policy = TurnPolicy(min_silence_ms=350, hesitation_ms=2000, hard_endpoint_ms=3500)
    assert policy.decide(silence_ms=120, semantic_score=1.0).ended is False


def test_silence_between_hesitation_and_hard_endpoint_keeps_waiting() -> None:
    policy = TurnPolicy(min_silence_ms=350, hesitation_ms=2000, hard_endpoint_ms=3500)
    assert policy.decide(silence_ms=2500, semantic_score=None).ended is False
    assert policy.decide(silence_ms=2500, semantic_score=0.2).ended is False


def test_hard_endpoint_ends_an_abandoned_turn() -> None:
    policy = TurnPolicy(min_silence_ms=350, hesitation_ms=2000, hard_endpoint_ms=3500)
    verdict = policy.decide(silence_ms=3500, semantic_score=None)
    assert verdict.ended is True
    assert verdict.reason == "hard_endpoint"


def test_max_turn_duration_is_a_safety_valve() -> None:
    policy = TurnPolicy(
        min_silence_ms=350, hesitation_ms=2000, hard_endpoint_ms=3500, max_turn_ms=5000
    )
    verdict = policy.decide(silence_ms=400, semantic_score=0.1, turn_ms=5000)
    assert verdict.ended is True
    assert verdict.reason == "max_turn"


def test_a_turn_without_speech_never_ends() -> None:
    policy = TurnPolicy()
    assert policy.decide(silence_ms=10_000, heard_speech=False).ended is False


def test_policy_refuses_a_hard_endpoint_inside_the_hesitation_window() -> None:
    with pytest.raises(ValueError, match="hard_endpoint_ms"):
        TurnPolicy(hesitation_ms=2000, hard_endpoint_ms=2000)
    with pytest.raises(ValueError, match="min_silence_ms"):
        TurnPolicy(min_silence_ms=0)


# --------------------------------------------------------------------------- #
# Sentence chunker: TTS per sentence, not per answer
# --------------------------------------------------------------------------- #
async def _collect(chunks: list[str]) -> list[str]:
    async def deltas() -> AsyncIterator[str]:
        for chunk in chunks:
            yield chunk

    return [sentence async for sentence in SentenceChunker(max_chars=40).chunks(deltas())]


async def test_sentences_are_cut_as_soon_as_they_end() -> None:
    assert await _collect(["Right. ", "What", " is the number?"]) == [
        "Right.",
        "What is the number?",
    ]


async def test_abbreviations_are_not_sentence_boundaries() -> None:
    assert await _collect(["Use e.g. ", "this one. Done."]) == ["Use e.g. this one.", "Done."]


async def test_a_long_sentence_is_cut_on_a_space() -> None:
    text = "word " * 20
    sentences = await _collect([text])
    assert len(sentences) >= 2
    assert all(len(sentence) <= 40 for sentence in sentences)


async def test_the_remainder_is_flushed_without_punctuation() -> None:
    assert await _collect(["no terminal punctuation here"]) == ["no terminal punctuation here"]


async def test_empty_deltas_are_ignored() -> None:
    assert await _collect(["", "Hi.", ""]) == ["Hi."]

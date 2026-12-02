"""Tests of the transplanted GOP scoring (ROADMAP §7 T6.4)."""

from __future__ import annotations

import numpy as np

from capt_local.align import align
from capt_local.gop import PhonemeScore, _softscore, score_phonemes, softscore
from capt_local.model import PhonemeInference
from tests.fakes import BLANK_ID, VOCAB, frames, log_probs_matrix


def _scores(inference: PhonemeInference, expected: list[str]) -> list[PhonemeScore]:
    aligned = align(
        inference.log_probs,
        expected,
        list(VOCAB),
        frame_stride_sec=inference.frame_stride_sec,
        blank_id=BLANK_ID,
    )
    return score_phonemes(
        inference.log_probs, aligned, list(VOCAB), blank_id=BLANK_ID
    )


def test_a_correct_phoneme_scores_high() -> None:
    scores = _scores(frames(("ʃ", "ɪ", "p")), ["ʃ", "ɪ", "p"])
    assert len(scores) == 3
    assert all(score.score > 0.8 for score in scores)
    assert all(score.raw_gop <= 0.0 for score in scores)
    assert [score.phoneme for score in scores] == ["ʃ", "ɪ", "p"]


def test_a_mispronounced_phoneme_scores_low_and_reports_the_heard_one() -> None:
    inference = frames(("ʃ", "ɪ", "p"), peaks={1: "i"})
    scores = _scores(inference, ["ʃ", "ɪ", "p"])
    vowel = scores[1]
    assert vowel.score < 0.2
    assert vowel.dominant_pred == "i"
    assert vowel.dominant_prob > 0.5
    assert scores[0].score > 0.8


def test_blank_and_special_tokens_are_excluded_from_the_best_alternative() -> None:
    # Every frame is blank-dominated: the GOP must still be computed against the
    # best *non-blank* token, otherwise CTC's peaky posterior collapses it.
    matrix = log_probs_matrix(["ʃ"], blank_logit=12.0, peak_logit=6.0)
    aligned = align(matrix, ["ʃ"], list(VOCAB), frame_stride_sec=0.02, blank_id=BLANK_ID)
    scores = score_phonemes(matrix, aligned, list(VOCAB), blank_id=BLANK_ID)
    assert np.isfinite(scores[0].raw_gop)
    assert scores[0].score <= 1.0


def test_the_softscore_maps_a_zero_gop_to_one() -> None:
    assert softscore(0.0) == 1.0
    assert 0.0 < softscore(-1.0) < 1.0
    assert softscore(-1.0, 1.5) == _softscore(-1.0, 1.5)
    assert softscore(-3.0) < softscore(-1.0)


def test_a_span_without_peak_frames_falls_back_to_the_top_frames() -> None:
    matrix = log_probs_matrix(["ʃ"], blank_logit=12.0, peak_logit=6.0)
    aligned = align(matrix, ["ʃ"], list(VOCAB), frame_stride_sec=0.02, blank_id=BLANK_ID)
    scores = score_phonemes(
        matrix, aligned, list(VOCAB), blank_id=BLANK_ID, peak_fraction=0.5
    )
    assert 0.0 <= scores[0].score <= 1.0
    assert scores[0].dominant_pred


def test_a_vocabulary_without_phonemes_does_not_crash() -> None:
    # Every token is special: the mask falls back instead of dividing by an empty
    # "best alternative" (the donor's guard, kept verbatim).
    vocab = [f"<token-{index}>" for index in range(len(VOCAB))]
    matrix = log_probs_matrix(["ʃ"], frames_per_token=2)
    aligned = align(matrix, ["ʃ"], list(VOCAB), frame_stride_sec=0.02, blank_id=BLANK_ID)
    scores = score_phonemes(matrix, aligned, vocab, blank_id=BLANK_ID)
    assert len(scores) == 1
    assert np.isfinite(scores[0].score)

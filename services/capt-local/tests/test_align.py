"""Tests of the transplanted CTC forced alignment (ROADMAP §7 T6.4)."""

from __future__ import annotations

import numpy as np

from capt_local.align import align, token_ids_for
from tests.fakes import BLANK_ID, VOCAB, frames, log_probs_matrix, vocab_index


def test_the_expected_phonemes_are_aligned_in_order() -> None:
    inference = frames(("ʃ", "ɪ", "p"))
    aligned = align(
        inference.log_probs,
        ["ʃ", "ɪ", "p"],
        list(VOCAB),
        frame_stride_sec=inference.frame_stride_sec,
        blank_id=BLANK_ID,
    )
    assert [entry.phoneme for entry in aligned] == ["ʃ", "ɪ", "p"]
    assert [entry.token_id for entry in aligned] == [
        vocab_index("ʃ"),
        vocab_index("ɪ"),
        vocab_index("p"),
    ]
    for left, right in zip(aligned, aligned[1:], strict=False):
        assert left.end_frame <= right.start_frame
    for entry in aligned:
        assert entry.start_frame <= entry.end_frame
        assert entry.start_sec <= entry.end_sec
        assert 0.0 <= entry.conf <= 1.0


def test_diacritics_are_stripped_when_matching_the_vocabulary() -> None:
    ids, kept = token_ids_for(["ʃ", "ˈɪ", "iː"], list(VOCAB))
    assert kept == ["ʃ", "ɪ", "i"]
    assert ids == [vocab_index("ʃ"), vocab_index("ɪ"), vocab_index("i")]


def test_a_phoneme_outside_the_vocabulary_is_skipped_not_invented() -> None:
    ids, kept = token_ids_for(["ʃ", "q", "p"], list(VOCAB))
    assert kept == ["ʃ", "p"]
    assert len(ids) == 2


def test_an_empty_phrase_aligns_to_nothing() -> None:
    matrix = log_probs_matrix([])
    assert align(matrix, [], list(VOCAB), frame_stride_sec=0.02) == []
    assert align(np.zeros((0, len(VOCAB))), ["ʃ"], list(VOCAB), frame_stride_sec=0.02) == []


def test_the_viterbi_matches_a_reference_implementation() -> None:
    """The vectorised Viterbi equals a straightforward DP over the same lattice."""
    rng = np.random.default_rng(20261201)
    tracks, tokens = 40, 120
    for _ in range(tracks):
        matrix = rng.standard_normal((tokens, len(VOCAB)))
        ids = list(rng.integers(1, len(VOCAB), size=6))
        vectorised = _spans(matrix, ids, BLANK_ID)
        reference = _reference_spans(matrix, ids, BLANK_ID)
        assert vectorised == reference


def _spans(matrix: np.ndarray, ids: list[int], blank_id: int) -> list[tuple[int, int]]:
    from capt_local.align import _ctc_forced_align

    return _ctc_forced_align(matrix, ids, blank_id=blank_id)


def _reference_spans(
    matrix: np.ndarray, ids: list[int], blank_id: int
) -> list[tuple[int, int]]:
    """Frame-by-frame reference DP over the extended CTC state (donor test)."""
    frames_count = matrix.shape[0]
    count = len(ids)
    extended = [blank_id]
    for token_id in ids:
        extended += [token_id, blank_id]
    states = len(extended)
    negative = -1e18
    trellis = [[negative] * states for _ in range(frames_count)]
    back = [[0] * states for _ in range(frames_count)]
    trellis[0][0] = matrix[0, extended[0]]
    for state in range(1, states):
        trellis[0][state] = negative
    if states > 1:
        trellis[0][1] = matrix[0, extended[1]]
    for frame in range(1, frames_count):
        for state in range(states):
            candidates = [(trellis[frame - 1][state], 0)]
            if state - 1 >= 0:
                candidates.append((trellis[frame - 1][state - 1], 1))
            if (
                state - 2 >= 0
                and extended[state] != blank_id
                and extended[state] != extended[state - 2]
            ):
                candidates.append((trellis[frame - 1][state - 2], 2))
            best_score, step = max(candidates, key=lambda item: item[0])
            trellis[frame][state] = best_score + matrix[frame, extended[state]]
            back[frame][state] = step
    final = max(
        (states - 1, states - 2),
        key=lambda state: trellis[frames_count - 1][state],
    )
    path = []
    state = final
    for frame in range(frames_count - 1, -1, -1):
        path.append(state)
        state -= back[frame][state]
        if state < 0:
            state = 0
    path.reverse()
    spans: list[tuple[int, int]] = []
    for index in range(count):
        found = [frame for frame, assigned in enumerate(path) if assigned == 2 * index + 1]
        if not found:
            previous = spans[-1][1] if spans else 0
            spans.append((previous, previous))
        else:
            spans.append((found[0], found[-1]))
    return spans

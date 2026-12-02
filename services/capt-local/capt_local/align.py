"""Forced alignment of expected phonemes to CTC log-probabilities (ROADMAP T6.4).

Transplanted from SpeaKoach — ``speakcoach/pronunciation/align.py`` — MIT License,
Copyright (c) 2026 wzsyyh and SpeaKoach contributors, commit
``5ce9aba82c19aa09a0a04e37e0366f837e4edd6d`` (v0.3.1, 2026-07-21), as recorded in
``THIRD_PARTY_NOTICES.txt`` block [7].  The transplanted code is the hand-rolled,
vectorised Viterbi over the CTC lattice (``ctc_segmentation`` targets utterance
boundaries and gave poor phoneme-level spans, and torchaudio's ``forced_align``
was removed in 2.9).  Modifications are © english-project contributors,
AGPL-3.0-only: dataclass ``frozen=True``, numpy typing and the logger name.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AlignedPhoneme:
    """One expected phoneme and the frames the CTC lattice assigned to it."""

    phoneme: str
    token_id: int
    start_frame: int
    end_frame: int
    start_sec: float
    end_sec: float
    #: Mean posterior of the phoneme inside its span (0..1).
    conf: float


def _vocab_index(vocab: list[str]) -> dict[str, int]:
    return {tok: i for i, tok in enumerate(vocab)}


def token_ids_for(
    phonemes: list[str], vocab: list[str]
) -> tuple[list[int], list[str]]:
    """Map expected phonemes onto the model vocabulary, keeping the matched ones.

    espeak emits diacritics (``ː ˈ ˌ``) that the wav2vec2 label space does not
    carry, so a phoneme is matched after stripping them; unmatched phonemes are
    dropped with a debug line instead of being invented.
    """
    idx = _vocab_index(vocab)
    ids: list[int] = []
    kept: list[str] = []
    for phoneme in phonemes:
        if phoneme in idx:
            ids.append(idx[phoneme])
            kept.append(phoneme)
            continue
        stripped = phoneme.replace("ː", "").replace("ˈ", "").replace("ˌ", "")
        if stripped and stripped in idx:
            ids.append(idx[stripped])
            kept.append(stripped)
            continue
        log.debug("phoneme %r is not in the model vocabulary, skipping", phoneme)
    return ids, kept


#: Kept for the transplanted call sites/tests that use the donor's private name.
_to_token_ids = token_ids_for


def _ctc_forced_align(
    log_probs: np.ndarray,
    token_ids: list[int],
    blank_id: int,
) -> list[tuple[int, int]]:
    """Return per-token ``(start_frame, end_frame)`` spans via CTC Viterbi.

    Frame assignments satisfy: blanks between tokens are attributed to the
    preceding non-blank (so every frame belongs to exactly one token except the
    leading blank, which is skipped).
    """
    frames, _ = log_probs.shape
    count = len(token_ids)
    if count == 0 or frames == 0:
        return []

    # Extended token sequence with blanks: b t0 b t1 b t2 ... b tN b
    extended = [blank_id]
    for token_id in token_ids:
        extended.append(token_id)
        extended.append(blank_id)
    states = len(extended)  # 2N + 1
    extended_array = np.asarray(extended)

    negative_inf = -1e18
    trellis = np.full((frames, states), negative_inf, dtype=np.float64)
    backptr = np.zeros((frames, states), dtype=np.int8)  # 0 stay, 1 s-1, 2 s-2

    # Emission log-probs gathered per extended state, once for all frames.
    emit = log_probs[:, extended_array]

    # CTC skip: allowed only if current is non-blank AND differs from s-2.
    skip_ok = np.zeros(states, dtype=bool)
    skip_ok[2:] = (extended_array[2:] != blank_id) & (extended_array[2:] != extended_array[:-2])

    trellis[0, 0] = emit[0, 0]
    if states > 1:
        trellis[0, 1] = emit[0, 1]

    from_one = np.empty(states, dtype=np.float64)
    from_two = np.empty(states, dtype=np.float64)
    for frame in range(1, frames):
        previous = trellis[frame - 1]
        from_one[0] = negative_inf
        from_one[1:] = previous[:-1]
        from_two[:2] = negative_inf
        from_two[2:] = previous[:-2]
        np.copyto(from_two, negative_inf, where=~skip_ok)
        candidates = np.stack((previous, from_one, from_two))
        best = np.argmax(candidates, axis=0)
        trellis[frame] = candidates[best, np.arange(states)] + emit[frame]
        backptr[frame] = best

    # Best final state: either last blank or last real token.
    end_states = [states - 1]
    if states - 2 >= 0:
        end_states.append(states - 2)
    final_state = max(end_states, key=lambda state: trellis[frames - 1, state])

    path_states = [0] * frames
    state = final_state
    for frame in range(frames - 1, -1, -1):
        path_states[frame] = state
        step = backptr[frame, state]
        state -= int(step)
        if state < 0:
            state = 0

    path_array = np.asarray(path_states)
    spans: list[tuple[int, int]] = []
    for index in range(count):
        target_state = 2 * index + 1
        assigned = np.flatnonzero(path_array == target_state)
        if assigned.size == 0:
            # Viterbi skipped the token: keep a zero-width span at the previous
            # boundary so downstream code still has one entry per phoneme.
            previous_end = spans[-1][1] if spans else 0
            spans.append((previous_end, previous_end))
        else:
            spans.append((int(assigned[0]), int(assigned[-1])))
    return spans


def align(
    log_probs: np.ndarray,
    expected_phonemes: list[str],
    vocab: list[str],
    frame_stride_sec: float,
    blank_id: int = 0,
) -> list[AlignedPhoneme]:
    """Align ``expected_phonemes`` to the ``(T, V)`` CTC log-probabilities."""
    ids, kept = token_ids_for(expected_phonemes, vocab)
    if not ids:
        return []

    spans = _ctc_forced_align(log_probs, ids, blank_id=blank_id)
    frames = log_probs.shape[0]

    aligned: list[AlignedPhoneme] = []
    for phoneme, token_id, (start, end) in zip(kept, ids, spans, strict=False):
        start = max(0, start)
        end = min(frames - 1, end)
        if end < start:
            end = start
        span_logp = log_probs[start : end + 1, token_id]
        confidence = float(np.mean(np.exp(span_logp))) if span_logp.size else 0.0
        aligned.append(
            AlignedPhoneme(
                phoneme=phoneme,
                token_id=token_id,
                start_frame=start,
                end_frame=end,
                start_sec=start * frame_stride_sec,
                end_sec=end * frame_stride_sec,
                conf=confidence,
            )
        )
    return aligned


__all__ = ["AlignedPhoneme", "align", "token_ids_for"]

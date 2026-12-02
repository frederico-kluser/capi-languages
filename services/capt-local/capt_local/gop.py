"""Goodness of Pronunciation (GOP) scoring from CTC log-probabilities (T6.4).

Transplanted from SpeaKoach — ``speakcoach/pronunciation/gop.py`` — MIT License,
Copyright (c) 2026 wzsyyh and SpeaKoach contributors, commit
``5ce9aba82c19aa09a0a04e37e0366f837e4edd6d`` (v0.3.1, 2026-07-21), as recorded in
``THIRD_PARTY_NOTICES.txt`` block [7].  Modifications are © english-project
contributors, AGPL-3.0-only: package-relative import, ``frozen`` dataclasses and
the logger name.

Classic definition (Witt & Young 2000), adapted for CTC models::

    GOP(p) = (1/|F_p|) * sum_{t in F_p} [ log P(p | x_t) - max_{q in Q} log P(q | x_t) ]

``Q`` excludes the blank label and other special tokens (otherwise CTC's peaky
posterior always picks blank as the "best" and GOP collapses).  Only the top-K
frames within the span are used: aligned phoneme spans are dominated by blanks,
and only the CTC "peak" frames carry useful acoustic evidence.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np

from capt_local.align import AlignedPhoneme

log = logging.getLogger(__name__)

#: Tokens of the wav2vec2 label space that are not phonemes.
SPECIAL_TOKENS = {"<pad>", "<s>", "</s>", "<unk>", "|"}

#: Display temperature of the raw log-ratio (donor heuristic, documented).
DEFAULT_TEMPERATURE = 1.5


@dataclass(frozen=True, slots=True)
class PhonemeScore:
    """One scored phoneme: display score, raw log-ratio and preferred prediction."""

    phoneme: str
    score: float  # 0..1, higher = better
    raw_gop: float  # raw log-ratio, <= 0
    dominant_pred: str  # non-blank phoneme the model preferred in the peak frames
    dominant_prob: float  # mean probability of that prediction in the peak frames


def _valid_token_mask(vocab: list[str], blank_id: int) -> np.ndarray:
    """Boolean mask over the vocabulary: True where the token is a real phoneme."""
    mask = np.ones(len(vocab), dtype=bool)
    mask[blank_id] = False
    for index, token in enumerate(vocab):
        if token in SPECIAL_TOKENS or token.startswith("<") or token == "":
            mask[index] = False
    return mask


def softscore(raw_gop: float, temperature: float = DEFAULT_TEMPERATURE) -> float:
    """Map a raw GOP (<= 0) onto ``(0, 1]``; ``raw_gop == 0`` maps to 1.0."""
    return float(np.exp(raw_gop / temperature))


def _softscore(raw_gop: float, temperature: float = DEFAULT_TEMPERATURE) -> float:
    """Donor name of :func:`softscore` (kept for the transplanted tests)."""
    return softscore(raw_gop, temperature)


def score_phonemes(
    log_probs: np.ndarray,
    aligned: list[AlignedPhoneme],
    vocab: list[str],
    blank_id: int = 0,
    peak_fraction: float = 0.4,
) -> list[PhonemeScore]:
    """Score each aligned phoneme with the CTC GOP of the donor."""
    out: list[PhonemeScore] = []
    frames, size = log_probs.shape

    valid_mask = _valid_token_mask(vocab, blank_id)
    if not valid_mask.any():
        log.warning("no valid phoneme tokens in the vocabulary")
        valid_mask[0] = True  # avoid an all-False crash

    masked_log_probs = np.where(valid_mask[None, :], log_probs, -np.inf)  # [T, V]
    best_nonblank_logp = masked_log_probs.max(axis=-1)  # [T]
    blank_logp = log_probs[:, blank_id]  # [T]

    # A frame is a "peak" if its best non-blank log-prob is within ~e^-3 of blank.
    peak_frames = best_nonblank_logp > (blank_logp - 3.0)

    for aligned_phoneme in aligned:
        start = max(0, aligned_phoneme.start_frame)
        end = min(frames, aligned_phoneme.end_frame + 1)
        if end <= start or aligned_phoneme.token_id < 0:
            out.append(PhonemeScore(aligned_phoneme.phoneme, 0.0, -10.0, "", 0.0))
            continue

        span = slice(start, end)
        frame_peaks = peak_frames[span]
        if not frame_peaks.any():
            span_best = best_nonblank_logp[span]
            top_k = max(1, int(len(span_best) * peak_fraction))
            top_index = np.argsort(-span_best)[:top_k]
            selected_frames = np.arange(start, end)[top_index]
        else:
            selected_frames = np.arange(start, end)[frame_peaks]

        selected = log_probs[selected_frames]  # [F, V]
        log_p_expected = selected[:, aligned_phoneme.token_id]
        log_p_best = np.where(valid_mask[None, :], selected, -np.inf).max(axis=-1)
        raw_gop = float(np.mean(log_p_expected - log_p_best))  # <= 0

        summed = np.where(valid_mask, selected.sum(axis=0), -np.inf)
        dominant_index = int(np.argmax(summed))
        dominant_phoneme = vocab[dominant_index] if 0 <= dominant_index < size else "?"
        dominant_prob = float(np.mean(np.exp(selected[:, dominant_index])))

        out.append(
            PhonemeScore(
                phoneme=aligned_phoneme.phoneme,
                score=softscore(raw_gop),
                raw_gop=raw_gop,
                dominant_pred=dominant_phoneme,
                dominant_prob=dominant_prob,
            )
        )
    return out


__all__ = [
    "DEFAULT_TEMPERATURE",
    "PhonemeScore",
    "SPECIAL_TOKENS",
    "score_phonemes",
    "softscore",
]

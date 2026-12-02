"""Offline CAPT assessment: expected phonemes → CTC alignment → GOP evidence.

This module is the pure-numpy heart of ``services/capt-local`` (ROADMAP §7 T6.4):
it takes the canonical ``acoustic_evidence`` shape of §3.5/T5.1 (``engine:
"local"``), so a future backend seam can persist it exactly like the Azure path.
Two facts are deliberately *not* produced offline, and the document says so by
leaving them null/empty:

* ``prosody`` — there is no prosody model in the donor; shadowing keeps using the
  T5.1 CAPT on the server and the local mode is the fallback for production;
* ``deviations`` — mapping a phoneme pair to the PB→EN taxonomy is T5.1's
  ``taxonomy_map`` (principle P3: the LLM only verbalises measured evidence; the
  service reports the measured pair, the canonical taxonomy lives in the backend).
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import numpy as np

from capt_local.align import AlignedPhoneme, align, token_ids_for
from capt_local.config import DEFAULT_SAMPLE_RATE, Settings
from capt_local.errors import AssessmentError
from capt_local.gop import PhonemeScore, score_phonemes
from capt_local.model import PhonemeInference

ENGINE = "capt-local"
#: The canonical ``acoustic_evidence.engine`` enum of content/schemas (§3.5).
ENGINE_ENUM: Literal["local"] = "local"


class PhonemeEngine(Protocol):
    """Minimal model surface the assessor needs (the real engine or a fake)."""

    model_id: str

    def infer(
        self, samples: np.ndarray, *, sample_rate: int = DEFAULT_SAMPLE_RATE
    ) -> PhonemeInference: ...


class G2P(Protocol):
    """Minimal G2P surface the assessor needs (espeak or a fake)."""

    def text_to_ipa(self, text: str) -> list[tuple[str, Sequence[str]]]: ...


def _rounded(value: float) -> float:
    return round(float(value), 1)


@dataclass(frozen=True, slots=True)
class LocalCaptAssessor:
    """Assess one recording against its expected text (scripted take)."""

    engine: PhonemeEngine
    g2p: G2P
    settings: Settings = Settings()

    def assess(
        self,
        wav: bytes,
        *,
        expected_text: str,
        utterance_id: str | uuid.UUID | None = None,
        mode: str = "scripted",
    ) -> dict[str, Any]:
        """Return canonical acoustic evidence for one ADR-006 WAV."""
        from capt_local.audio import decode_wav, duration_ms  # local: keep import cost low

        text = (expected_text or "").strip()
        if not text:
            raise AssessmentError("expected_text is required: the CAPT needs a reference")
        samples = decode_wav(wav, sample_rate=self.settings.sample_rate)
        words = [(word, tuple(phonemes)) for word, phonemes in self.g2p.text_to_ipa(text)]
        words = [(word, phonemes) for word, phonemes in words if phonemes]
        if not words:
            raise AssessmentError("the expected text produced no phonemes to align")

        inference = self.engine.infer(samples, sample_rate=self.settings.sample_rate)
        flat: list[str] = [phoneme for _word, phonemes in words for phoneme in phonemes]
        aligned = align(
            inference.log_probs,
            flat,
            list(inference.vocab),
            frame_stride_sec=inference.frame_stride_sec,
            blank_id=inference.blank_id,
        )
        if not aligned:
            raise AssessmentError(
                "no expected phoneme is in the model vocabulary; nothing to align"
            )
        scores = score_phonemes(
            inference.log_probs, aligned, list(inference.vocab), blank_id=inference.blank_id
        )

        # The aligner keeps exactly one entry per in-vocabulary phoneme, in order;
        # group them back into words with the same per-word vocabulary mapping.
        kept_per_word = [
            len(token_ids_for(list(phonemes), list(inference.vocab))[0])
            for _word, phonemes in words
        ]
        grouped = _group_by_word(
            words,
            aligned,
            scores,
            kept_per_word,
            mispronunciation_below=self.settings.mispronunciation_below,
        )

        all_scores = [entry["score"] for word in grouped for entry in word["phonemes"]]
        overall_accuracy = _rounded(float(np.mean(all_scores))) if all_scores else 0.0
        return {
            "engine": ENGINE_ENUM,
            "utterance_id": str(utterance_id or uuid.uuid4()),
            "mode": mode if mode in {"scripted", "spontaneous"} else "scripted",
            "reference_text": text,
            "audio_duration_ms": duration_ms(samples, sample_rate=self.settings.sample_rate),
            "overall": {
                "accuracy_score": overall_accuracy,
                "fluency_score": None,
                "completeness_score": None,
                "prosody_score": None,
                "pron_score": overall_accuracy,
                "cefr_score": None,
                "expected_score": None,
            },
            "prosody": None,
            "words": [
                {
                    "word": word["word"],
                    "accuracy_score": word["accuracy_score"],
                    "error_type": word["error_type"],
                    "offset_ms": word["offset_ms"],
                    "duration_ms": word["duration_ms"],
                    "phonemes": word["phonemes"],
                }
                for word in grouped
            ],
            "deviations": [],
        }


def _group_by_word(
    words: Sequence[tuple[str, Sequence[str]]],
    aligned: Sequence[AlignedPhoneme],
    scores: Sequence[PhonemeScore],
    kept_per_word: Sequence[int],
    *,
    mispronunciation_below: float,
) -> list[dict[str, Any]]:
    """Slice the flat alignment back into words and build the wire rows."""
    grouped: list[dict[str, Any]] = []
    cursor = 0
    for (word, _phonemes), kept in zip(words, kept_per_word, strict=False):
        window = list(
            zip(
                aligned[cursor : cursor + kept],
                scores[cursor : cursor + kept],
                strict=False,
            )
        )
        cursor += kept
        if not window:
            continue
        phoneme_rows = [
            {
                "phoneme": aligned_entry.phoneme,
                "score": _rounded(phoneme_score.score * 100.0),
                "expected": True,
                "heard": (
                    phoneme_score.dominant_pred
                    if phoneme_score.dominant_pred
                    and phoneme_score.dominant_pred != aligned_entry.phoneme
                    else None
                ),
            }
            for aligned_entry, phoneme_score in window
        ]
        word_score = _rounded(float(np.mean([row["score"] for row in phoneme_rows])))
        start_ms = int(round(window[0][0].start_sec * 1000.0))
        end_ms = int(round(max(entry.end_sec for entry, _score in window) * 1000.0))
        end_ms = max(end_ms, start_ms)
        grouped.append(
            {
                "word": word,
                "accuracy_score": word_score,
                "error_type": (
                    "none" if word_score >= mispronunciation_below else "mispronunciation"
                ),
                "offset_ms": start_ms,
                "duration_ms": end_ms - start_ms,
                "phonemes": phoneme_rows,
            }
        )
    return grouped


__all__ = ["ENGINE", "ENGINE_ENUM", "G2P", "LocalCaptAssessor", "PhonemeEngine"]

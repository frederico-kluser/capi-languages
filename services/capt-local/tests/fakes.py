"""Deterministic fakes and synthetic frames for the offline CAPT suite.

No weight is downloaded and no audio is recorded: :func:`log_probs_matrix`
generates a CTC-shaped matrix with one strong "peak" frame per expected phoneme,
which is exactly what the Viterbi/GOP math consumes.
"""

from __future__ import annotations

import io
import uuid
import wave
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np

from capt_local.config import DEFAULT_MODEL_ID, DEFAULT_SAMPLE_RATE
from capt_local.g2p import tokenize_words
from capt_local.model import PhonemeInference

#: Small espeak-IPA vocabulary; index = token id, ``<pad>`` is the CTC blank.
VOCAB: tuple[str, ...] = (
    "<pad>",
    "<s>",
    "</s>",
    "<unk>",
    "|",
    "ə",
    "ʃ",
    "ɪ",
    "p",
    "i",
    "l",
    "ɛ",
    "f",
    "t",
    "ð",
    "n",
    "d",
    "s",
    "k",
    "b",
    "m",
)
BLANK_ID = 0


def vocab_index(token: str) -> int:
    return VOCAB.index(token)


def log_probs_matrix(
    tokens: Sequence[str],
    *,
    frames_per_token: int = 3,
    lead: int = 1,
    trail: int = 1,
    peaks: Mapping[int, str] | None = None,
    peak_logit: float = 6.0,
    blank_logit: float = 3.0,
) -> np.ndarray:
    """A ``(T, V)`` log-softmax matrix with one peak frame per expected token.

    ``peaks`` overrides what the model "heard" at one token's peak frame — that is
    how the tests script a mispronunciation without any real audio.
    """
    size = len(VOCAB)
    rows = lead + len(tokens) * frames_per_token + trail
    logits = np.zeros((rows, size), dtype=np.float64)
    logits[:, BLANK_ID] = blank_logit
    for index, token in enumerate(tokens):
        heard = (peaks or {}).get(index, token)
        peak = lead + index * frames_per_token + frames_per_token // 2
        logits[peak, :] = 0.0
        logits[peak, vocab_index(heard)] = peak_logit
    shifted = logits - logits.max(axis=1, keepdims=True)
    log_probs = shifted - np.log(np.exp(shifted).sum(axis=1, keepdims=True))
    return log_probs


def frames(
    tokens: Sequence[str],
    *,
    peaks: Mapping[int, str] | None = None,
    frames_per_token: int = 3,
) -> PhonemeInference:
    """Synthetic inference result for ``tokens`` (stride fixed at 20 ms)."""
    matrix = log_probs_matrix(
        tokens, peaks=peaks, frames_per_token=frames_per_token
    )
    return PhonemeInference(
        log_probs=matrix,
        vocab=VOCAB,
        blank_id=BLANK_ID,
        frame_stride_sec=0.02,
    )


class FakeEngine:
    """A ``Wav2Vec2Engine`` stand-in that returns pre-built synthetic frames."""

    model_id = DEFAULT_MODEL_ID

    def __init__(self, inference: PhonemeInference) -> None:
        self.inference = inference
        self.calls: list[tuple[int, int]] = []

    def infer(
        self, samples: np.ndarray, *, sample_rate: int = DEFAULT_SAMPLE_RATE
    ) -> PhonemeInference:
        self.calls.append((int(samples.size), sample_rate))
        return self.inference


class FakeG2P:
    """Word → phonemes map with the same tokenisation the service uses."""

    def __init__(self, mapping: Mapping[str, Sequence[str]] | None = None) -> None:
        self.mapping = {
            word: tuple(phonemes)
            for word, phonemes in (
                mapping
                or {
                    "ship": ("ʃ", "ɪ", "p"),
                    "sheep": ("ʃ", "i", "p"),
                    "the": ("ð", "ə"),
                    "left": ("l", "ɛ", "f", "t"),
                }
            ).items()
        }
        self.calls: list[str] = []

    def text_to_ipa(self, text: str) -> list[tuple[str, Sequence[str]]]:
        self.calls.append(text)
        rows: list[tuple[str, Sequence[str]]] = []
        for word in tokenize_words(text):
            if word.lower() not in self.mapping:
                raise AssertionError(f"unexpected word in the fake G2P: {word!r}")
            rows.append((word, self.mapping[word.lower()]))
        return rows


def tone_wav(
    milliseconds: int = 1_000,
    *,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    frequency: float = 440.0,
    amplitude: float = 0.3,
) -> bytes:
    """A deterministic PCM16/16 kHz/mono WAV (ADR-006)."""
    count = max(1, int(sample_rate * milliseconds / 1000))
    time = np.arange(count, dtype=np.float64) / sample_rate
    samples = np.sin(2.0 * np.pi * frequency * time) * amplitude * 32767.0
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(sample_rate)
        writer.writeframes(samples.astype(np.int16).tobytes())
    return buffer.getvalue()


def wav_with(
    samples: np.ndarray,
    *,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    channels: int = 1,
    width: int = 2,
) -> bytes:
    """A WAV container with the given header/samples (used to test validation)."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(channels)
        writer.setsampwidth(width)
        writer.setframerate(sample_rate)
        raw = samples
        if width == 2:
            raw = samples.astype(np.int16)
        writer.writeframes(raw.tobytes())
    return buffer.getvalue()


def canonical_evidence(
    *,
    reference_text: str = "ship",
    utterance_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """A schema-valid ``acoustic_evidence`` document (what ``/assess`` answers)."""
    return {
        "engine": "local",
        "utterance_id": str(utterance_id or uuid.uuid4()),
        "mode": "scripted",
        "reference_text": reference_text,
        "audio_duration_ms": 1_000,
        "overall": {
            "accuracy_score": 82.0,
            "fluency_score": None,
            "completeness_score": None,
            "prosody_score": None,
            "pron_score": 82.0,
            "cefr_score": None,
            "expected_score": None,
        },
        "prosody": None,
        "words": [
            {
                "word": "ship",
                "accuracy_score": 82.0,
                "error_type": "none",
                "offset_ms": 0,
                "duration_ms": 600,
                "phonemes": [
                    {"phoneme": "ʃ", "score": 90.0, "expected": True, "heard": None},
                    {"phoneme": "ɪ", "score": 80.0, "expected": True, "heard": None},
                    {"phoneme": "p", "score": 76.0, "expected": True, "heard": None},
                ],
            }
        ],
        "deviations": [],
    }


class FakeAssessor:
    """An ``Assessor`` that records the call and answers a fixed evidence document."""

    def __init__(self, evidence: Mapping[str, Any] | None = None) -> None:
        self.evidence = dict(evidence or canonical_evidence())
        self.calls: list[dict[str, Any]] = []

    def assess(
        self,
        wav: bytes,
        *,
        expected_text: str,
        utterance_id: str | None = None,
        mode: str = "scripted",
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "bytes": len(wav),
                "expected_text": expected_text,
                "utterance_id": utterance_id,
                "mode": mode,
            }
        )
        return dict(self.evidence)


class FailingAssessor:
    """An ``Assessor`` that raises one scripted error."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    def assess(
        self,
        wav: bytes,
        *,
        expected_text: str,
        utterance_id: str | None = None,
        mode: str = "scripted",
    ) -> dict[str, Any]:
        raise self.error

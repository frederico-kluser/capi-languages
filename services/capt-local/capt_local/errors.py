"""Typed errors of the offline CAPT service (ROADMAP §7 T6.4)."""

from __future__ import annotations


class CaptLocalError(RuntimeError):
    """Base class of every offline-CAPT failure."""


class ModelUnavailableError(CaptLocalError):
    """The wav2vec2 weights or the optional torch/transformers wheels are missing.

    The message names the exact weights the real audio path needs, so an operator
    can install them without reading the code.
    """


class G2PUnavailableError(CaptLocalError):
    """espeak-ng (system package) or the ``phonemizer`` wheel is missing."""


class AudioFormatError(CaptLocalError):
    """The bytes are not the ADR-006 audit format (WAV PCM16, 16 kHz, mono)."""


class AssessmentError(CaptLocalError):
    """The frames cannot be assessed (no phonemes to align, empty inference)."""


__all__ = [
    "AssessmentError",
    "AudioFormatError",
    "CaptLocalError",
    "G2PUnavailableError",
    "ModelUnavailableError",
]

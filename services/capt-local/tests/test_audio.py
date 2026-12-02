"""Tests of the WAV validation of the ADR-006 audit format (ROADMAP T6.4)."""

from __future__ import annotations

import numpy as np
import pytest

from capt_local.audio import decode_wav, duration_ms
from capt_local.errors import AudioFormatError
from tests.fakes import tone_wav, wav_with


def test_a_pcm16_mono_16k_wav_decodes_into_float_samples() -> None:
    samples = decode_wav(tone_wav(500))
    assert samples.dtype == np.float32
    assert samples.size == 8_000
    assert float(np.max(np.abs(samples))) <= 1.0
    assert duration_ms(samples) == 500


def test_an_empty_upload_is_rejected() -> None:
    with pytest.raises(AudioFormatError, match="empty"):
        decode_wav(b"")


def test_a_non_wav_upload_is_rejected() -> None:
    with pytest.raises(AudioFormatError, match="not a readable WAV"):
        decode_wav(b"not a wave file")


def test_stereo_is_rejected_instead_of_downmixed() -> None:
    data = wav_with(np.zeros(200, dtype=np.int16), channels=2)
    with pytest.raises(AudioFormatError, match="mono"):
        decode_wav(data)


def test_an_eight_bit_file_is_rejected() -> None:
    data = wav_with(np.zeros(200, dtype=np.uint8), width=1)
    with pytest.raises(AudioFormatError, match="PCM16"):
        decode_wav(data)


def test_a_wrong_sample_rate_is_rejected_instead_of_resampled() -> None:
    data = wav_with(np.zeros(44_100, dtype=np.int16), sample_rate=44_100)
    with pytest.raises(AudioFormatError, match="16000 Hz"):
        decode_wav(data)


def test_a_wav_without_frames_is_rejected() -> None:
    with pytest.raises(AudioFormatError, match="no samples"):
        decode_wav(wav_with(np.array([], dtype=np.int16)))

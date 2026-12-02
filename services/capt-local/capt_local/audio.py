"""WAV decoding of the ADR-006 audit format (WAV PCM16, 16 kHz, mono).

Standard library only, so the pure-numpy path stays dependency-free: the model
does the feature extraction, not ``librosa``/``soundfile``.
"""

from __future__ import annotations

import io
import wave

import numpy as np

from capt_local.config import DEFAULT_SAMPLE_RATE
from capt_local.errors import AudioFormatError

#: int16 full scale; dividing by it puts the waveform in [-1, 1].
PCM16_MAX = 32768.0


def decode_wav(data: bytes, *, sample_rate: int = DEFAULT_SAMPLE_RATE) -> np.ndarray:
    """Decode one ADR-006 WAV into a float32 mono waveform.

    The format is validated instead of silently converted: the CAPT path must not
    assess an audio file the rest of the pipeline would reject (T5.1 does the
    same with ``segment_wav``).
    """
    if not data:
        raise AudioFormatError("the upload is empty")
    try:
        with wave.open(io.BytesIO(data), "rb") as reader:
            channels = reader.getnchannels()
            width = reader.getsampwidth()
            rate = reader.getframerate()
            frames = reader.readframes(reader.getnframes())
    except (wave.Error, EOFError) as error:
        raise AudioFormatError(f"the upload is not a readable WAV file: {error}") from error
    if channels != 1:
        raise AudioFormatError(f"audio must be mono, got {channels} channels (ADR-006)")
    if width != 2:
        raise AudioFormatError(f"audio must be PCM16, got {width * 8}-bit samples (ADR-006)")
    if rate != sample_rate:
        raise AudioFormatError(
            f"audio must be {sample_rate} Hz, got {rate} Hz (ADR-006); resample before uploading"
        )
    if not frames:
        raise AudioFormatError("the WAV file has no samples")
    samples = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / PCM16_MAX
    return samples


def duration_ms(samples: np.ndarray, *, sample_rate: int = DEFAULT_SAMPLE_RATE) -> int:
    """Duration of a decoded waveform in whole milliseconds."""
    return int(round(float(samples.size) / float(sample_rate) * 1000.0))


__all__ = ["PCM16_MAX", "decode_wav", "duration_ms"]

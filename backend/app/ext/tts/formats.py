"""Audio container helpers for the reference TTS service (ROADMAP §3.9, ADR-006).

ADR-006 settles the two artefacts of every generated clip:

* **WAV PCM16, 16 kHz, mono** — the audit/reference format, comparable with the
  learner's own take and accepted by Azure/AssemblyAI (T4.2, T5.1);
* **MP3** — what AnkiWeb and iOS play.

No codec runs locally.  The project does not ship an MP3 encoder, so the service
asks the provider for the encoded stream and stores it byte-for-byte; for WAV it
asks for raw ``pcm_s16le`` at 16 kHz and this module only *wraps* the samples in
a RIFF/WAVE container with the standard library :mod:`wave` — a container
operation, never transcoding.
"""

from __future__ import annotations

import io
import wave
from dataclasses import dataclass
from typing import Literal

#: ADR-006 audit format: PCM16, 16 kHz, mono.
PCM16_SAMPLE_RATE = 16_000
PCM16_CHANNELS = 1
PCM16_SAMPLE_WIDTH = 2  # bytes per sample (16 bits)

AudioFormat = Literal["mp3", "pcm16"]
AudioKind = Literal["wav", "mp3", "pcm16", "unknown"]

_CONTENT_TYPES: dict[str, str] = {"mp3": "audio/mpeg", "pcm16": "audio/wav", "wav": "audio/wav"}
_EXTENSIONS: dict[str, str] = {"mp3": "mp3", "pcm16": "wav", "wav": "wav"}


class AudioFormatError(ValueError):
    """The bytes are not the audio format the caller expected."""


@dataclass(frozen=True, slots=True)
class WavInfo:
    """Header facts of a RIFF/WAVE payload (what ADR-006 pins for auditing)."""

    channels: int
    sample_rate: int
    sample_width: int
    frames: int

    @property
    def duration_ms(self) -> int:
        if self.sample_rate <= 0:
            return 0
        return round(self.frames * 1000 / self.sample_rate)


def content_type(audio_format: str) -> str:
    """HTTP content type stored alongside the object (``audio/mpeg``/``audio/wav``)."""
    try:
        return _CONTENT_TYPES[audio_format]
    except KeyError as error:
        raise AudioFormatError(f"unknown audio format {audio_format!r}") from error


def extension(audio_format: str) -> str:
    """File extension of a stored format (``mp3`` for MP3, ``wav`` for PCM16)."""
    try:
        return _EXTENSIONS[audio_format]
    except KeyError as error:
        raise AudioFormatError(f"unknown audio format {audio_format!r}") from error


def pcm16_to_wav(
    pcm: bytes,
    *,
    sample_rate: int = PCM16_SAMPLE_RATE,
    channels: int = PCM16_CHANNELS,
) -> bytes:
    """Wrap raw little-endian PCM16 samples in a RIFF/WAVE container.

    This is the only "conversion" the backend performs: the provider returns
    ``pcm_s16le`` and we add the 44-byte header ADR-006 requires.  There is no
    resampling, mixing or encoding — an MP3 is stored exactly as received.
    """
    if not pcm:
        raise AudioFormatError("empty PCM payload")
    frame_size = PCM16_SAMPLE_WIDTH * channels
    if len(pcm) % frame_size:
        raise AudioFormatError(
            f"PCM payload of {len(pcm)} bytes is not a whole number of "
            f"{frame_size}-byte frames"
        )
    if sample_rate <= 0 or channels <= 0:
        raise AudioFormatError("sample rate and channel count must be positive")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(channels)
        writer.setsampwidth(PCM16_SAMPLE_WIDTH)
        writer.setframerate(sample_rate)
        writer.writeframes(pcm)
    return buffer.getvalue()


def wav_info(data: bytes) -> WavInfo:
    """Parse a WAV header; raise :class:`AudioFormatError` for anything else."""
    try:
        with wave.open(io.BytesIO(data), "rb") as reader:
            return WavInfo(
                channels=reader.getnchannels(),
                sample_rate=reader.getframerate(),
                sample_width=reader.getsampwidth(),
                frames=reader.getnframes(),
            )
    except (wave.Error, EOFError) as error:
        raise AudioFormatError(f"not a readable WAV payload: {error}") from error


def is_wav_pcm16_16k_mono(data: bytes) -> bool:
    """True when ``data`` is exactly the ADR-006 audit format."""
    try:
        info = wav_info(data)
    except AudioFormatError:
        return False
    return (
        info.channels == PCM16_CHANNELS
        and info.sample_rate == PCM16_SAMPLE_RATE
        and info.sample_width == PCM16_SAMPLE_WIDTH
        and info.frames > 0
    )


def looks_like_mp3(data: bytes) -> bool:
    """Sniff an MP3 stream (ID3 tag or an MPEG audio frame sync)."""
    if len(data) >= 3 and data[:3] == b"ID3":
        return True
    return len(data) >= 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0


def audio_kind(data: bytes) -> AudioKind:
    """Classify raw provider bytes without decoding them."""
    if not data:
        return "unknown"
    try:
        wav_info(data)
    except AudioFormatError:
        pass
    else:
        return "wav"
    if looks_like_mp3(data):
        return "mp3"
    if len(data) % PCM16_SAMPLE_WIDTH == 0:
        return "pcm16"
    return "unknown"


def pcm16_duration_ms(pcm: bytes, *, sample_rate: int = PCM16_SAMPLE_RATE) -> int:
    """Duration of raw PCM16 mono samples (telemetry/debug aid)."""
    if sample_rate <= 0:
        raise AudioFormatError("sample rate must be positive")
    return round(len(pcm) / PCM16_SAMPLE_WIDTH * 1000 / sample_rate)


__all__ = [
    "AudioFormat",
    "AudioFormatError",
    "AudioKind",
    "PCM16_CHANNELS",
    "PCM16_SAMPLE_RATE",
    "PCM16_SAMPLE_WIDTH",
    "WavInfo",
    "audio_kind",
    "content_type",
    "extension",
    "is_wav_pcm16_16k_mono",
    "looks_like_mp3",
    "pcm16_duration_ms",
    "pcm16_to_wav",
    "wav_info",
]

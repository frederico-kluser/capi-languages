"""Object storage of the learner's turn audio (ROADMAP T4.2, §3.9, ADR-006).

The audio of every turn is a WAV, PCM16, 16 kHz, mono, stored at the §3.9 key
``utterances/{user}/{session}/{utterance}.wav``.  This module is the only place
that touches the object store: the upload route writes, the worker reads, and
both go through :class:`UtteranceAudioStore`, so the two sides cannot drift.

The store is the T3.4 one (``app.ext.tts.cache``): the same MinIO/S3 client, the
same content-addressed metadata, the same local/memory backends chosen by
``EP_TTS_STORE``.  Reusing it is deliberate — a second S3 client would be a
second set of credentials and a second set of bugs — and the process-wide
instance (:func:`get_audio_store`) is what lets the test suite write in the route
and read in the worker without touching the network.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass

from app.ext.core.settings import ExtSettings
from app.ext.tts.cache import (
    TTSStorageError,
    TTSStore,
    build_store,
    utterance_key,
)
from app.ext.tts.formats import AudioFormatError, WavInfo, is_wav_pcm16_16k_mono, wav_info
from app.ext.verbatim.errors import (
    VerbatimAudioError,
    VerbatimAudioTooLargeError,
    VerbatimStorageError,
)

logger = logging.getLogger(__name__)

#: Hard cap of one turn's WAV (16 MiB ≈ 8.7 min of 16 kHz mono PCM16).  A turn is
#: bounded by ``EP_MAX_TURN_MS`` on the worker side; this is the abuse guard.
MAX_WAV_BYTES = 16 * 1024 * 1024

#: Prefix the ``audio_s3_uri`` column uses in production object stores.
S3_SCHEME = "s3://"


@dataclass(frozen=True, slots=True)
class StoredUtterance:
    """What was written for one turn: its object key, size and duration."""

    uri: str
    size_bytes: int
    duration_ms: int
    sample_rate: int
    channels: int


def validate_wav(data: bytes) -> WavInfo:
    """Reject anything that is not the ADR-006 audit format."""
    if not data:
        raise VerbatimAudioError("empty audio payload")
    if len(data) > MAX_WAV_BYTES:
        raise VerbatimAudioTooLargeError(
            f"audio payload is {len(data)} bytes; the limit is {MAX_WAV_BYTES} (T4.2)"
        )
    if not is_wav_pcm16_16k_mono(data):
        try:
            info = wav_info(data)
        except AudioFormatError:  # "not a readable WAV" is a rejection, not a crash
            info = None
        detail = (
            f"{info.channels} channel(s), {info.sample_rate} Hz, "
            f"{info.sample_width * 8}-bit"
            if info is not None
            else "not a readable WAV"
        )
        raise VerbatimAudioError(
            f"audio must be WAV PCM16 16 kHz mono (ADR-006, §3.9); got {detail}"
        )
    return wav_info(data)


def object_key(uri: str) -> str:
    """The object key of an ``audio_s3_uri`` (accepts ``s3://bucket/key`` too)."""
    text = str(uri or "").strip()
    if text.startswith(S3_SCHEME):
        remainder = text[len(S3_SCHEME) :]
        _, _, key = remainder.partition("/")
        return key
    return text.lstrip("/")


class UtteranceAudioStore:
    """WAV in, WAV out, over a :class:`~app.ext.tts.cache.TTSStore`."""

    def __init__(self, store: TTSStore, *, max_bytes: int = MAX_WAV_BYTES) -> None:
        self._store = store
        self.max_bytes = max_bytes

    @property
    def store(self) -> TTSStore:
        return self._store

    async def save_wav(
        self,
        *,
        user_id: int,
        session_id: str,
        utterance_id: str,
        wav: bytes,
    ) -> StoredUtterance:
        """Validate and write one turn; returns its key and header facts."""
        info = validate_wav(wav)
        if len(wav) > self.max_bytes:
            raise VerbatimAudioTooLargeError(
                f"audio payload is {len(wav)} bytes; the limit is {self.max_bytes} (T4.2)"
            )
        key = utterance_key(user_id, session_id, utterance_id)
        digest = hashlib.sha256(wav).hexdigest()
        try:
            await self._store.put(
                key,
                wav,
                cache_key=digest,
                content_type="audio/wav",
                metadata={
                    "ep-session-id": str(session_id),
                    "ep-utterance-id": str(utterance_id),
                    "ep-user-id": str(user_id),
                    "ep-sample-rate": str(info.sample_rate),
                    "ep-channels": str(info.channels),
                },
            )
        except TTSStorageError as error:
            raise VerbatimStorageError(f"could not store turn audio: {error}") from error
        logger.info(
            "stored turn audio %s (%d bytes, %d ms)", key, len(wav), info.duration_ms
        )
        return StoredUtterance(
            uri=key,
            size_bytes=len(wav),
            duration_ms=info.duration_ms,
            sample_rate=info.sample_rate,
            channels=info.channels,
        )

    async def load_wav(self, uri: str) -> bytes:
        """Read a stored turn; the worker's side of the contract."""
        key = object_key(uri)
        if not key:
            raise VerbatimStorageError("the utterance has no audio object key")
        try:
            return await self._store.get(key)
        except TTSStorageError as error:
            raise VerbatimStorageError(f"could not read turn audio {key!r}: {error}") from error

    async def signed_url(self, uri: str, *, ttl_s: int | None = None) -> str:
        """A presigned GET URL for the session report (T4.4)."""
        return await self._store.signed_url(object_key(uri), ttl_s=ttl_s)

    async def aclose(self) -> None:
        await self._store.aclose()


def build_audio_store(settings: ExtSettings | None = None) -> UtteranceAudioStore:
    """Build the configured store (MinIO in production, memory under tests)."""
    return UtteranceAudioStore(build_store(settings))


_audio_store: UtteranceAudioStore | None = None


def get_audio_store() -> UtteranceAudioStore:
    """Process-wide store: the route writes and the worker reads the same object."""
    global _audio_store
    if _audio_store is None:
        _audio_store = build_audio_store()
    return _audio_store


def set_audio_store(store: UtteranceAudioStore | TTSStore | None) -> None:
    """Override the process-wide store (tests and the worker entrypoint)."""
    global _audio_store
    if store is None:
        _audio_store = None
    elif isinstance(store, UtteranceAudioStore):
        _audio_store = store
    else:
        _audio_store = UtteranceAudioStore(store)


__all__ = [
    "MAX_WAV_BYTES",
    "S3_SCHEME",
    "StoredUtterance",
    "UtteranceAudioStore",
    "build_audio_store",
    "get_audio_store",
    "object_key",
    "set_audio_store",
    "validate_wav",
]

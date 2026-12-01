"""Reference TTS + audio cache (ROADMAP T3.4, §3.6, §3.9, ADR-006).

The package has four modules, each with one job:

* :mod:`app.ext.tts.providers` — Cartesia (``tts_reference``) and ElevenLabs
  (``tts_hvpt``) behind :class:`~app.ext.tts.providers.TTSAdapter`, selected from
  ``config/providers.yaml`` with the configured fallback chain;
* :mod:`app.ext.tts.cache` — content-addressed cache (``sha256(text, voice,
  speed, model)``) over ``cards/``, ``words/``, ``takes/`` and ``utterances/`` in
  MinIO/S3, with signed URLs from ``EP_SIGNED_URL_TTL_S``;
* :mod:`app.ext.tts.formats` — WAV PCM16/16 kHz/mono wrapping and MP3 sniffing
  (no local transcoding: provider bytes are stored verbatim);
* :mod:`app.ext.tts.service` — ``generate_card_audio`` / ``generate_hvpt_audio``,
  telemetry via :func:`app.ext.tts.service.record_usage` and the injection points
  used by the worker (T3.5) and the drills (T6.4).

Nothing here is imported by the HTTP routers: the TTS worker and the other
services call the module functions, and the keys never leave the server.
"""

from __future__ import annotations

from app.ext.tts.cache import (
    CACHE_KEY_METADATA,
    LocalTTSStore,
    MemoryTTSStore,
    S3TTSStore,
    StoredObject,
    TTSStorageError,
    TTSStore,
    build_store,
    cache_hit,
    cache_key,
    card_audio_key,
    draft_id,
    speed_label,
    take_key,
    utterance_key,
    word_audio_key,
)
from app.ext.tts.formats import (
    PCM16_CHANNELS,
    PCM16_SAMPLE_RATE,
    PCM16_SAMPLE_WIDTH,
    AudioFormat,
    AudioFormatError,
    WavInfo,
    audio_kind,
    content_type,
    extension,
    is_wav_pcm16_16k_mono,
    looks_like_mp3,
    pcm16_duration_ms,
    pcm16_to_wav,
    wav_info,
)
from app.ext.tts.providers import (
    CartesiaAdapter,
    ElevenLabsAdapter,
    FakeTTSAdapter,
    ProviderTarget,
    SynthCall,
    SynthesisResult,
    TTSAdapter,
    TTSAllProvidersFailed,
    TTSConfigurationError,
    TTSError,
    TTSProviderError,
    TTSProviderUnavailableError,
    Voice,
    build_adapters,
    char_price_usd_per_million,
    provider_chain,
    reference_speeds,
)
from app.ext.tts.service import (
    CARD_VARIANTS,
    WORD_REGISTER,
    AudioEntry,
    TTSService,
    UsageRecord,
    generate_card_audio,
    generate_hvpt_audio,
    get_service,
    memory_service,
    record_usage,
    set_service,
)

__all__ = [
    "CACHE_KEY_METADATA",
    "CARD_VARIANTS",
    "PCM16_CHANNELS",
    "PCM16_SAMPLE_RATE",
    "PCM16_SAMPLE_WIDTH",
    "WORD_REGISTER",
    "AudioEntry",
    "AudioFormat",
    "AudioFormatError",
    "CartesiaAdapter",
    "ElevenLabsAdapter",
    "FakeTTSAdapter",
    "LocalTTSStore",
    "MemoryTTSStore",
    "ProviderTarget",
    "S3TTSStore",
    "StoredObject",
    "SynthesisResult",
    "SynthCall",
    "TTSAdapter",
    "TTSAllProvidersFailed",
    "TTSConfigurationError",
    "TTSError",
    "TTSProviderError",
    "TTSProviderUnavailableError",
    "TTSStorageError",
    "TTSStore",
    "TTSService",
    "UsageRecord",
    "Voice",
    "WavInfo",
    "audio_kind",
    "build_adapters",
    "build_store",
    "cache_hit",
    "cache_key",
    "card_audio_key",
    "char_price_usd_per_million",
    "content_type",
    "draft_id",
    "extension",
    "generate_card_audio",
    "generate_hvpt_audio",
    "get_service",
    "is_wav_pcm16_16k_mono",
    "looks_like_mp3",
    "memory_service",
    "pcm16_duration_ms",
    "pcm16_to_wav",
    "provider_chain",
    "record_usage",
    "reference_speeds",
    "set_service",
    "speed_label",
    "take_key",
    "utterance_key",
    "wav_info",
    "word_audio_key",
]

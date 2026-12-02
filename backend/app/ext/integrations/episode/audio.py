"""Two-voice audio of the daily episode (ROADMAP §7 T7.4, §3.9, T3.4).

The episode is a dialogue, so it needs **two voices** and **marked pauses** to
repeat after.  The audio is assembled without adding a media dependency:

* every line is synthesised by the T3.4 service (profile ``tts_reference`` of
  ``config/providers.yaml``) as its own content-addressed clip under
  ``scripts/lines/{sha256}.mp3`` — a line seen before is a cache hit and costs
  nothing;
* the episode file is the concatenation of those MP3 clips with a run of silent
  MPEG-1 Layer III frames inserted after each line (``pause_after_ms`` of the
  script).  Both configured providers return 128 kbps / 44.1 kHz MP3
  (``providers.py`` pins that wire format), so one 417-byte silent frame per
  ~26.12 ms is a valid gap for any player; re-encoding would require ffmpeg,
  which is deliberately not a backend dependency;
* the joined file is stored once under ``episodes/{user}/{day}/episode.mp3``
  with a content identity over the whole script, so a second run of the same
  day returns the same signed URL and calls no provider.

The player may either play the single MP3 (the pauses are inside it) or the
individual line clips: the payload carries both, with the signed URLs minted on
read (``EP_SIGNED_URL_TTL_S``) so a stored manifest never contains an expired
URL.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

from app.ext.integrations.episode.config import EpisodeConfig
from app.ext.integrations.episode.contracts import (
    EpisodeScript,
    ScriptContext,
    estimate_seconds,
)
from app.ext.integrations.episode.errors import EpisodeAudioError, EpisodeStorageError
from app.ext.tts.providers import TTSAllProvidersFailed, TTSError
from app.ext.tts.service import TTSService, get_service

#: MPEG-1 Layer III frame of 128 kbps / 44.1 kHz: 144 * 128000 / 44100 = 417.
MP3_FRAME_BYTES = 417

#: Duration of one MPEG-1 Layer III frame at 44.1 kHz (1152 samples).
MP3_FRAME_MS = 1152 / 44_100 * 1000

#: Header of that frame (MPEG-1, Layer III, no CRC, 128 kbps, 44.1 kHz, joint
#: stereo).  Zeroed main data is decoded as silence by the standard decoders.
SILENT_FRAME = b"\xff\xfb\x90\x64" + b"\x00" * (MP3_FRAME_BYTES - 4)

#: MIME type of the assembled episode.
EPISODE_CONTENT_TYPE = "audio/mpeg"

#: MIME type of the stored manifest.
MANIFEST_CONTENT_TYPE = "application/json"

#: Fixed speed of the episode lines: the reference pace of the T3.4 profile.
EPISODE_SPEED = 1.0


@dataclass(frozen=True, slots=True)
class LineAudio:
    """One dialogue line as stored: text, pause after it and its clip."""

    index: int
    speaker: str
    text: str
    pause_after_ms: int
    cards: tuple[str, ...]
    chunk: bool
    voice: str
    accent: str
    key: str
    url: str
    bytes: int

    def as_json(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "speaker": self.speaker,
            "text": self.text,
            "pause_after_ms": self.pause_after_ms,
            "cards": list(self.cards),
            "chunk": self.chunk,
            "voice": self.voice,
            "accent": self.accent,
            "key": self.key,
            "audio_url": self.url,
            "bytes": self.bytes,
        }


@dataclass(frozen=True, slots=True)
class AudioBundle:
    """The assembled episode plus the counters the manifest stores."""

    lines: tuple[LineAudio, ...]
    voices: tuple[dict[str, str], ...]
    provider: str
    model: str
    episode_key: str
    episode_url: str
    episode_bytes: int
    episode_cache_key: str
    duration_estimate_s: float
    generated: int
    cache_hits: int
    characters: int
    generated_characters: int
    cost_usd: float
    latency_ms: int

    def as_manifest_audio(self) -> dict[str, Any]:
        return {
            "key": self.episode_key,
            "content_type": EPISODE_CONTENT_TYPE,
            "bytes": self.episode_bytes,
            "cache_key": self.episode_cache_key,
            "duration_estimate_s": self.duration_estimate_s,
            "voices": [dict(voice) for voice in self.voices],
            "provider": self.provider,
            "model": self.model,
        }


def episode_audio_key(user_id: int, day: date) -> str:
    """Object key of the joined MP3 (``episodes/...`` layout of T7.4)."""
    return f"episodes/{int(user_id)}/{day.isoformat()}/episode.mp3"


def episode_manifest_key(user_id: int, day: date) -> str:
    """Object key of the stored manifest of one learner/day."""
    return f"episodes/{int(user_id)}/{day.isoformat()}/episode.json"


def silent_mp3(pause_ms: int) -> bytes:
    """A silent MP3 run of about ``pause_ms`` milliseconds."""
    if pause_ms <= 0:
        return b""
    frames = max(1, math.ceil(pause_ms / MP3_FRAME_MS))
    return SILENT_FRAME * frames


def silent_mp3_duration_ms(pause_ms: int) -> float:
    """Duration of the silence :func:`silent_mp3` produces (frame-quantised)."""
    if pause_ms <= 0:
        return 0.0
    frames = max(1, math.ceil(pause_ms / MP3_FRAME_MS))
    return round(frames * MP3_FRAME_MS, 3)


async def synthesize_episode(
    script: EpisodeScript,
    context: ScriptContext,
    config: EpisodeConfig,
    *,
    day: date,
    service: TTSService | None = None,
) -> AudioBundle:
    """Synthesise every line with two voices and join them into one MP3."""
    tts = service if service is not None else get_service()
    payload = [
        {
            "text": segment.text,
            "voice_index": 0 if segment.speaker == "A" else 1,
            "speed": EPISODE_SPEED,
        }
        for segment in script.segments
    ]
    try:
        result = await tts.synthesize_lines(
            payload,
            profile=config.tts_profile,
            voices_required=config.voices,
        )
    except TTSAllProvidersFailed as error:
        raise EpisodeAudioError(
            f"every TTS provider failed for profile {config.tts_profile!r}: {error}"
        ) from error
    except TTSError as error:
        raise EpisodeAudioError(f"could not synthesise the episode lines: {error}") from error

    entries = list(result["entries"])
    if len(entries) != len(script.segments):
        raise EpisodeAudioError(
            f"the TTS service returned {len(entries)} clips for {len(script.segments)} lines"
        )
    lines: list[LineAudio] = []
    for segment, entry in zip(script.segments, entries, strict=True):
        lines.append(
            LineAudio(
                index=len(lines),
                speaker=segment.speaker,
                text=segment.text,
                pause_after_ms=segment.pause_after_ms,
                cards=tuple(segment.cards),
                chunk=segment.chunk,
                voice=str(entry["voice"]),
                accent=str(entry.get("accent", "")),
                key=str(entry["key"]),
                url=str(entry["url"]),
                bytes=int(entry.get("bytes", 0)),
            )
        )
    identity = _bundle_identity(lines, result)
    joined = await _assemble(tts, lines)
    key = episode_audio_key(context.user_id, day)
    try:
        stored = await tts.load_bytes(key)
    except Exception:  # noqa: BLE001 - the store reports a missing object its own way
        stored = b""
    if stored != joined:
        try:
            await tts.store_bytes(
                key,
                joined,
                cache_key=identity,
                content_type=EPISODE_CONTENT_TYPE,
                metadata={
                    "ep-kind": "episode",
                    "ep-user": str(context.user_id),
                    "ep-day": day.isoformat(),
                },
            )
        except Exception as error:  # noqa: BLE001 - storage backends raise anything
            raise EpisodeStorageError(
                f"could not store the episode audio {key!r}: {error}"
            ) from error
    url = await tts.signed_url_for(key)
    return AudioBundle(
        lines=tuple(lines),
        voices=tuple(dict(voice) for voice in result["voices"]),
        provider=str(result["provider"]),
        model=str(result["model"]),
        episode_key=key,
        episode_url=url,
        episode_bytes=len(joined),
        episode_cache_key=identity,
        duration_estimate_s=estimate_seconds(script),
        generated=int(result["generated"]),
        cache_hits=int(result["cache_hits"]),
        characters=int(result["characters"]),
        generated_characters=int(result["generated_characters"]),
        cost_usd=float(result["cost_usd"]),
        latency_ms=int(result["latency_ms"]),
    )


async def _assemble(tts: TTSService, lines: list[LineAudio]) -> bytes:
    """Concatenate the line clips with the script's silent pauses."""
    chunks: list[bytes] = []
    for line in lines:
        try:
            chunks.append(await tts.load_bytes(line.key))
        except Exception as error:  # noqa: BLE001 - storage backends raise anything
            raise EpisodeStorageError(
                f"the clip of line {line.index} is missing from the store: {error}"
            ) from error
        chunks.append(silent_mp3(line.pause_after_ms))
    if not chunks:
        raise EpisodeAudioError("the script has no lines to assemble")
    return b"".join(chunks)


def _bundle_identity(lines: list[LineAudio], result: Mapping[str, Any]) -> str:
    """Content identity of the joined file (clips, pauses and voices)."""
    payload = {
        "provider": result.get("provider"),
        "model": result.get("model"),
        "lines": [
            {"key": line.key, "voice": line.voice, "pause": line.pause_after_ms} for line in lines
        ],
    }
    body = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


async def store_manifest(
    manifest: Mapping[str, Any],
    *,
    user_id: int,
    day: date,
    service: TTSService | None = None,
) -> None:
    """Persist the manifest next to the audio (overwrites the same learner/day)."""
    tts = service if service is not None else get_service()
    body = json.dumps(dict(manifest), sort_keys=True, ensure_ascii=False).encode("utf-8")
    key = episode_manifest_key(user_id, day)
    try:
        await tts.store_bytes(
            key,
            body,
            cache_key=hashlib.sha256(body).hexdigest(),
            content_type=MANIFEST_CONTENT_TYPE,
            metadata={"ep-kind": "episode-manifest", "ep-day": day.isoformat()},
        )
    except Exception as error:  # noqa: BLE001 - storage backends raise anything
        raise EpisodeStorageError(
            f"could not store the episode manifest {key!r}: {error}"
        ) from error


async def load_manifest(
    user_id: int,
    day: date,
    *,
    service: TTSService | None = None,
) -> dict[str, Any] | None:
    """Read the stored manifest, or ``None`` when the day was never generated."""
    tts = service if service is not None else get_service()
    key = episode_manifest_key(user_id, day)
    try:
        body = await tts.load_bytes(key)
    except Exception:  # noqa: BLE001 - a missing object is not an error here
        return None
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


__all__ = [
    "EPISODE_CONTENT_TYPE",
    "EPISODE_SPEED",
    "MANIFEST_CONTENT_TYPE",
    "MP3_FRAME_BYTES",
    "MP3_FRAME_MS",
    "SILENT_FRAME",
    "AudioBundle",
    "LineAudio",
    "episode_audio_key",
    "episode_manifest_key",
    "load_manifest",
    "silent_mp3",
    "silent_mp3_duration_ms",
    "store_manifest",
    "synthesize_episode",
]

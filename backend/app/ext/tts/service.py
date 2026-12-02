"""Reference TTS orchestration and audio cache (ROADMAP T3.4).

Public surface — used by the ``tts`` worker (step 10 of §3.4), by the
synthesizer of T3.5 and by the drills of T6.4:

* :func:`generate_card_audio` — every clip a spoken card needs: the target
  sentence plus its three registers, each at 0.75x / 1.0x / 1.15x (the speeds come
  from ``config/providers.yaml``, profile ``tts_reference``), in MP3 and, when
  asked, in WAV (16 kHz mono PCM16, ADR-006);
* :func:`generate_hvpt_audio` — at least four voices with different accents for
  the HVPT drills (profile ``tts_hvpt``); this list is what
  ``ep.words.audio_json`` stores.
* :meth:`TTSService.synthesize_lines` — arbitrary script lines read by N voices
  for the daily episode (ROADMAP T7.4).  The lines are *not* card texts, so they
  are cached under the content-addressed ``scripts/lines/`` layout: rebuilding an
  episode (or a script that repeats a sentence) never pays for the same clip
  twice.

Every clip is returned as ``{"voice", "accent", "speed", "url", "format",
"bytes", "key", "register"}`` (``register`` is ``"word"`` for HVPT clips).
``ep.spoken_cards.reference_audio_url`` receives
``result["reference_audio_url"]`` — the signed URL of the target sentence at 1.0x.
The remaining clips are derived from the card id through the §3.9 layout, so
calling :func:`generate_card_audio` again re-signs every URL at zero cost: a
cache hit never calls a paid provider (T3.4 acceptance criterion).

Cost and latency go to ``ep.provider_usage`` through
``app.ext.telemetry.usage.record_usage`` (T2.3).  That module does not exist in
this checkout yet, so :func:`record_usage` imports it lazily and — when it is
missing or fails — writes the row itself.  Audio generation never fails because
telemetry is down (§7.2 preamble, rule 6).
"""

from __future__ import annotations

import asyncio
import importlib
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, TypedDict

from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core.settings import ExtSettings, get_settings
from app.ext.db.models import ProviderUsage
from app.ext.db.session import session_scope
from app.ext.tts.cache import (
    MemoryTTSStore,
    TTSStore,
    build_store,
    cache_key,
    card_audio_key,
    draft_id,
    line_audio_key,
    word_audio_key,
)
from app.ext.tts.formats import AudioFormat, content_type, pcm16_to_wav
from app.ext.tts.providers import (
    FakeTTSAdapter,
    ProviderTarget,
    SynthesisResult,
    TTSAdapter,
    TTSAllProvidersFailed,
    TTSConfigurationError,
    TTSEngineUnavailable,
    TTSError,
    TTSProviderError,
    Voice,
    build_adapters,
    char_price_usd_per_million,
    pinned_voices,
    profile_params,
    provider_chain,
    reference_speeds,
)

logger = logging.getLogger("app.ext.tts")

#: ``variant`` -> column of ``ep.spoken_cards`` that holds its text (§3.5).
CARD_VARIANTS: tuple[tuple[str, str], ...] = (
    ("target", "target_sentence"),
    ("casual", "register_casual"),
    ("native", "register_native"),
    ("formal", "register_formal"),
)

#: ``register`` of a word-bank clip (``ep.words.audio_json``).
WORD_REGISTER = "word"

#: ``register`` of an arbitrary dialogue line (daily episode, ROADMAP T7.4).
LINE_REGISTER = "line"

#: Provider calls in flight per card/term; keeps latency low without hammering.
MAX_PARALLEL_SYNTHESIS = 4


class AudioEntry(TypedDict):
    """One generated (or cached) clip: the shape the API and the JSONB columns use."""

    voice: str
    accent: str
    speed: float
    url: str
    format: str
    bytes: int
    key: str
    register: str


@dataclass(frozen=True, slots=True)
class UsageRecord:
    """One paid provider call, in ``ep.provider_usage`` terms (§3.5)."""

    provider: str
    model: str
    profile: str
    unit: str
    qty: float
    cost_usd: float
    latency_ms: int | None = None
    session_id: str | None = None
    meta: Mapping[str, Any] = field(default_factory=dict)

    def fields(self) -> dict[str, Any]:
        """Keyword arguments shared with the T2.3 recorder and the direct insert."""
        return {
            "provider": self.provider,
            "model": self.model,
            "profile": self.profile,
            "unit": self.unit,
            "qty": float(self.qty),
            "cost_usd": float(self.cost_usd),
            "latency_ms": self.latency_ms,
            "session_id": self.session_id,
            "meta": dict(self.meta),
        }


#: How the service reports a paid call (T2.3 will install its own recorder here).
UsageSink = Callable[[UsageRecord], Awaitable[None]]


def _telemetry_recorder() -> Callable[..., Awaitable[None]] | None:
    """``app.ext.telemetry.usage.record_usage`` when T2.3 has landed."""
    try:
        module = importlib.import_module("app.ext.telemetry.usage")
    except ImportError:
        return None
    recorder = getattr(module, "record_usage", None)
    return recorder if callable(recorder) else None


async def record_usage(record: UsageRecord, *, session: AsyncSession | None = None) -> None:
    """Record one paid provider call in ``ep.provider_usage`` (T2.3 seam).

    Delegates to :mod:`app.ext.telemetry.usage` when that module exists and
    otherwise inserts the row itself.  ``session`` is the injection point for
    tests (the worker and the API forget it and open their own scope).
    """
    recorder = _telemetry_recorder()
    if recorder is not None:
        try:
            await recorder(**record.fields(), session=session)
            return
        except TypeError as error:
            logger.warning("T2.3 recorder has an incompatible signature (%s)", error)
        except Exception:  # noqa: BLE001 - telemetry never breaks the caller
            logger.warning("T2.3 recorder failed; writing the usage row directly", exc_info=True)
    await _insert_usage(record, session=session)


async def _insert_usage(record: UsageRecord, *, session: AsyncSession | None = None) -> None:
    """Insert the ``ep.provider_usage`` row (``ep`` schema, UTC timestamp)."""
    if session is not None:
        session.add(_usage_row(record))
        await session.flush()
        return
    async with session_scope() as db_session:
        db_session.add(_usage_row(record))


def _usage_row(record: UsageRecord) -> ProviderUsage:
    return ProviderUsage(
        provider=record.provider,
        model=record.model,
        profile=record.profile,
        unit=record.unit,
        qty=Decimal(str(round(record.qty, 6))),
        cost_usd=Decimal(str(round(record.cost_usd, 9))),
        latency_ms=record.latency_ms,
        session_id=_session_uuid(record.session_id),
        meta=dict(record.meta),
    )


def _session_uuid(value: str | None) -> uuid.UUID | None:
    """Coerce an optional ``session_id`` to the UUID the column expects."""
    if not value:
        return None
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError) as error:
        raise TTSConfigurationError(f"session_id must be a UUID, got {value!r}") from error


@dataclass(frozen=True, slots=True)
class CardScript:
    """The texts of one spoken card, normalised from a row or an API payload."""

    card_id: str | None
    user_id: int | None
    target_sentence: str
    registers: tuple[tuple[str, str], ...]

    @property
    def key_segment(self) -> str:
        """``{card}`` of the §3.9 layout (draft id before the card is persisted)."""
        return self.card_id or draft_id(self.target_sentence)


@dataclass(frozen=True, slots=True)
class ScriptLine:
    """One line of a dialogue script (ROADMAP T7.4 daily episode)."""

    index: int
    text: str
    voice_index: int = 0
    speed: float = 1.0


@dataclass(frozen=True, slots=True)
class _Job:
    """One clip to produce: a variant, a speed and a container."""

    index: int
    variant: str
    text: str
    speed: float
    fmt: AudioFormat
    key: str

    def identity(self, voice: str, model: str, provider: str) -> str:
        return cache_key(self.text, voice, self.speed, model, provider=provider)


@dataclass(slots=True)
class _Stats:
    """Counters for one generation call (fed into the returned dict)."""

    generated: int = 0
    cache_hits: int = 0
    cost_usd: float = 0.0
    records: list[UsageRecord] = field(default_factory=list)


class TTSService:
    """Generate and cache reference/HVPT audio for one store and one adapter set.

    ``adapters`` maps a provider name to its adapter (``cartesia``,
    ``elevenlabs``); ``store`` is any :class:`~app.ext.tts.cache.TTSStore`
    (MinIO in production, memory/local in tests).  Both are injected so the suite
    never reaches a paid provider or MinIO.
    """

    def __init__(
        self,
        *,
        adapters: Mapping[str, TTSAdapter] | None = None,
        store: TTSStore | None = None,
        settings: ExtSettings | None = None,
        usage_sink: UsageSink | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._adapters: dict[str, TTSAdapter] = (
            dict(adapters) if adapters is not None else build_adapters()
        )
        self._store: TTSStore = store if store is not None else build_store(self._settings)
        self._usage_sink = usage_sink
        self._voice_cache: dict[tuple[str, str, int | None], list[Voice]] = {}

    # -- lifecycle ---------------------------------------------------------
    async def aclose(self) -> None:
        for adapter in self._adapters.values():
            await adapter.aclose()
        await self._store.aclose()

    # -- provider/voice resolution ----------------------------------------
    def _adapter(self, provider: str) -> TTSAdapter | None:
        return self._adapters.get(provider)

    @staticmethod
    def _chain_skip(target: ProviderTarget, profile: str) -> TTSError | None:
        """Why a chain entry cannot answer in this release (``None`` when it can).

        The profile may point at the Realtime TTS engine of the deprecation
        window; this release does not implement that API, so the entry fails with
        :class:`TTSEngineUnavailable` instead of reaching the wrong endpoint.
        """
        if target.api and target.api not in {"speech", "audio/speech"}:
            return TTSEngineUnavailable(profile, target)
        return None

    def _require_adapter(self, provider: str) -> TTSAdapter:
        adapter = self._adapter(provider)
        if adapter is None:
            raise TTSConfigurationError(
                f"no TTS adapter for provider {provider!r}; configured: {sorted(self._adapters)}"
            )
        return adapter

    async def _voices(
        self, adapter: TTSAdapter, *, profile: str, minimum: int | None = None
    ) -> list[Voice]:
        cached = self._voice_cache.get((adapter.name, profile, minimum))
        if cached is not None:
            return cached
        configured = pinned_voices(profile)
        if configured:
            voices = configured
        else:
            params = profile_params(profile)
            accents = [str(accent).lower() for accent in (params.get("accents") or [])]
            required = int(params.get("min_voices") or 1)
            if minimum is not None:
                required = max(required, int(minimum))
            voices = await adapter.voices(accents=accents, minimum=required)
        self._voice_cache[(adapter.name, profile, minimum)] = list(voices)
        return self._voice_cache[(adapter.name, profile, minimum)]

    async def _reference_voice(self, adapter: TTSAdapter, *, profile: str) -> Voice:
        """The single voice that reads a card (optionally pinned by config)."""
        voices = await self._voices(adapter, profile=profile)
        preferred = str(profile_params(profile).get("accent") or "").lower()
        if preferred:
            for voice in voices:
                if voice.accent == preferred:
                    return voice
        if not voices:
            raise TTSConfigurationError(
                f"provider {adapter.name!r} returned no voices for profile {profile!r}"
            )
        return voices[0]

    # -- synthesis with the configured fallback chain ----------------------
    async def _synthesize(
        self, text: str, *, profile: str, speed: float, fmt: AudioFormat
    ) -> tuple[SynthesisResult, ProviderTarget, Voice]:
        """Try the profile chain in order (``provider``, then every ``alt``)."""
        failures: list[Exception] = []
        for target in provider_chain(profile):
            skipped = self._chain_skip(target, profile)
            if skipped is not None:
                failures.append(skipped)
                continue
            adapter = self._adapter(target.provider)
            if adapter is None:
                failures.append(
                    TTSConfigurationError(f"no adapter for provider {target.provider!r}")
                )
                continue
            if not adapter.supports_speed(speed):
                failures.append(
                    TTSConfigurationError(f"{target.provider} cannot render {speed:g}x")
                )
                continue
            try:
                voice = await self._reference_voice(adapter, profile=profile)
                result = await adapter.synthesize(
                    text, voice=voice.id, speed=speed, model=target.model, fmt=fmt
                )
            except (TTSProviderError, TTSConfigurationError) as error:
                logger.warning("TTS provider %s failed: %s", target.provider, error)
                failures.append(error)
                continue
            return result, target, voice
        raise TTSAllProvidersFailed(profile, failures)

    # -- cache/store helpers ----------------------------------------------
    async def _signed_url(self, key: str) -> str:
        return await self._store.signed_url(key, ttl_s=self._settings.EP_SIGNED_URL_TTL_S)

    # -- public store helpers (episode assembly, T7.4) ---------------------
    async def signed_url_for(self, key: str) -> str:
        """Signed URL of an object of this service's store (T3.4 layout rules)."""
        return await self._signed_url(key)

    async def load_bytes(self, key: str) -> bytes:
        """Read one stored clip (the daily episode concatenates them, T7.4)."""
        return await self._store.get(key)

    async def store_bytes(
        self,
        key: str,
        data: bytes,
        *,
        cache_key: str,
        content_type: str,
        metadata: Mapping[str, str] | None = None,
    ) -> None:
        """Store an assembled artifact in the same bucket with its identity."""
        await self._store.put(
            key, data, cache_key=cache_key, content_type=content_type, metadata=metadata
        )

    def _entry(
        self,
        job: _Job,
        *,
        voice: Voice,
        url: str,
        size: int,
        register: str,
    ) -> AudioEntry:
        return AudioEntry(
            voice=voice.id,
            accent=voice.accent,
            speed=job.speed,
            url=url,
            format="wav" if job.fmt == "pcm16" else "mp3",
            bytes=size,
            key=job.key,
            register=register,
        )

    async def _cached(
        self,
        job: _Job,
        *,
        voice: Voice,
        target: ProviderTarget,
        register: str,
        stats: _Stats,
    ) -> AudioEntry | None:
        """Return the cached clip, or ``None`` when it must be generated."""
        stored = await self._store.head(job.key)
        if stored is None or stored.cache_key != job.identity(
            voice.id, target.model, target.provider
        ):
            return None
        stats.cache_hits += 1
        url = await self._signed_url(job.key)
        return self._entry(job, voice=voice, url=url, size=stored.size, register=register)

    async def _store_clip(
        self,
        job: _Job,
        *,
        result: SynthesisResult,
        voice: Voice,
        target: ProviderTarget,
        profile: str,
        register: str,
        stats: _Stats,
    ) -> AudioEntry:
        """Wrap PCM in WAV when needed, store the object and record the cost."""
        payload = pcm16_to_wav(result.audio) if job.fmt == "pcm16" else result.audio
        audio_format = "wav" if job.fmt == "pcm16" else "mp3"
        identity = job.identity(voice.id, target.model, target.provider)
        await self._store.put(
            job.key,
            payload,
            cache_key=identity,
            content_type=content_type(audio_format),
            metadata={
                "ep-voice": voice.id,
                "ep-model": target.model,
                "ep-speed": f"{job.speed:g}",
                "ep-format": audio_format,
                "ep-register": register,
            },
        )
        url = await self._signed_url(job.key)
        cost = self._record(
            result,
            target=target,
            profile=profile,
            job=job,
            register=register,
            identity=identity,
            stats=stats,
        )
        stats.generated += 1
        stats.cost_usd += cost
        return self._entry(job, voice=voice, url=url, size=len(payload), register=register)

    def _record(
        self,
        result: SynthesisResult,
        *,
        target: ProviderTarget,
        profile: str,
        job: _Job,
        register: str,
        identity: str,
        stats: _Stats,
    ) -> float:
        """Queue the cost/latency row for the telemetry seam; return the cost."""
        cost = result.characters / 1_000_000.0 * char_price_usd_per_million(profile)
        stats.records.append(
            UsageRecord(
                provider=target.provider,
                model=target.model,
                profile=profile,
                unit="characters",
                qty=float(result.characters),
                cost_usd=cost,
                latency_ms=result.latency_ms,
                meta={
                    "voice": result.voice,
                    "speed": round(job.speed, 4),
                    "format": job.fmt,
                    "register": register,
                    "cache_key": identity,
                    "key": job.key,
                    "characters": result.characters,
                },
            )
        )
        return cost

    async def _flush_usage(self, stats: _Stats) -> None:
        """Write the queued rows one at a time, after the audio is safe.

        Serialising this pass keeps a caller-supplied session (tests, workers)
        out of a concurrent flush and keeps the rows in generation order.
        """
        sink = self._usage_sink or record_usage
        for record in stats.records:
            try:
                await sink(record)
            except Exception:  # noqa: BLE001 - a telemetry fault must not lose the audio
                logger.warning("could not record TTS usage for %s", record.meta.get("key"))
        stats.records.clear()

    # -- card audio -------------------------------------------------------
    async def generate_card_audio(
        self,
        card: Mapping[str, Any] | object,
        *,
        include_wav: bool = False,
        profile: str = "tts_reference",
    ) -> dict[str, Any]:
        """Target sentence + three registers x configured speeds, in MP3 (+WAV).

        Returns the dict the ``tts`` worker persists: ``reference_audio_url`` goes
        to ``ep.spoken_cards.reference_audio_url`` and ``audio``/``wav`` carry the
        clip list.  Existing clips are reused (content-addressed) and only
        re-signed, so a second call costs nothing.
        """
        script = _card_script(card)
        started = time.perf_counter()
        speeds = reference_speeds(profile)
        chain = provider_chain(profile)
        primary = chain[0]
        primary_adapter = self._require_adapter(primary.provider)
        primary_voice = await self._reference_voice(primary_adapter, profile=profile)
        formats: tuple[AudioFormat, ...] = ("mp3", "pcm16") if include_wav else ("mp3",)
        jobs: list[_Job] = []
        for variant, text in script.registers:
            for speed in speeds:
                for fmt in formats:
                    jobs.append(
                        _Job(
                            index=len(jobs),
                            variant=variant,
                            text=text,
                            speed=speed,
                            fmt=fmt,
                            key=card_audio_key(script.key_segment, variant, speed, fmt),
                        )
                    )
        stats = _Stats()
        generated: dict[int, AudioEntry] = {}
        pending: list[_Job] = []
        for job in jobs:
            hit = await self._cached(
                job, voice=primary_voice, target=primary, register=job.variant, stats=stats
            )
            if hit is None:
                pending.append(job)
            else:
                generated[job.index] = hit

        pinned = primary
        pinned_voice = primary_voice
        if pending:
            first = next((job for job in pending if job.fmt == "mp3"), None)
            if first is not None:
                # Pin the provider for the whole card: the first missing clip goes
                # through the configured chain, the rest reuse the voice that
                # answered so a card is never read by two providers.
                result, pinned, pinned_voice = await self._synthesize(
                    first.text, profile=profile, speed=first.speed, fmt=first.fmt
                )
                generated[first.index] = await self._store_clip(
                    first,
                    result=result,
                    voice=pinned_voice,
                    target=pinned,
                    profile=profile,
                    register=first.variant,
                    stats=stats,
                )
                pending = [job for job in pending if job.index != first.index]
            else:
                # Only WAV clips are missing: stay on the primary voice instead of
                # walking the chain, so the audit file matches the MP3 reference.
                first = pending[0]
                result = await primary_adapter.synthesize(
                    first.text,
                    voice=primary_voice.id,
                    speed=first.speed,
                    model=primary.model,
                    fmt=first.fmt,
                )
                generated[first.index] = await self._store_clip(
                    first,
                    result=result,
                    voice=primary_voice,
                    target=primary,
                    profile=profile,
                    register=first.variant,
                    stats=stats,
                )
                pending = pending[1:]
            adapter = self._require_adapter(pinned.provider)
            semaphore = asyncio.Semaphore(MAX_PARALLEL_SYNTHESIS)
            # The pre-pass already proved these clips missing under the primary
            # identity; only a fallback provider changes voice/model (and so the
            # content identity), which is when a re-check can still be a hit.
            recheck = pinned != primary or pinned_voice.id != primary_voice.id

            async def run(job: _Job) -> AudioEntry:
                async with semaphore:
                    if recheck:
                        hit = await self._cached(
                            job,
                            voice=pinned_voice,
                            target=pinned,
                            register=job.variant,
                            stats=stats,
                        )
                        if hit is not None:
                            return hit
                    result = await adapter.synthesize(
                        job.text,
                        voice=pinned_voice.id,
                        speed=job.speed,
                        model=pinned.model,
                        fmt=job.fmt,
                    )
                    return await self._store_clip(
                        job,
                        result=result,
                        voice=pinned_voice,
                        target=pinned,
                        profile=profile,
                        register=job.variant,
                        stats=stats,
                    )

            done = await asyncio.gather(*(run(job) for job in pending))
            for job, entry in zip(pending, done, strict=True):
                generated[job.index] = entry

        await self._flush_usage(stats)
        clips = [generated[job.index] for job in jobs]
        mp3 = [entry for job, entry in zip(jobs, clips, strict=True) if job.fmt == "mp3"]
        wav = [entry for job, entry in zip(jobs, clips, strict=True) if job.fmt == "pcm16"]
        reference_speed = min(speeds, key=lambda value: abs(value - 1.0))
        reference_url = next(
            entry["url"]
            for job, entry in zip(jobs, clips, strict=True)
            if job.fmt == "mp3" and job.variant == "target" and job.speed == reference_speed
        )
        return {
            "card_id": script.card_id,
            "user_id": script.user_id,
            "target_sentence": script.target_sentence,
            "reference_audio_url": reference_url,
            "audio": mp3,
            "wav": wav,
            "generated": stats.generated,
            "cache_hits": stats.cache_hits,
            "cost_usd": round(stats.cost_usd, 9),
            "latency_ms": round((time.perf_counter() - started) * 1000),
            "provider": pinned.provider,
            "model": pinned.model,
        }

    # -- dialogue script lines (ROADMAP T7.4) ------------------------------
    async def synthesize_lines(
        self,
        lines: Sequence[Mapping[str, Any] | object],
        *,
        profile: str = "tts_reference",
        voices_required: int = 2,
    ) -> dict[str, Any]:
        """Read arbitrary script lines with up to ``voices_required`` voices.

        Each line is ``{"text", "voice_index", "speed"}``.  The voice is the
        ``voice_index``-th voice of the profile (clamped to the voices the
        provider offers), the provider is pinned for the whole script — a
        dialogue never changes timbre mid-conversation — and every clip is cached
        under :func:`app.ext.tts.cache.line_audio_key`, so re-synthesising a
        script only pays for the lines whose text/voice/speed changed.

        Returns the clips in input order plus the counters the caller persists
        (``generated``, ``cache_hits``, ``cost_usd``, ``provider``, ``model``,
        ``voices``).  Raises :class:`TTSAllProvidersFailed` when every provider
        of the chain fails (the episode job must not store a silent script).
        """
        script = tuple(_script_line(line, position) for position, line in enumerate(lines))
        needed = max(1, int(voices_required))
        if not script:
            return {
                "entries": [],
                "voices": [],
                "generated": 0,
                "cache_hits": 0,
                "characters": 0,
                "generated_characters": 0,
                "cost_usd": 0.0,
                "latency_ms": 0,
                "provider": "",
                "model": "",
            }
        started = time.perf_counter()
        failures: list[Exception] = []
        for target in provider_chain(profile):
            skipped = self._chain_skip(target, profile)
            if skipped is not None:
                failures.append(skipped)
                continue
            adapter = self._adapter(target.provider)
            if adapter is None:
                failures.append(
                    TTSConfigurationError(f"no adapter for provider {target.provider!r}")
                )
                continue
            try:
                available = await self._voices(adapter, profile=profile, minimum=needed)
            except TTSError as error:
                failures.append(error)
                continue
            if len(available) < min(needed, 2):
                failures.append(
                    TTSConfigurationError(
                        f"provider {target.provider!r} offered {len(available)} voices; "
                        f"the dialogue needs {min(needed, 2)}"
                    )
                )
                continue
            picked = list(available[:needed])
            try:
                clips = await self._line_clips(
                    script,
                    voices=picked,
                    target=target,
                    adapter=adapter,
                    profile=profile,
                )
            except TTSProviderError as error:
                logger.warning(
                    "TTS provider %s failed mid-script; trying the next of %r: %s",
                    target.provider,
                    profile,
                    error,
                )
                failures.append(error)
                continue
            return {
                "entries": clips["entries"],
                "voices": [
                    {"id": voice.id, "accent": voice.accent, "label": voice.label}
                    for voice in picked
                ],
                "generated": clips["generated"],
                "cache_hits": clips["cache_hits"],
                "characters": clips["characters"],
                "generated_characters": clips["generated_characters"],
                "cost_usd": clips["cost_usd"],
                "latency_ms": round((time.perf_counter() - started) * 1000),
                "provider": target.provider,
                "model": target.model,
            }
        raise TTSAllProvidersFailed(profile, failures)

    async def _line_clips(
        self,
        script: Sequence[ScriptLine],
        *,
        voices: Sequence[Voice],
        target: ProviderTarget,
        adapter: TTSAdapter,
        profile: str,
    ) -> dict[str, Any]:
        """One content-addressed clip per line, all from the same provider."""
        stats = _Stats()
        entries: dict[int, AudioEntry] = {}
        pending: list[tuple[ScriptLine, Voice, _Job]] = []
        for line in script:
            voice = voices[min(max(line.voice_index, 0), len(voices) - 1)]
            identity = cache_key(
                line.text, voice.id, line.speed, target.model, provider=target.provider
            )
            job = _Job(
                index=line.index,
                variant=LINE_REGISTER,
                text=line.text,
                speed=line.speed,
                fmt="mp3",
                key=line_audio_key(identity),
            )
            hit = await self._cached(
                job, voice=voice, target=target, register=LINE_REGISTER, stats=stats
            )
            if hit is None:
                pending.append((line, voice, job))
            else:
                entries[job.index] = hit

        if pending:
            semaphore = asyncio.Semaphore(MAX_PARALLEL_SYNTHESIS)

            async def run(line: ScriptLine, voice: Voice, job: _Job) -> AudioEntry:
                async with semaphore:
                    result = await adapter.synthesize(
                        job.text,
                        voice=voice.id,
                        speed=job.speed,
                        model=target.model,
                        fmt=job.fmt,
                    )
                    return await self._store_clip(
                        job,
                        result=result,
                        voice=voice,
                        target=target,
                        profile=profile,
                        register=LINE_REGISTER,
                        stats=stats,
                    )

            try:
                done = await asyncio.gather(
                    *(run(line, voice, job) for line, voice, job in pending)
                )
            finally:
                # Whatever was stored is already cached: record its cost even when a
                # later line failed and the caller walks to the next provider.
                await self._flush_usage(stats)
            for (_line, _voice, job), entry in zip(pending, done, strict=True):
                entries[job.index] = entry
        else:
            await self._flush_usage(stats)
        generated_characters = sum(
            len(line.text)
            for line, _voice, job in pending
            if job.index in entries
        )
        return {
            "entries": [entries[position] for position in range(len(script))],
            "generated": stats.generated,
            "cache_hits": stats.cache_hits,
            "characters": sum(len(line.text) for line in script),
            "generated_characters": generated_characters,
            "cost_usd": stats.cost_usd,
        }

    # -- HVPT word audio ---------------------------------------------------
    async def generate_hvpt_audio(
        self,
        term: str | Mapping[str, Any] | object,
        *,
        word_id: str | None = None,
        speeds: Sequence[float] | None = None,
        profile: str = "tts_hvpt",
    ) -> list[AudioEntry]:
        """At least ``params.min_voices`` voices, one per configured accent.

        The whole term is read by one provider (no mixed accents/voices across
        providers); if that provider fails, the next entry of the chain restarts
        the term, reusing whatever was already cached.
        """
        text = _term_text(term)
        params = profile_params(profile)
        minimum = int(params.get("min_voices") or 1)
        requested = tuple(float(speed) for speed in (speeds if speeds is not None else (1.0,)))
        segment = _segment_or_draft(word_id, text)
        failures: list[Exception] = []
        for target in provider_chain(profile):
            skipped = self._chain_skip(target, profile)
            if skipped is not None:
                failures.append(skipped)
                continue
            adapter = self._adapter(target.provider)
            if adapter is None:
                failures.append(
                    TTSConfigurationError(f"no adapter for provider {target.provider!r}")
                )
                continue
            try:
                voices = await self._voices(adapter, profile=profile)
            except TTSError as error:
                failures.append(error)
                continue
            if len(voices) < minimum:
                failures.append(
                    TTSConfigurationError(
                        f"provider {target.provider!r} offered {len(voices)} voices; "
                        f"profile {profile!r} needs {minimum}"
                    )
                )
                continue
            try:
                clips = await self._hvpt_clips(
                    text=text,
                    segment=segment,
                    voices=voices[:minimum],
                    target=target,
                    adapter=adapter,
                    profile=profile,
                    speeds=requested,
                )
            except TTSProviderError as error:
                logger.warning("TTS provider %s failed for %r: %s", target.provider, text, error)
                failures.append(error)
                continue
            return list(clips)
        raise TTSAllProvidersFailed(profile, failures)

    async def _hvpt_clips(
        self,
        *,
        text: str,
        segment: str,
        voices: Sequence[Voice],
        target: ProviderTarget,
        adapter: TTSAdapter,
        profile: str,
        speeds: Sequence[float],
    ) -> list[AudioEntry]:
        """One clip per voice x speed, all from the same provider."""
        stats = _Stats()
        semaphore = asyncio.Semaphore(MAX_PARALLEL_SYNTHESIS)

        async def run(voice: Voice, speed: float) -> AudioEntry:
            job = _Job(
                index=0,
                variant=WORD_REGISTER,
                text=text,
                speed=speed,
                fmt="mp3",
                key=word_audio_key(segment, voice.id, speed, "mp3"),
            )
            async with semaphore:
                hit = await self._cached(
                    job, voice=voice, target=target, register=WORD_REGISTER, stats=stats
                )
                if hit is not None:
                    return hit
                result = await adapter.synthesize(
                    text, voice=voice.id, speed=speed, model=target.model, fmt="mp3"
                )
                return await self._store_clip(
                    job,
                    result=result,
                    voice=voice,
                    target=target,
                    profile=profile,
                    register=WORD_REGISTER,
                    stats=stats,
                )

        clips = await asyncio.gather(*(run(voice, speed) for voice in voices for speed in speeds))
        await self._flush_usage(stats)
        return list(clips)


# --------------------------------------------------------------------------- #
# Module facade (T3.5 synthesizer, T6.4 drills and the tts worker call this)
# --------------------------------------------------------------------------- #
_service: TTSService | None = None


def get_service() -> TTSService:
    """Process-wide service (lazily built from settings and ``providers.yaml``)."""
    global _service
    if _service is None:
        _service = TTSService()
    return _service


def set_service(service: TTSService | None) -> None:
    """Install a service (tests, workers with an injected store/budget wrapper)."""
    global _service
    _service = service


def memory_service(
    *, adapters: Mapping[str, TTSAdapter] | None = None
) -> TTSService:
    """In-process service for tests: fake providers + memory store (no network)."""
    defaults = {
        "openai": FakeTTSAdapter(name="openai"),
    }
    return TTSService(
        adapters=adapters if adapters is not None else defaults,
        store=MemoryTTSStore(),
    )


async def generate_card_audio(
    card: Mapping[str, Any] | object, *, include_wav: bool = False
) -> dict[str, Any]:
    """§3.4 step 10: every clip of a spoken card (see :meth:`TTSService`)."""
    return await get_service().generate_card_audio(card, include_wav=include_wav)


async def generate_hvpt_audio(
    term: str | Mapping[str, Any] | object,
    *,
    word_id: str | None = None,
    speeds: Sequence[float] | None = None,
) -> list[AudioEntry]:
    """HVPT word audio in >= 4 voices/accents (see :meth:`TTSService`)."""
    return await get_service().generate_hvpt_audio(term, word_id=word_id, speeds=speeds)


def _card_field(card: Mapping[str, Any] | object, name: str) -> Any:
    if isinstance(card, Mapping):
        return card.get(name)
    return getattr(card, name, None)


def _card_script(card: Mapping[str, Any] | object) -> CardScript:
    """Normalise a ``SpokenCard`` row (or an API payload) into its texts."""
    target = str(_card_field(card, "target_sentence") or "").strip()
    if not target:
        raise TTSConfigurationError("card has no target_sentence to synthesize")
    registers: list[tuple[str, str]] = [("target", target)]
    for variant, column in CARD_VARIANTS[1:]:
        value = _card_field(card, column)
        if value is not None and str(value).strip():
            registers.append((variant, str(value).strip()))
    card_id = _card_field(card, "id")
    user_id = _card_field(card, "user_id")
    return CardScript(
        card_id=str(card_id) if card_id is not None else None,
        user_id=int(user_id) if isinstance(user_id, int) else None,
        target_sentence=target,
        registers=tuple(registers),
    )


def _term_text(term: str | Mapping[str, Any] | object) -> str:
    value = term if isinstance(term, str) else _card_field(term, "term")
    text = str(value or "").strip()
    if not text:
        raise TTSConfigurationError("term has no text to synthesize")
    return text


def _script_line(line: Mapping[str, Any] | object, position: int) -> ScriptLine:
    """Normalise one dialogue line (``text``, ``voice_index``, ``speed``)."""
    text = str(_card_field(line, "text") or "").strip()
    if not text:
        raise TTSConfigurationError(f"script line {position} has no text to synthesize")
    raw_voice = _card_field(line, "voice_index")
    voice_index = int(raw_voice) if isinstance(raw_voice, (int, float)) else 0
    raw_speed = _card_field(line, "speed")
    speed = float(raw_speed) if isinstance(raw_speed, (int, float)) else 1.0
    return ScriptLine(index=position, text=text, voice_index=max(0, voice_index), speed=speed)


def _segment_or_draft(word_id: str | None, text: str) -> str:
    """``{word}`` of the ``words/`` layout (draft id before the word is saved)."""
    return str(word_id) if word_id else draft_id(text)


__all__ = [
    "CARD_VARIANTS",
    "LINE_REGISTER",
    "MAX_PARALLEL_SYNTHESIS",
    "WORD_REGISTER",
    "AudioEntry",
    "CardScript",
    "ScriptLine",
    "TTSService",
    "UsageRecord",
    "UsageSink",
    "generate_card_audio",
    "generate_hvpt_audio",
    "get_service",
    "memory_service",
    "record_usage",
    "set_service",
]

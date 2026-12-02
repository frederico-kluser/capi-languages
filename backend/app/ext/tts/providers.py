"""TTS provider adapters behind one interface (ROADMAP T3.4, §3.6).

The runtime provider is **OpenAI** (``/v1/audio/speech``, ``gpt-4o-mini-tts``):
one voice reads the card reference audio at 0.75x / 1.0x / 1.15x and four voices
with best-effort accent instructions answer the high-variability phonetic
training (HVPT) drills.  The Cartesia and ElevenLabs adapters stay in the module
for forks that prefer them, but the canonical ``providers.yaml`` no longer routes
to them (plan BYOK §0.1).

The OpenAI path is a bridge with a deadline: ``gpt-4o-mini-tts`` on
``/audio/speech`` is **deprecated and shuts down on 2027-01-06** (dossier Q3/S10);
the named substitute ``gpt-realtime-2.1-mini`` only exists through a Realtime
text-to-audio session, which this release does **not** implement.  The profile
declares that alternative with ``api: realtime`` and the service answers a typed
:class:`TTSEngineUnavailable` with the migration note instead of calling the wrong
endpoint.

This module knows only provider *protocol*: endpoint, authentication header,
request body and error semantics.  Which provider and which model answer a
profile, in which order, and which voices are acceptable all come from
``config/providers.yaml`` (§3.6) — never from this file.  Voice ids are read from
the profile when the canonical config pins them (``params.voice`` /
``params.voices``) and are otherwise *discovered* through the provider voice
catalogue (``GET /voices``), so no id is hardcoded here either.

Errors are typed and their retryability is explicit: the service walks the
profile chain (``provider`` then every ``alt``) and only a
:class:`TTSProviderError` is worth a second attempt.
"""

from __future__ import annotations

import hashlib
import math
import struct
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable
from urllib.parse import quote

import httpx

from app.ext.core import config
from app.ext.core.settings import get_settings
from app.ext.tts.formats import PCM16_SAMPLE_RATE, AudioFormat

#: Wire endpoints (documented by the providers; the *model* is never hardcoded).
CARTESIA_TTS_URL = "https://api.cartesia.ai/tts/bytes"
CARTESIA_VOICES_URL = "https://api.cartesia.ai/voices"
CARTESIA_API_VERSION = "2026-08-14"
ELEVENLABS_TTS_URL = "https://api.elevenlabs.io/v1/text-to-speech"
ELEVENLABS_VOICES_URL = "https://api.elevenlabs.io/v1/voices"
OPENAI_SPEECH_PATH = "audio/speech"

MP3_SAMPLE_RATE = 44_100
MP3_BIT_RATE = 128_000
ELEVENLABS_MP3_FORMAT = "mp3_44100_128"
ELEVENLABS_PCM_FORMAT = "pcm_16000"

#: Voices documented for ``gpt-4o-mini-tts`` on ``/v1/audio/speech`` (dossier
#: Q3/S10: 13 voices).  The canonical profile pins the ones it uses; this tuple
#: validates those pins and is the fallback catalogue of the adapter.
OPENAI_TTS_VOICES: tuple[str, ...] = (
    "alloy",
    "ash",
    "ballad",
    "coral",
    "echo",
    "fable",
    "nova",
    "onyx",
    "sage",
    "shimmer",
    "verse",
    "marin",
    "cedar",
)

#: ``/audio/speech`` accepts at most 4096 input characters per request.
OPENAI_MAX_INPUT_CHARS = 4096

#: Speed ranges the providers document; a fallback provider outside the range is
#: skipped instead of silently altering the requested tempo.
_SPEED_RANGES: dict[str, tuple[float, float]] = {
    "cartesia": (0.6, 1.5),
    "elevenlabs": (0.7, 1.2),
    #: ``gpt-4o-mini-tts`` documents ``speed`` 0.25–4.0 (dossier Q3).
    "openai": (0.25, 4.0),
}

#: Provider label -> canonical accent key used by ``providers.yaml`` params.
_ACCENT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "us": ("american", "united states", "us"),
    "uk": ("british", "england", "received pronunciation", "uk"),
    "au": ("australian", "australia", "au"),
    "in": ("indian", "india", "in"),
}

#: BCP-47 language tag -> accent key (Cartesia labels voices by language).
_LANGUAGE_ACCENTS: dict[str, str] = {
    "en-gb": "uk",
    "en-uk": "uk",
    "en-us": "us",
    "en-au": "au",
    "en-in": "in",
}


@dataclass(frozen=True, slots=True)
class Voice:
    """One provider voice, tagged with the accent the drills care about."""

    id: str
    accent: str
    label: str = ""


@dataclass(frozen=True, slots=True)
class SynthesisResult:
    """What a provider returned, plus the facts telemetry needs."""

    audio: bytes
    format: AudioFormat
    provider: str
    model: str
    voice: str
    speed: float
    characters: int
    latency_ms: int


@dataclass(frozen=True, slots=True)
class ProviderTarget:
    """One entry of a profile chain: the provider, its model and the API it uses."""

    provider: str
    model: str
    #: ``speech`` (``/audio/speech``) or ``realtime`` (a Realtime session).  The
    #: service never calls a target whose API this release does not implement.
    api: str = "speech"


@dataclass(frozen=True, slots=True)
class SynthCall:
    """A recorded :class:`FakeTTSAdapter` request (tests assert on it)."""

    text: str
    voice: str
    speed: float
    model: str
    format: str


class TTSError(RuntimeError):
    """Base class of every TTS failure the service can raise."""


class TTSConfigurationError(TTSError):
    """The configuration cannot satisfy the request (missing key, profile, voice)."""


class TTSProviderError(TTSError):
    """A provider answered with an error or an unusable payload."""

    def __init__(
        self,
        provider: str,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = True,
    ) -> None:
        super().__init__(f"{provider}: {message}")
        self.provider = provider
        self.message = message
        self.status_code = status_code
        self.retryable = retryable


class TTSProviderUnavailableError(TTSProviderError):
    """A transient provider failure: timeout, 5xx, 429 or a transport error."""

    def __init__(
        self, provider: str, message: str, *, status_code: int | None = None
    ) -> None:
        super().__init__(provider, message, status_code=status_code, retryable=True)


class TTSEngineUnavailable(TTSError):
    """The profile points at a TTS engine this release does not implement.

    The canonical substitute of ``gpt-4o-mini-tts`` (``gpt-realtime-2.1-mini``,
    shutdown 2027-01-06 of the deprecated endpoint) only exists through a Realtime
    text-to-audio session; until that path lands, the worker answers this typed
    error with the migration note instead of pretending the clip exists.
    """

    def __init__(self, profile: str, target: ProviderTarget) -> None:
        migration = (
            "o TTS da OpenAI em /audio/speech (gpt-4o-mini-tts) desliga em "
            "2027-01-06 e o substituto gpt-realtime-2.1-mini só existe numa sessão "
            "Realtime (PCM16 24 kHz); migrar o TTS para o caminho Realtime — esta "
            "release não o implementa (plano BYOK §0.4, dossier Q3/S10/S11)"
        )
        super().__init__(
            f"TTS engine {target.api!r} of profile {profile!r} is not implemented: "
            f"{migration}"
        )
        self.profile = profile
        self.provider = target.provider
        self.model = target.model
        self.api = target.api


class TTSAllProvidersFailed(TTSError):
    """Every provider of the profile chain failed; keeps the individual errors."""

    def __init__(self, profile: str, failures: Sequence[Exception]) -> None:
        detail = "; ".join(str(failure) for failure in failures) or "no provider configured"
        super().__init__(f"all TTS providers failed for profile {profile!r}: {detail}")
        self.profile = profile
        self.failures = list(failures)


@runtime_checkable
class TTSAdapter(Protocol):
    """Everything the service needs from a provider."""

    name: str

    async def synthesize(
        self,
        text: str,
        *,
        voice: str,
        speed: float,
        model: str,
        fmt: AudioFormat = "mp3",
    ) -> SynthesisResult: ...

    async def voices(
        self, *, accents: Sequence[str] = (), minimum: int = 1
    ) -> list[Voice]: ...

    def supports_speed(self, speed: float) -> bool: ...

    async def aclose(self) -> None: ...


# --------------------------------------------------------------------------- #
# Canonical configuration (config/providers.yaml, generated from §3.6)
# --------------------------------------------------------------------------- #
def profile_spec(profile: str) -> dict[str, Any]:
    """The raw profile block of ``providers.yaml`` (e.g. ``tts_reference``)."""
    try:
        return config.profile(profile)
    except config.ConfigError as error:
        raise TTSConfigurationError(f"unknown TTS profile {profile!r}: {error}") from error


def profile_params(profile: str) -> dict[str, Any]:
    """The ``params`` mapping of a profile (empty when absent)."""
    params = profile_spec(profile).get("params")
    return dict(params) if isinstance(params, Mapping) else {}


def provider_chain(profile: str) -> list[ProviderTarget]:
    """Providers to try, in configuration order: ``provider`` then every ``alt``.

    ``alt`` entries are written ``provider/model`` **or** as a mapping
    (``{model: ..., api: realtime}``) in ``providers.yaml``; an entry without a
    provider inherits the primary provider and an entry without a model inherits
    the primary model.  The mapping form exists because the TTS substitute keeps
    the provider (OpenAI) and changes the *API* — see :class:`TTSEngineUnavailable`.
    """
    spec = profile_spec(profile)
    primary = ProviderTarget(
        provider=str(spec.get("provider", "")).lower(),
        model=str(spec.get("model", "")),
        api=str(spec.get("api") or "speech").strip().lower(),
    )
    if not primary.provider or not primary.model:
        raise TTSConfigurationError(f"profile {profile!r} has no provider/model")
    if primary.provider == "none":
        raise TTSConfigurationError(
            f"profile {profile!r} is disabled (provider: none) in config/providers.yaml"
        )
    chain = [primary]
    alternatives = spec.get("alt")
    if isinstance(alternatives, Sequence) and not isinstance(alternatives, (str, bytes)):
        for alternative in alternatives:
            if isinstance(alternative, Mapping):
                provider = str(alternative.get("provider") or primary.provider).strip().lower()
                model = str(alternative.get("model") or primary.model).strip()
                api = str(alternative.get("api") or "speech").strip().lower()
                if provider and model:
                    chain.append(ProviderTarget(provider=provider, model=model, api=api))
                continue
            provider, _, model = str(alternative).partition("/")
            provider = provider.strip().lower()
            if not provider:
                continue
            chain.append(ProviderTarget(provider=provider, model=model.strip() or primary.model))
    return chain


def reference_speeds(profile: str = "tts_reference") -> tuple[float, ...]:
    """The speeds the profile must render (``params.speeds`` of §3.6)."""
    raw = profile_params(profile).get("speeds")
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)) or not raw:
        raise TTSConfigurationError(f"profile {profile!r} does not declare params.speeds")
    return tuple(float(speed) for speed in raw)


def pinned_voices(profile: str) -> list[Voice]:
    """Voices declared by the canonical config, if the profile pins them.

    ``params.voices`` accepts ``[{id, accent, label}]`` and ``params.voice`` a
    single id with an optional ``params.accent``.  Nothing is pinned today: the
    adapters discover the catalogue and the ids belong in a §R3 config revision.
    """
    params = profile_params(profile)
    raw = params.get("voices")
    voices: list[Voice] = []
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        for item in raw:
            if isinstance(item, Mapping) and item.get("id"):
                voices.append(
                    Voice(
                        id=str(item["id"]),
                        accent=str(item.get("accent") or "").lower(),
                        label=str(item.get("label") or ""),
                    )
                )
            elif isinstance(item, str) and item:
                voices.append(Voice(id=item, accent=""))
    if not voices:
        single = params.get("voice")
        if isinstance(single, str) and single:
            voices.append(Voice(id=single, accent=str(params.get("accent") or "").lower()))
    return voices


def char_price_usd_per_million(profile: str) -> float:
    """Configured price per million characters (0.0 when the profile has none).

    ``tts_reference`` declares a range (``[37, 50]``); the upper bound is used so
    the monthly cap of §3.6 is never under-estimated.
    """
    raw = profile_spec(profile).get("cost_usd_per_1m_chars")
    if raw is None:
        return 0.0
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        values = [float(value) for value in raw]
        return max(values) if values else 0.0
    return float(raw)


# --------------------------------------------------------------------------- #
# Voice catalogue helpers
# --------------------------------------------------------------------------- #
def accent_from_tag(tag: str) -> str:
    """Map a BCP-47 tag (``en-GB``) to the canonical accent key (``uk``)."""
    return _LANGUAGE_ACCENTS.get(tag.strip().lower().replace("_", "-"), "")


def accent_from_label(label: str) -> str:
    """Map a provider accent label (``british``) to the canonical accent key."""
    normalized = label.strip().lower()
    for accent, keywords in _ACCENT_KEYWORDS.items():
        if any(keyword in normalized for keyword in keywords):
            return accent
    return ""


def select_voices(
    catalog: Sequence[Voice], *, accents: Sequence[str] = (), minimum: int = 1
) -> list[Voice]:
    """Pick one voice per requested accent, then fill up to ``minimum``.

    The result keeps catalogue order inside each accent, which makes the choice
    deterministic (and the cache keys too).  Fewer voices than ``minimum`` are
    returned as-is: the caller decides whether that is an error.
    """
    unique: list[Voice] = []
    seen: set[str] = set()
    for voice in catalog:
        if voice.id in seen:
            continue
        seen.add(voice.id)
        unique.append(voice)
    selected: list[Voice] = []
    for accent in accents:
        for voice in unique:
            if voice.accent == accent and voice not in selected:
                selected.append(voice)
                break
    target = max(int(minimum), 1)
    for voice in unique:
        if len(selected) >= target:
            break
        if voice not in selected:
            selected.append(voice)
    return selected


def _elapsed_ms(started: float) -> int:
    return max(1, round((time.perf_counter() - started) * 1000))


def _safe_detail(response: httpx.Response, *, limit: int = 200) -> str:
    """Truncated provider body for the log/error (never a request header)."""
    try:
        text = response.text
    except (httpx.HTTPError, UnicodeDecodeError):  # pragma: no cover - defensive
        return "<unreadable body>"
    collapsed = " ".join(text.split())
    return collapsed[:limit] or "<empty body>"


def _json_payload(provider: str, response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError as error:
        raise TTSProviderError(
            provider, "voice catalogue is not JSON", status_code=response.status_code
        ) from error


class _HttpAdapter:
    """Shared httpx plumbing: one client, one timeout, typed failures."""

    name = ""

    def __init__(
        self,
        *,
        api_key: str,
        timeout_s: float | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not api_key:
            raise TTSConfigurationError(f"{self.name}: the API key is not configured")
        self._api_key = api_key
        self._timeout_s = timeout_s if timeout_s is not None else get_settings().EP_HTTP_TIMEOUT_S
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self._timeout_s), transport=self._transport
            )
        return self._client

    async def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        try:
            response = await self._http().request(method, url, **kwargs)
        except httpx.TimeoutException as error:
            raise TTSProviderUnavailableError(
                self.name, f"timeout after {self._timeout_s:g}s"
            ) from error
        except httpx.HTTPError as error:
            raise TTSProviderError(self.name, f"transport error: {error}") from error
        if response.status_code >= 400:
            detail = _safe_detail(response)
            if response.status_code in {408, 425, 429} or response.status_code >= 500:
                raise TTSProviderUnavailableError(
                    self.name,
                    f"HTTP {response.status_code}: {detail}",
                    status_code=response.status_code,
                )
            raise TTSProviderError(
                self.name,
                f"HTTP {response.status_code}: {detail}",
                status_code=response.status_code,
                retryable=False,
            )
        return response

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def supports_speed(self, speed: float) -> bool:
        limits = _SPEED_RANGES.get(self.name)
        if limits is None:
            return True
        low, high = limits
        return low <= float(speed) <= high


class CartesiaAdapter(_HttpAdapter):
    """``tts_reference`` adapter: Cartesia bytes endpoint, fixed reference voice."""

    name = "cartesia"

    def __init__(
        self,
        api_key: str,
        *,
        timeout_s: float | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        tts_url: str = CARTESIA_TTS_URL,
        voices_url: str = CARTESIA_VOICES_URL,
    ) -> None:
        super().__init__(api_key=api_key, timeout_s=timeout_s, transport=transport)
        self._tts_url = tts_url
        self._voices_url = voices_url
        self._catalog: list[Voice] | None = None

    def _headers(self, *, accept: str) -> dict[str, str]:
        return {
            "X-API-Key": self._api_key,
            "Cartesia-Version": CARTESIA_API_VERSION,
            "Content-Type": "application/json",
            "Accept": accept,
        }

    async def synthesize(
        self,
        text: str,
        *,
        voice: str,
        speed: float,
        model: str,
        fmt: AudioFormat = "mp3",
    ) -> SynthesisResult:
        body = {
            "model_id": model,
            "transcript": text,
            "voice": {"mode": "id", "id": voice},
            "output_format": _cartesia_output_format(fmt),
            "speed": float(speed),
        }
        started = time.perf_counter()
        response = await self._request(
            "POST", self._tts_url, headers=self._headers(accept="audio/*"), json=body
        )
        audio = response.content
        if not audio:
            raise TTSProviderError(self.name, "empty audio response", retryable=False)
        return SynthesisResult(
            audio=audio,
            format=fmt,
            provider=self.name,
            model=model,
            voice=voice,
            speed=float(speed),
            characters=len(text),
            latency_ms=_elapsed_ms(started),
        )

    async def voices(
        self, *, accents: Sequence[str] = (), minimum: int = 1
    ) -> list[Voice]:
        if self._catalog is None:
            response = await self._request(
                "GET",
                self._voices_url,
                headers=self._headers(accept="application/json"),
                params={"limit": 200},
            )
            self._catalog = _parse_cartesia_voices(_json_payload(self.name, response))
        return select_voices(self._catalog, accents=accents, minimum=minimum)


class ElevenLabsAdapter(_HttpAdapter):
    """``tts_hvpt`` adapter: ElevenLabs multi-voice endpoint for ABX drills."""

    name = "elevenlabs"

    def __init__(
        self,
        api_key: str,
        *,
        timeout_s: float | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        tts_url: str = ELEVENLABS_TTS_URL,
        voices_url: str = ELEVENLABS_VOICES_URL,
    ) -> None:
        super().__init__(api_key=api_key, timeout_s=timeout_s, transport=transport)
        self._tts_url = tts_url.rstrip("/")
        self._voices_url = voices_url
        self._catalog: list[Voice] | None = None

    def _headers(self, *, accept: str) -> dict[str, str]:
        return {"xi-api-key": self._api_key, "Content-Type": "application/json", "Accept": accept}

    async def synthesize(
        self,
        text: str,
        *,
        voice: str,
        speed: float,
        model: str,
        fmt: AudioFormat = "mp3",
    ) -> SynthesisResult:
        body = {
            "text": text,
            "model_id": model,
            "voice_settings": {"speed": float(speed)},
        }
        started = time.perf_counter()
        response = await self._request(
            "POST",
            f"{self._tts_url}/{quote(voice, safe='')}",
            headers=self._headers(accept="audio/*"),
            params={
                "output_format": (
                    ELEVENLABS_MP3_FORMAT if fmt == "mp3" else ELEVENLABS_PCM_FORMAT
                )
            },
            json=body,
        )
        audio = response.content
        if not audio:
            raise TTSProviderError(self.name, "empty audio response", retryable=False)
        return SynthesisResult(
            audio=audio,
            format=fmt,
            provider=self.name,
            model=model,
            voice=voice,
            speed=float(speed),
            characters=len(text),
            latency_ms=_elapsed_ms(started),
        )

    async def voices(
        self, *, accents: Sequence[str] = (), minimum: int = 1
    ) -> list[Voice]:
        if self._catalog is None:
            response = await self._request(
                "GET",
                self._voices_url,
                headers=self._headers(accept="application/json"),
                params={"page_size": 100},
            )
            self._catalog = _parse_elevenlabs_voices(_json_payload(self.name, response))
        return select_voices(self._catalog, accents=accents, minimum=minimum)


class OpenAIAdapter(_HttpAdapter):
    """``tts_reference``/``tts_hvpt`` adapter: OpenAI ``POST /audio/speech``.

    Endpoint, authentication and error semantics live here; the *model*, the
    voice ids and the accent instructions come from ``config/providers.yaml``
    (§3.6) — a profile whose ``params.voices`` is pinned never has to ask the
    provider for a catalogue, because OpenAI has no public ``/voices`` endpoint.
    ``synthesize`` sends ``response_format: mp3`` (the only container the API
    serves), ``speed`` and, when the profile declares an accent instruction for
    the voice, ``instructions`` (best-effort pronunciation guidance: the provider
    documents no native accent per voice, dossier Q3).

    ``pcm16`` (the ADR-006 WAV audit format) is refused with a typed configuration
    error: ``/audio/speech`` returns 24 kHz PCM, and adding a resampler is not
    part of this release; every production caller stores MP3.
    """

    name = "openai"

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = "",
        timeout_s: float | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        tts_url: str | None = None,
        voices: Sequence[Voice] | None = None,
        accent_instructions: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(api_key=api_key, timeout_s=timeout_s, transport=transport)
        configured_base = str(base_url or get_settings().OPENAI_BASE_URL or "").rstrip("/")
        self._tts_url = tts_url or (
            f"{configured_base}/{OPENAI_SPEECH_PATH}" if configured_base else ""
        )
        if not self._tts_url:
            raise TTSConfigurationError(
                "OPENAI_BASE_URL is empty: the OpenAI TTS adapter needs its endpoint"
            )
        self._catalog = _validate_openai_voices(
            voices if voices is not None else _documented_openai_voices()
        )
        self._instructions = {
            str(accent).strip().lower(): str(text).strip()
            for accent, text in (accent_instructions or {}).items()
            if str(accent).strip() and str(text).strip()
        }
        self._accent_by_voice = {voice.id: voice.accent for voice in self._catalog
        }

    def _headers(self, *, accept: str = "audio/*") -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": accept,
        }

    def _instruction_for(self, voice: str) -> str:
        """Accent instruction of *voice*, when the profile declares one."""
        accent = self._accent_by_voice.get(voice, "")
        return self._instructions.get(accent, "") if accent else ""

    async def synthesize(
        self,
        text: str,
        *,
        voice: str,
        speed: float,
        model: str,
        fmt: AudioFormat = "mp3",
    ) -> SynthesisResult:
        if fmt != "mp3":
            raise TTSConfigurationError(
                "OpenAI /audio/speech returns 24 kHz audio and this release has no "
                "resampler: the ADR-006 WAV (PCM16 16 kHz) path is not available on "
                "the OpenAI provider; store MP3"
            )
        if len(text) > OPENAI_MAX_INPUT_CHARS:
            raise TTSConfigurationError(
                f"OpenAI /audio/speech accepts at most {OPENAI_MAX_INPUT_CHARS} "
                f"characters per request, got {len(text)}"
            )
        if voice not in self._accent_by_voice:
            raise TTSConfigurationError(
                f"voice {voice!r} is not in the configured OpenAI catalogue "
                f"({sorted(self._accent_by_voice)}); pin it in providers.yaml params.voices"
            )
        body: dict[str, Any] = {
            "model": model,
            "input": text,
            "voice": voice,
            "response_format": "mp3",
            "speed": float(speed),
        }
        instruction = self._instruction_for(voice)
        if instruction:
            body["instructions"] = instruction
        started = time.perf_counter()
        response = await self._request(
            "POST", self._tts_url, headers=self._headers(), json=body
        )
        audio = response.content
        if not audio:
            raise TTSProviderError(self.name, "empty audio response", retryable=False)
        return SynthesisResult(
            audio=audio,
            format=fmt,
            provider=self.name,
            model=model,
            voice=voice,
            speed=float(speed),
            characters=len(text),
            latency_ms=_elapsed_ms(started),
        )

    async def voices(
        self, *, accents: Sequence[str] = (), minimum: int = 1
    ) -> list[Voice]:
        return select_voices(self._catalog, accents=accents, minimum=minimum)


class FakeTTSAdapter:
    """Deterministic adapter for tests and offline development (ROADMAP T3.4).

    It never touches the network.  Every request is recorded in :attr:`calls`, so
    a test can prove that a cache hit avoided the provider; :meth:`queue_failure`
    makes the next call raise, which is how the fallback path is exercised.
    ``mp3`` payloads are a placeholder prefix (not playable audio); ``pcm16``
    payloads are a deterministic tone, enough to validate the WAV container.
    """

    def __init__(self, *, name: str = "fake", voices: Sequence[Voice] | None = None) -> None:
        self.name = name
        self.calls: list[SynthCall] = []
        self.failures: list[Exception] = []
        self.closed = False
        self._catalog = list(voices) if voices is not None else fake_voice_catalog()

    def queue_failure(self, error: Exception) -> None:
        """Fail the next :meth:`synthesize` with ``error`` (one shot)."""
        self.failures.append(error)

    def supports_speed(self, speed: float) -> bool:
        return True

    async def voices(
        self, *, accents: Sequence[str] = (), minimum: int = 1
    ) -> list[Voice]:
        return select_voices(self._catalog, accents=accents, minimum=minimum)

    async def synthesize(
        self,
        text: str,
        *,
        voice: str,
        speed: float,
        model: str,
        fmt: AudioFormat = "mp3",
    ) -> SynthesisResult:
        self.calls.append(
            SynthCall(text=text, voice=voice, speed=float(speed), model=model, format=fmt)
        )
        if self.failures:
            raise self.failures.pop(0)
        audio = (
            _deterministic_pcm(text, float(speed))
            if fmt == "pcm16"
            else _deterministic_mp3(text, float(speed))
        )
        return SynthesisResult(
            audio=audio,
            format=fmt,
            provider=self.name,
            model=model,
            voice=voice,
            speed=float(speed),
            characters=len(text),
            latency_ms=1,
        )

    async def aclose(self) -> None:
        self.closed = True


def fake_voice_catalog() -> list[Voice]:
    """Deterministic catalogue shaped by the accents ``tts_hvpt`` requires."""
    try:
        params = profile_params("tts_hvpt")
        accents = [str(accent).lower() for accent in (params.get("accents") or [])]
    except (TTSConfigurationError, config.ConfigError):
        accents = []
    if not accents:
        return [Voice(id="fake-voice-1", accent="", label="Fake voice 1")]
    return [
        Voice(
            id=f"fake-voice-{accent}-{index + 1}",
            accent=accent,
            label=f"Fake {accent.upper()} voice {index + 1}",
        )
        for index, accent in enumerate(accents)
    ]


def build_adapters(
    *, transport: httpx.AsyncBaseTransport | None = None
) -> dict[str, TTSAdapter]:
    """Adapters for the providers whose key is configured (keys stay server-side).

    OpenAI is the runtime provider and its key is resolved through the BYOK
    module (database row over environment); Cartesia and ElevenLabs stay for
    forks that re-enable their profiles in ``providers.yaml``.
    """
    settings = get_settings()
    adapters: dict[str, TTSAdapter] = {}
    openai_key = openai_effective_key(settings)
    if openai_key:
        adapters["openai"] = OpenAIAdapter(
            openai_key,
            base_url=settings.OPENAI_BASE_URL,
            transport=transport,
            voices=openai_voice_catalog(),
            accent_instructions=openai_accent_instructions(),
        )
    if settings.CARTESIA_API_KEY:
        adapters["cartesia"] = CartesiaAdapter(settings.CARTESIA_API_KEY, transport=transport)
    if settings.ELEVENLABS_API_KEY:
        adapters["elevenlabs"] = ElevenLabsAdapter(
            settings.ELEVENLABS_API_KEY, transport=transport
        )
    return adapters


def openai_effective_key(settings: Any | None = None) -> str:
    """Clear-text OpenAI key of the TTS runtime: BYOK database row, else env.

    The TTS service is synchronous at construction time, so the cache/env variant
    of :mod:`app.ext.providers.keys` is the right seam (the async worker resolves
    the database row first).  An unavailable BYOK module degrades to the
    environment.
    """
    resolved = settings if settings is not None else get_settings()
    try:
        from app.ext.providers.keys import effective_key_sync

        key = str(effective_key_sync("openai") or "").strip()
    except Exception:  # noqa: BLE001 - a broken BYOK store must not break TTS
        key = ""
    return key or str(getattr(resolved, "OPENAI_API_KEY", "") or "").strip()


def openai_voice_catalog() -> list[Voice]:
    """Voices pinned by the OpenAI profiles of ``providers.yaml`` (validated).

    ``params.voices`` of ``tts_reference``/``tts_hvpt`` are the single source of
    truth; a voice that repeats keeps the first declaration (the reference profile
    wins, which is where the card voice is pinned).  The result is validated
    against the 13 documented voices so a typo fails fast instead of at request
    time.
    """
    voices: list[Voice] = []
    seen: set[str] = set()
    for profile in ("tts_reference", "tts_hvpt"):
        try:
            configured = pinned_voices(profile)
        except (TTSConfigurationError, config.ConfigError):
            continue
        for voice in configured:
            if voice.id in seen:
                continue
            seen.add(voice.id)
            voices.append(voice)
    return _validate_openai_voices(voices) if voices else _documented_openai_voices()


def openai_accent_instructions() -> dict[str, str]:
    """``tts_hvpt.params.accent_instructions`` (accent key -> instruction text).

    ``gpt-4o-mini-tts`` does not document native accents, so the drills ask for
    them through ``instructions`` — best-effort, validated by human QA (§R4).
    """
    try:
        raw = profile_params("tts_hvpt").get("accent_instructions")
    except (TTSConfigurationError, config.ConfigError):
        return {}
    if not isinstance(raw, Mapping):
        return {}
    return {
        str(accent).strip().lower(): str(text).strip()
        for accent, text in raw.items()
        if str(accent).strip() and str(text).strip()
    }


def _documented_openai_voices() -> list[Voice]:
    """The 13 documented ``gpt-4o-mini-tts`` voices without an accent tag."""
    return [Voice(id=voice_id, accent="", label=voice_id.title()) for voice_id in OPENAI_TTS_VOICES]


def _validate_openai_voices(voices: Sequence[Voice]) -> list[Voice]:
    """Reject a pinned voice that is not in the documented OpenAI catalogue."""
    known = set(OPENAI_TTS_VOICES)
    unknown = sorted({voice.id for voice in voices if voice.id not in known})
    if unknown:
        raise TTSConfigurationError(
            f"providers.yaml pins OpenAI voices that /audio/speech does not document: "
            f"{unknown}; known voices: {list(OPENAI_TTS_VOICES)}"
        )
    return list(voices)


def _cartesia_output_format(fmt: AudioFormat) -> dict[str, str | int]:
    if fmt == "mp3":
        return {
            "container": "mp3",
            "encoding": "mp3",
            "sample_rate": MP3_SAMPLE_RATE,
            "bit_rate": MP3_BIT_RATE,
        }
    return {"container": "raw", "encoding": "pcm_s16le", "sample_rate": PCM16_SAMPLE_RATE}


def _parse_cartesia_voices(payload: Any) -> list[Voice]:
    items = payload.get("data") if isinstance(payload, Mapping) else payload
    if not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
        return []
    voices: list[Voice] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        voice_id = item.get("id") or item.get("voice_id")
        if not voice_id:
            continue
        accent = str(item.get("accent") or "").lower() or accent_from_tag(
            str(item.get("language") or item.get("locale") or "")
        )
        voices.append(Voice(id=str(voice_id), accent=accent, label=str(item.get("name") or "")))
    return voices


def _parse_elevenlabs_voices(payload: Any) -> list[Voice]:
    items = payload.get("voices") if isinstance(payload, Mapping) else payload
    if not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
        return []
    voices: list[Voice] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        voice_id = item.get("voice_id") or item.get("id")
        if not voice_id:
            continue
        raw_labels: Any = item.get("labels")
        labels: Mapping[str, Any] = raw_labels if isinstance(raw_labels, Mapping) else {}
        accent = accent_from_label(str(labels.get("accent") or "")) or accent_from_tag(
            str(labels.get("language") or "")
        )
        voices.append(Voice(id=str(voice_id), accent=accent, label=str(item.get("name") or "")))
    return voices


def _deterministic_pcm(text: str, speed: float) -> bytes:
    digest = hashlib.sha256(f"{text}|{speed:.4f}".encode()).digest()
    frequency = 180 + digest[0]
    frames = bytearray()
    for index in range(PCM16_SAMPLE_RATE // 4):  # 250 ms of audio
        sample = int(2000 * math.sin(2 * math.pi * frequency * index / PCM16_SAMPLE_RATE))
        frames += struct.pack("<h", sample)
    return bytes(frames)


def _deterministic_mp3(text: str, speed: float) -> bytes:
    digest = hashlib.sha256(f"{text}|{speed:.4f}".encode()).digest()
    return b"\xff\xfb\x90\x64" + digest * 4


__all__ = [
    "CARTESIA_API_VERSION",
    "CARTESIA_TTS_URL",
    "CARTESIA_VOICES_URL",
    "ELEVENLABS_TTS_URL",
    "ELEVENLABS_VOICES_URL",
    "OPENAI_MAX_INPUT_CHARS",
    "OPENAI_SPEECH_PATH",
    "OPENAI_TTS_VOICES",
    "CartesiaAdapter",
    "ElevenLabsAdapter",
    "FakeTTSAdapter",
    "OpenAIAdapter",
    "ProviderTarget",
    "SynthesisResult",
    "SynthCall",
    "TTSAdapter",
    "TTSAllProvidersFailed",
    "TTSConfigurationError",
    "TTSEngineUnavailable",
    "TTSError",
    "TTSProviderError",
    "TTSProviderUnavailableError",
    "Voice",
    "accent_from_label",
    "accent_from_tag",
    "build_adapters",
    "char_price_usd_per_million",
    "fake_voice_catalog",
    "openai_accent_instructions",
    "openai_effective_key",
    "openai_voice_catalog",
    "pinned_voices",
    "profile_params",
    "profile_spec",
    "provider_chain",
    "reference_speeds",
    "select_voices",
]

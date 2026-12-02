"""Speechace v9 CAPT adapter behind the ``ultra`` budget profile (ROADMAP T5.2).

What this module is
-------------------
The second CAPT engine of the roadmap (§3.6 ``capt_cefr``, §3.4 step 6, K2 §2.4
layer 2).  It talks to the two Speechace scoring endpoints and normalises both
into the **same** ``acoustic_evidence`` contract as the Azure worker of T5.1
(:mod:`app.ext.capt.normalize` + ``content/schemas/acoustic_evidence.json``),
adding the fields only Speechace returns:

* ``score/text`` — a scripted recording scored against a reference text
  (``text`` form field + ``user_audio_file``), with ``include_fluency=1`` and
  ``include_intonation=1`` (the ``capt_cefr.params`` of §3.6);
* ``score/speech`` — a spontaneous recording with no reference, used for answers
  longer than :data:`LONG_ANSWER_MS` (20 s) and at the end of a session.  It is
  the endpoint that adds ``cefr_score``, ``articulation_rate``, ``mean_length_run``
  and ``all_pause_list`` (K2 §2.4).

Off by default
--------------
Speechace is an **optional, flag-gated provider** (§2.5, §3.6): ``flags.yaml``
turns ``capt_cefr`` on only for the ``ultra`` budget profile and
``providers.yaml`` marks it ``flag: ultra``.  :func:`speechace_enabled` and
:func:`ensure_speechace_enabled` are the gate; :func:`build_client` refuses to
build a client when the profile is ``lite``/``elite`` and :func:`evaluate`
re-checks the gate (and the monthly cap of the optional providers, T2.3) before
any paid request.

Cost and telemetry
------------------
The plan is a **fixed monthly subscription** (``cost_usd_per_month`` in §3.6),
not a per-call price, so the ledger contract of T2.3 applies: one
``ep.provider_usage`` row per request, unit ``units_15s`` (the plan bills in
15-second units), ``cost_usd=0`` and the subscription tracked outside the ledger
(see :func:`app.ext.telemetry.usage.estimate_cost_usd`).  The report of the
§R4.4 worksheet projects the plan from those units.

Normalisation
-------------
The provider payloads are parsed with tolerant accessors because **no Speechace
premise was verifiable on 01/12/2026** (§R1: ``www.speechace.co`` timed out,
``api.speechace.co`` returned the nginx default page, ``docs.speechace.com`` was
empty — the whole provider is marked "não verificado", ADR-020).  The parser
therefore accepts the field names K2 §2.4 documents regardless of the nesting the
real service uses, and it never fabricates a value: a score the payload does not
carry stays ``None`` in the canonical evidence (§4.1 allows it), and a phoneme
mismatch no ``pb_en.yaml`` rule covers is not turned into a finding (principle
P3).  ``articulation_rate`` / ``mean_length_run`` are *not* part of
``acoustic_evidence``: they belong to ``ep.utterances.articulation_rate`` /
``mean_length_run`` (§3.5) and to the ``speechace_json`` sidecar, which
:meth:`SpeechaceNormalized.persist_values` shapes for the future worker.

§R4.4 worksheet
---------------
The last third of the module is the eval-side comparison path: it turns the
Azure report of ``eval/eval_capt.py`` and a Speechace report into the
Azure × Speechace table and the keep/drop worksheet of §R4.4.  The live run needs
``SPEECHACE_API_KEY``, the ``ultra`` profile and recorded golden-set audio; until
the H1 recordings exist the worksheet prints ``pendente`` and never a fabricated
number.  Nothing here edits ``config/**``.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import logging
import math
import re
import sys
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Final, Literal

import httpx
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.capt import normalize, taxonomy_map
from app.ext.capt.azure import (
    MODE_SCRIPTED,
    MODE_SPONTANEOUS,
    CaptNormalizationError,
)
from app.ext.core import config as ext_config
from app.ext.core.clock import utcnow
from app.ext.core.settings import ExtSettings, get_settings
from app.ext.db.models import Utterance
from app.ext.telemetry import BudgetExceeded, BudgetGuard
from app.ext.telemetry.usage import record_usage
from app.ext.tts.formats import AudioFormatError, is_wav_pcm16_16k_mono, wav_info

logger = logging.getLogger(__name__)

#: ``config/providers.yaml`` profile of the Speechace engine (§3.6).
SPEECHACE_PROFILE = "capt_cefr"

#: Engine name of the evidence (``acoustic_evidence.engine`` enum, §4.1).
ENGINE = "speechace"

#: Base URL of the scoring API.  §R1 could not verify the host (ADR-020): it stays a
#: constant with an explicit constructor override instead of inventing a settings key.
DEFAULT_BASE_URL = "https://api.speechace.co"

#: Scoring endpoints of the v9 API (K2 §2.4; unverified, §R1).
SCORE_TEXT_PATH = "/api/score/text"
SCORE_SPEECH_PATH = "/api/score/speech"

#: Endpoint ids used by the evidence sidecar / the ledger ``meta``.
ENDPOINT_TEXT: Final[Endpoint] = "text"
ENDPOINT_SPEECH: Final[Endpoint] = "speech"

#: Project canonical target language (AGENTS.md) → Speechace dialect code.
DEFAULT_DIALECT = "en-gb"
DIALECTS: Final[dict[str, str]] = {"en-gb": "en-gb", "en-us": "en-us"}

#: A spontaneous answer above this length goes to ``score/speech`` (ROADMAP T5.2).
LONG_ANSWER_MS = 20_000

#: The plan bills 15-second units (K2 §2.4: 10.000 unidades de 15 s).
UNIT = "units_15s"
UNIT_SECONDS = 15

#: WAV upload facts (ADR-006 format; the filename the multipart part carries).
AUDIO_FILENAME = "recording.wav"
AUDIO_CONTENT_TYPE = "audio/wav"

#: ``all_pause_list`` intervals are reported in 10 ms units (K2 §2.4).
PAUSE_UNIT_MS = 10

#: Detection target of the golden set (§R4.3/§R4.4; the same gate of T5.1).
DETECTION_TARGET = 0.70

#: §R4.4 recommendation heuristic: Speechace must beat Azure by 10 p.p. to be kept.
KEEP_MIN_DETECTION_GAIN_PP = 10.0

#: CEFR bands the canonical ``overall.cefr_score`` can carry (schema: string).
CEFR_BANDS: frozenset[str] = frozenset({"A0", "A1", "A2", "B1", "B2", "C1", "C2"})

Mode = Literal["scripted", "spontaneous"]
Endpoint = Literal["text", "speech"]

_CEFR_NAMES = ("cefr_score", "cefr", "cefr_level")


# --------------------------------------------------------------------------- #
# Typed failures
# --------------------------------------------------------------------------- #
class SpeechaceError(RuntimeError):
    """Base class of the Speechace track."""


class SpeechaceConfigurationError(SpeechaceError):
    """The profile, the API key or the request parameters are unusable."""


class SpeechaceDisabledError(SpeechaceError):
    """The ``ultra`` flag is off or the monthly cap blocks the optional provider."""


class SpeechaceProviderError(SpeechaceError):
    """Speechace answered with an error or an unusable payload."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class SpeechaceAuthError(SpeechaceProviderError):
    """The API key was rejected (401/403) — a configuration error, never retried."""


class SpeechaceRateLimitError(SpeechaceProviderError):
    """The provider asked for back-off (429).  The retry is the right answer."""


class SpeechaceTimeoutError(SpeechaceProviderError):
    """The request exceeded the configured timeout."""


class SpeechaceAudioError(SpeechaceError):
    """The bytes are not the ADR-006 audit format (WAV PCM16, 16 kHz, mono)."""


class SpeechaceBudgetError(SpeechaceError):
    """The eval-side 15-second-unit budget would be exceeded."""


class SpeechaceNormalizationError(SpeechaceError):
    """The provider payload cannot be normalised into the canonical evidence."""


# --------------------------------------------------------------------------- #
# Configuration: the generated profile + the environment
# --------------------------------------------------------------------------- #
def _explicit(settings: ExtSettings, field: str) -> bool:
    """True when the environment (not the default) supplied ``field``."""
    return field in settings.model_fields_set


def dialect_for(language: str | None) -> str:
    """The Speechace dialect code of a plan locale (``en-GB`` → ``en-gb``)."""
    resolved = str(language or DEFAULT_DIALECT).strip().replace("_", "-").lower()
    if resolved in DIALECTS:
        return DIALECTS[resolved]
    raise SpeechaceConfigurationError(
        f"Speechace only scores the English dialects {sorted(DIALECTS)}; got {language!r} "
        "(ROADMAP §3.6: the plan locale is en-GB unless the learner chose en-US)"
    )


def _flag01(value: Any, *, name: str) -> int:
    """Read one 0/1 API switch of ``capt_cefr.params`` (never hardcoded)."""
    if value is None:
        return 1
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError) as error:
        raise SpeechaceConfigurationError(
            f"{SPEECHACE_PROFILE}.params.{name} must be 0 or 1, got {value!r} (§3.6)"
        ) from error
    if parsed not in (0, 1):
        raise SpeechaceConfigurationError(
            f"{SPEECHACE_PROFILE}.params.{name} must be 0 or 1, got {value!r} (§3.6)"
        )
    return parsed


@dataclass(frozen=True, slots=True)
class SpeechaceConfig:
    """Everything one Speechace request needs, read from config + environment."""

    provider: str
    model: str
    base_url: str
    dialect: str
    include_fluency: int
    include_intonation: int
    unit_seconds: int
    cost_usd_per_month: Decimal
    timeout_s: float

    @classmethod
    def from_settings(
        cls,
        settings: ExtSettings | None = None,
        *,
        language: str | None = None,
        base_url: str | None = None,
    ) -> SpeechaceConfig:
        """Build the config from ``capt_cefr`` (§3.6) and the environment.

        Environment contract (all existing keys of :class:`ExtSettings`):
        ``SPEECHACE_API_KEY`` (read by the client), ``EP_HTTP_TIMEOUT_S`` (request
        timeout) and ``EP_ACTIVE_PROFILE`` (the flag gate).  ``base_url`` is an
        explicit constructor override because §R1 could not verify the host.
        """
        resolved = settings or get_settings()
        spec = ext_config.profile(SPEECHACE_PROFILE)
        if not ext_config.profile_enabled(spec):
            raise SpeechaceConfigurationError(
                f"{SPEECHACE_PROFILE} is disabled in config/providers.yaml "
                f"({SPEECHACE_PROFILE} has provider: none): pronunciation "
                "assessment is not available from OpenAI or OpenRouter (plan BYOK "
                "§0.5).  The Speechace code stays for forks that re-enable it."
            )
        params = dict(spec.get("params") or {})
        return cls(
            provider=str(spec.get("provider") or "speechace"),
            model=str(spec.get("model") or "v9"),
            base_url=str(base_url or DEFAULT_BASE_URL).rstrip("/"),
            dialect=dialect_for(language),
            include_fluency=_flag01(params.get("include_fluency"), name="include_fluency"),
            include_intonation=_flag01(
                params.get("include_intonation"), name="include_intonation"
            ),
            unit_seconds=UNIT_SECONDS,
            cost_usd_per_month=Decimal(str(spec.get("cost_usd_per_month") or 0)),
            timeout_s=float(resolved.EP_HTTP_TIMEOUT_S),
        )


def _active_profile(settings: ExtSettings | None = None) -> str | None:
    """The budget profile the gate must use (explicit settings win over the env)."""
    if settings is not None and _explicit(settings, "EP_ACTIVE_PROFILE"):
        return settings.EP_ACTIVE_PROFILE
    return None


# --------------------------------------------------------------------------- #
# The flag gate: off by default, ultra only (§2.5, §3.6)
# --------------------------------------------------------------------------- #
def speechace_enabled(profile: str | None = None) -> bool:
    """Is the optional Speechace provider enabled by ``profile`` (§2.5)?

    ``providers.yaml`` marks ``capt_cefr`` with ``flag: ultra`` and
    ``flags.yaml`` sets ``profiles.ultra.capt_cefr: true``; the T2.3 helper
    resolves both, so ``lite``/``elite`` are off and only ``ultra`` is on.
    The canonical profile is also ``provider: none`` (plan BYOK §0.5), which turns
    the gate off for every budget profile; a fork that re-enables the profile
    gets the flag semantics back.
    """
    from app.ext.telemetry import provider_enabled

    return provider_enabled(SPEECHACE_PROFILE, profile)


def ensure_speechace_enabled(profile: str | None = None) -> None:
    """Raise an actionable :class:`SpeechaceDisabledError` when the flag is off."""
    if speechace_enabled(profile):
        return
    resolved = profile or ext_config.active_profile()
    raise SpeechaceDisabledError(
        f"Speechace is off: {SPEECHACE_PROFILE} is an optional paid provider enabled only "
        f"by the 'ultra' budget profile (ROADMAP §2.5/§3.6), and the active profile is "
        f"{resolved!r}.  Set EP_ACTIVE_PROFILE=ultra to enable it, or keep using the "
        "Azure CAPT worker of T5.1."
    )


async def ensure_speechace_allowed(
    *,
    profile: str | None = None,
    session: AsyncSession | None = None,
) -> None:
    """Flag gate **and** monthly-cap gate, before any paid request (T2.3, T5.2).

    ``capt_cefr`` is optional: the cap of ``flags.yaml`` blocks it at 100% while
    the required providers keep working (§2.5).
    """
    ensure_speechace_enabled(profile)
    try:
        await BudgetGuard(profile=profile, session=session)(SPEECHACE_PROFILE)
    except BudgetExceeded as error:
        raise SpeechaceDisabledError(str(error)) from error


# --------------------------------------------------------------------------- #
# Routing: which endpoint scores this recording
# --------------------------------------------------------------------------- #
def _validate_mode(mode: str) -> str:
    if mode not in {MODE_SCRIPTED, MODE_SPONTANEOUS}:
        raise SpeechaceConfigurationError(
            f"unknown CAPT mode {mode!r}; expected {MODE_SCRIPTED!r} or "
            f"{MODE_SPONTANEOUS!r} (ROADMAP §4.1)"
        )
    return str(mode)


def choose_endpoint(
    *,
    mode: str,
    duration_ms: int,
    end_of_session: bool = False,
    has_reference: bool = True,
) -> Endpoint:
    """The endpoint of one recording (ROADMAP T5.2 acceptance criterion).

    ``score/speech`` runs at the **end of a session** and for **spontaneous
    answers longer than 20 s**; everything else (a scripted card, or a short turn
    with a validated verbatim reference) is a ``score/text`` request.  A
    spontaneous recording without a reference text cannot be ``score/text``, so it
    falls back to ``score/speech`` instead of fabricating a reference.
    """
    resolved_mode = _validate_mode(mode)
    if end_of_session:
        return ENDPOINT_SPEECH
    if resolved_mode == MODE_SPONTANEOUS and duration_ms > LONG_ANSWER_MS:
        return ENDPOINT_SPEECH
    if resolved_mode == MODE_SPONTANEOUS and not has_reference:
        return ENDPOINT_SPEECH
    return ENDPOINT_TEXT


# --------------------------------------------------------------------------- #
# Audio facts and the 15-second billing unit
# --------------------------------------------------------------------------- #
def audio_duration_ms(audio: bytes) -> int:
    """Duration of the ADR-006 audit WAV; anything else is a typed audio error."""
    if not audio:
        raise SpeechaceAudioError("empty audio payload: nothing to score")
    try:
        info = wav_info(audio)
    except AudioFormatError as error:
        raise SpeechaceAudioError(f"not a readable WAV: {error}") from error
    if not is_wav_pcm16_16k_mono(audio):
        raise SpeechaceAudioError(
            "audio must be WAV PCM16 16 kHz mono (ADR-006, §3.9); got "
            f"{info.channels} channel(s), {info.sample_rate} Hz, "
            f"{info.sample_width * 8}-bit"
        )
    return int(info.duration_ms)


def units_for(duration_ms: int) -> int:
    """15-second units one recording bills (the plan's unit of K2 §2.4)."""
    seconds = max(float(duration_ms), 0.0) / 1000.0
    return max(1, int(math.ceil(seconds / UNIT_SECONDS)))


# --------------------------------------------------------------------------- #
# The HTTP client
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class SpeechaceAssessment:
    """One provider response plus the facts the normaliser needs."""

    endpoint: str
    mode: str
    payload: Mapping[str, Any]
    latency_ms: int
    duration_ms: int
    units_15s: int
    provider: str
    model: str
    quota_remaining: int | None = None

    @property
    def path(self) -> str:
        """The endpoint path of the request (diagnostics/test assertions)."""
        return SCORE_TEXT_PATH if self.endpoint == ENDPOINT_TEXT else SCORE_SPEECH_PATH


class SpeechaceClient:
    """``httpx`` client of the two Speechace scoring endpoints (T5.2)."""

    provider = ENGINE

    def __init__(
        self,
        *,
        api_key: str,
        config: SpeechaceConfig,
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not api_key:
            raise SpeechaceConfigurationError(
                "SPEECHACE_API_KEY is not configured: the Speechace adapter needs it "
                "(T5.2, §3.9)"
            )
        self._api_key = api_key
        self._config = config
        self._transport = transport
        self._client = client
        self._clock = clock

    # -- construction --------------------------------------------------------
    @classmethod
    def from_settings(
        cls,
        settings: ExtSettings | None = None,
        *,
        language: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        base_url: str | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> SpeechaceClient:
        """Build the client from the environment and ``config/providers.yaml``."""
        resolved = settings or get_settings()
        config = SpeechaceConfig.from_settings(resolved, language=language, base_url=base_url)
        return cls(
            api_key=resolved.SPEECHACE_API_KEY,
            config=config,
            transport=transport,
            clock=clock,
        )

    @property
    def config(self) -> SpeechaceConfig:
        return self._config

    @property
    def api_key(self) -> str:
        return self._api_key

    def endpoint_for(
        self,
        *,
        mode: str,
        duration_ms: int,
        end_of_session: bool = False,
        reference_text: str | None = None,
    ) -> Endpoint:
        """The endpoint :meth:`assess` will use for one recording."""
        return choose_endpoint(
            mode=mode,
            duration_ms=duration_ms,
            end_of_session=end_of_session,
            has_reference=bool(str(reference_text or "").strip()),
        )

    # -- HTTP plumbing -------------------------------------------------------
    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self._config.timeout_s,
                transport=self._transport,
                headers={"Accept": "application/json"},
            )
        return self._client

    def _params(self, dialect: str) -> dict[str, str]:
        """Query parameters: the key, the dialect and the K2 §2.4 include flags."""
        return {
            "key": self._api_key,
            "dialect": dialect,
            "include_fluency": str(self._config.include_fluency),
            "include_intonation": str(self._config.include_intonation),
        }

    async def _dispatch(
        self,
        endpoint: Endpoint,
        audio: bytes,
        *,
        reference_text: str | None,
        mode: str,
        duration_ms: int,
        language: str | None,
    ) -> SpeechaceAssessment:
        dialect = dialect_for(language) if language is not None else self._config.dialect
        path = SCORE_TEXT_PATH if endpoint == ENDPOINT_TEXT else SCORE_SPEECH_PATH
        url = f"{self._config.base_url}{path}"
        data: dict[str, str] = {}
        if endpoint == ENDPOINT_TEXT:
            data["text"] = str(reference_text or "").strip()
        started = self._clock()
        try:
            response = await self._http().post(
                url,
                params=self._params(dialect),
                data=data,
                files={"user_audio_file": (AUDIO_FILENAME, audio, AUDIO_CONTENT_TYPE)},
            )
        except httpx.TimeoutException as error:
            raise SpeechaceTimeoutError(f"Speechace timed out: {error}") from error
        except httpx.HTTPError as error:
            raise SpeechaceProviderError(f"Speechace request failed: {error}") from error
        latency_ms = int((self._clock() - started) * 1000.0)
        if response.status_code in {401, 403}:
            raise SpeechaceAuthError(
                "Speechace rejected SPEECHACE_API_KEY", status_code=response.status_code
            )
        if response.status_code == 429:
            raise SpeechaceRateLimitError(
                "Speechace rate-limited the CAPT adapter", status_code=429
            )
        if response.status_code >= 400:
            raise SpeechaceProviderError(
                f"Speechace answered {response.status_code}: {_detail(response)}",
                status_code=response.status_code,
            )
        try:
            payload = response.json()
        except ValueError as error:
            raise SpeechaceProviderError("Speechace did not return JSON") from error
        if not isinstance(payload, Mapping):
            raise SpeechaceProviderError("Speechace did not return a JSON object")
        checked = check_payload(payload)
        return SpeechaceAssessment(
            endpoint=endpoint,
            mode=mode,
            payload=checked,
            latency_ms=latency_ms,
            duration_ms=duration_ms,
            units_15s=units_for(duration_ms),
            provider=self._config.provider,
            model=self._config.model,
            quota_remaining=_quota_remaining(checked),
        )

    # -- public assessment ---------------------------------------------------
    async def score_text(
        self,
        audio: bytes,
        *,
        reference_text: str,
        mode: str = MODE_SCRIPTED,
        language: str | None = None,
    ) -> SpeechaceAssessment:
        """``score/text``: grade ``audio`` against the scripted ``reference_text``."""
        text = str(reference_text or "").strip()
        if not text:
            raise SpeechaceConfigurationError(
                "score/text needs the reference text (the card sentence or the validated "
                "verbatim of T4.2); use score/speech for reference-free audio (T5.2)"
            )
        duration_ms = audio_duration_ms(audio)
        return await self._dispatch(
            ENDPOINT_TEXT,
            audio,
            reference_text=text,
            mode=_validate_mode(mode),
            duration_ms=duration_ms,
            language=language,
        )

    async def score_speech(
        self,
        audio: bytes,
        *,
        mode: str = MODE_SPONTANEOUS,
        language: str | None = None,
    ) -> SpeechaceAssessment:
        """``score/speech``: score unscripted audio (no reference text)."""
        duration_ms = audio_duration_ms(audio)
        return await self._dispatch(
            ENDPOINT_SPEECH,
            audio,
            reference_text=None,
            mode=_validate_mode(mode),
            duration_ms=duration_ms,
            language=language,
        )

    async def assess(
        self,
        audio: bytes,
        *,
        reference_text: str | None = None,
        mode: str = MODE_SCRIPTED,
        end_of_session: bool = False,
        language: str | None = None,
    ) -> SpeechaceAssessment:
        """Score one recording on the endpoint the roadmap assigns to it."""
        resolved_mode = _validate_mode(mode)
        duration_ms = audio_duration_ms(audio)
        endpoint = self.endpoint_for(
            mode=resolved_mode,
            duration_ms=duration_ms,
            end_of_session=end_of_session,
            reference_text=reference_text,
        )
        if endpoint == ENDPOINT_TEXT:
            return await self.score_text(
                audio,
                reference_text=str(reference_text or ""),
                mode=resolved_mode,
                language=language,
            )
        return await self.score_speech(audio, mode=resolved_mode, language=language)

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None


def _detail(response: httpx.Response) -> str:
    """Best-effort provider message for a log line (never the audio)."""
    try:
        payload = response.json()
    except ValueError:
        return response.text[:200]
    if isinstance(payload, Mapping):
        for key in ("detail", "error", "message", "message_detail"):
            if key in payload:
                return str(payload[key])[:200]
    return response.text[:200]


def check_payload(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    """Reject a payload the provider marked as an error (T5.2 error mapping).

    The response status of Speechace is unverified (§R1); a documented-looking
    ``status`` field is honoured when present (``success``/``ok``) and any other
    non-empty value becomes an actionable :class:`SpeechaceProviderError`.
    """
    status = str(payload.get("status") or payload.get("Status") or "").strip().casefold()
    if status and status not in {"success", "ok"}:
        detail = (
            payload.get("detail")
            or payload.get("error")
            or payload.get("message")
            or payload.get("message_detail")
            or "no detail"
        )
        raise SpeechaceProviderError(f"Speechace answered status {status!r}: {detail}")
    return payload


def _quota_remaining(payload: Mapping[str, Any]) -> int | None:
    value = _find(payload, ("quota_remaining", "quota_remaining_units"))
    number = _number(value)
    return None if number is None else int(number)


def build_client(
    settings: ExtSettings | None = None,
    *,
    language: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    base_url: str | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> SpeechaceClient:
    """The configured client — refuses to run unless the ``ultra`` flag is on."""
    ensure_speechace_enabled(_active_profile(settings))
    return SpeechaceClient.from_settings(
        settings,
        language=language,
        transport=transport,
        base_url=base_url,
        clock=clock,
    )


# --------------------------------------------------------------------------- #
# Tolerant payload accessors (the real shape is unverified, §R1/ADR-020)
# --------------------------------------------------------------------------- #
def _number(value: Any) -> float | None:
    """A finite float from a JSON number or numeric string, else ``None``."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(str(value)) if not isinstance(value, (int, float)) else float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _score(value: Any) -> float | None:
    """A 0-100 provider score, clamped, else ``None``."""
    number = _number(value)
    if number is None:
        return None
    return round(max(0.0, min(100.0, number)), 4)


def _measure(value: Any) -> float | None:
    """A non-negative measured metric (rates, pauses), else ``None``."""
    number = _number(value)
    if number is None or number < 0:
        return None
    return round(number, 4)


def _key(value: Any) -> str:
    """Case/punctuation-insensitive key of a provider field or enum value."""
    return re.sub(r"[^a-z0-9]", "", str(value).casefold())


def _direct(node: Any, names: Sequence[str]) -> Any:
    """The value of the first *direct* key of ``node`` matching any normalised name."""
    if not isinstance(node, Mapping):
        return None
    targets = {_key(name) for name in names}
    for raw_key, value in node.items():
        if isinstance(raw_key, str) and _key(raw_key) in targets:
            return value
    return None


def _find(node: Any, names: Sequence[str], *, depth: int = 3) -> Any:
    """Recursively find a field by name inside mappings (lists are not entered)."""
    if depth < 0:
        return None
    found = _direct(node, names)
    if found is not None:
        return found
    if isinstance(node, Mapping):
        for value in node.values():
            nested = _find(value, names, depth=depth - 1)
            if nested is not None:
                return nested
    return None


def _find_score(node: Any, names: Sequence[str]) -> float | None:
    return _score(_find(node, names))


def _find_measure(node: Any, names: Sequence[str]) -> float | None:
    return _measure(_find(node, names))


def _find_text(node: Any, names: Sequence[str]) -> str | None:
    value = _find(node, names)
    text = str(value or "").strip()
    return text or None


def _find_sequence(node: Any, names: Sequence[str]) -> Sequence[Any] | None:
    value = _find(node, names)
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return value
    return None


def _find_bool(node: Any, names: Sequence[str]) -> bool:
    value = _find(node, names)
    if isinstance(value, bool):
        return value
    return str(value or "").strip().casefold() in {"true", "1", "yes"}


def _metric(node: Any, names: Sequence[str]) -> float | None:
    """A named 0-100 metric: direct scalar, an overall sub-field, or nested."""
    value = _direct(node, names)
    if isinstance(value, Mapping):
        for sub in ("overall_score", "score", "quality_score", "overall", "value"):
            candidate = _direct(value, (sub,))
            score = _score(candidate)
            if score is not None:
                return score
        value = None
    score = _score(value)
    if score is not None:
        return score
    return _find_score(node, names)


def score_root(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    """The score object of a payload (``text_score`` / ``speech_score`` …)."""
    for name in ("text_score", "speech_score", "result", "score"):
        node = _direct(payload, (name,))
        if isinstance(node, Mapping):
            return node
    return payload


def _cefr_band(value: Any) -> str | None:
    text = str(value or "").strip().upper()
    return text if text in CEFR_BANDS else None


def _find_cefr(root: Any) -> str | None:
    """The CEFR band of the payload (the schema stores a band such as ``"B2"``)."""
    node = _direct(root, _CEFR_NAMES)
    if node is None:
        node = _find(root, _CEFR_NAMES)
    if isinstance(node, str):
        return _cefr_band(node)
    if isinstance(node, Mapping):
        for key in ("cefr", "cefr_level", "band", "overall", "value", "label"):
            band = _cefr_band(_direct(node, (key,)))
            if band is not None:
                return band
        for value in node.values():
            band = _cefr_band(value) if isinstance(value, str) else None
            if band is not None:
                return band
    return None


_PAUSE_START_NAMES = ("start_ms", "start", "start_ts", "start_time", "pause_start", "begin", "offset")
_PAUSE_DURATION_NAMES = ("duration_ms", "duration", "pause_length", "length", "length_ms")


@dataclass(frozen=True, slots=True)
class Pause:
    """One pause of ``prosody.all_pause_list`` (canonical milliseconds)."""

    start_ms: int
    duration_ms: int

    def as_dict(self) -> dict[str, int]:
        return {"start_ms": self.start_ms, "duration_ms": self.duration_ms}


def _pause_entries(root: Any) -> tuple[Pause, ...]:
    """``all_pause_list`` → canonical milliseconds.

    K2 §2.4 documents the list in **10 ms intervals**, so a bare
    ``{"start": 120, "duration": 25}`` is 1200 ms/250 ms; a payload that already
    spells ``start_ms``/``duration_ms`` is taken literally.
    """
    entries = _find_sequence(root, ("all_pause_list", "allpauselist", "pause_list", "pauses"))
    pauses: list[Pause] = []
    for entry in entries or ():
        if not isinstance(entry, Mapping):
            continue
        start = _number(_direct(entry, _PAUSE_START_NAMES))
        duration = _number(_direct(entry, _PAUSE_DURATION_NAMES))
        if start is None or duration is None:
            continue
        scale = 1 if any("ms" in _key(name) for name in entry) else PAUSE_UNIT_MS
        start_ms = int(round(start * scale))
        duration_ms = int(round(duration * scale))
        if start_ms < 0 or duration_ms < 0:
            continue
        pauses.append(Pause(start_ms=start_ms, duration_ms=duration_ms))
    return tuple(pauses)


def _syllable_stress(root: Any) -> float | None:
    """Mean ``stress_score`` of ``syllable_score_list`` (overall fallback)."""
    syllables = _find_sequence(
        root, ("syllable_score_list", "syllables", "syllable_list")
    )
    values: list[float] = []
    for entry in syllables or ():
        if not isinstance(entry, Mapping):
            continue
        score = _score(_direct(entry, ("stress_score", "stress")))
        if score is not None:
            values.append(score)
    if not values:
        return None
    return round(sum(values) / len(values), 4)


def _heard_alternative(raw_phone: Mapping[str, Any], expected: str) -> str | None:
    """The most likely *different* heard phone of ``sound_most_like``, if any."""
    candidates = _find_sequence(
        raw_phone, ("sound_most_like", "nbest_phonemes", "heard", "sound_like")
    )
    best_score = -1.0
    best_symbol: str | None = None
    expected_base = taxonomy_map.base_phoneme(expected)
    for candidate in candidates or ():
        if isinstance(candidate, Mapping):
            symbol = str(
                _direct(candidate, ("phone", "phoneme", "sound_most_like", "symbol", "heard"))
                or ""
            ).strip()
            score = _score(_direct(candidate, ("score", "quality_score", "confidence")))
        else:
            symbol = str(candidate or "").strip()
            score = None
        if not symbol:
            continue
        value = 0.0 if score is None else score
        if taxonomy_map.base_phoneme(symbol) == expected_base:
            continue
        if value > best_score:
            best_score = value
            best_symbol = symbol
    return best_symbol


def _phoneme_matches(raw_word: Mapping[str, Any]) -> tuple[taxonomy_map.PhonemeMatch, ...]:
    entries = _find_sequence(
        raw_word, ("phone_score_list", "phonemes", "phone_list", "phones", "phone_scores")
    )
    matches: list[taxonomy_map.PhonemeMatch] = []
    for raw in entries or ():
        if not isinstance(raw, Mapping):
            continue
        expected = str(
            _direct(raw, ("phone", "phoneme", "symbol", "expected_phoneme", "ipa")) or ""
        ).strip()
        if not expected:
            continue
        score = _metric(raw, ("quality_score", "score", "accuracy_score", "phone_score"))
        matches.append(
            taxonomy_map.PhonemeMatch(
                expected=expected,
                heard=_heard_alternative(raw, expected),
                # A phone the provider did not score carries no error evidence.
                score=100.0 if score is None else score,
            )
        )
    return tuple(matches)


def _word_entries(root: Any) -> Sequence[Any]:
    return _find_sequence(root, ("word_score_list", "words", "word_list")) or ()


def _word_assessment(
    raw: Mapping[str, Any],
) -> tuple[dict[str, Any], taxonomy_map.WordObservation] | None:
    text = str(_direct(raw, ("word", "text", "token")) or "").strip()
    if not text:
        return None
    matches = _phoneme_matches(raw)
    accuracy = _metric(raw, ("quality_score", "accuracy_score", "word_score", "score"))
    if accuracy is None:
        accuracy = sum(match.score for match in matches) / len(matches) if matches else 0.0
    word_error = normalize.error_type(_direct(raw, ("error_type", "pronunciation_error_type")))
    unexpected = _find_bool(raw, ("unexpected_break",))
    missing = _find_bool(raw, ("missing_break",))
    monotone = _find_bool(raw, ("monotone",))
    word = text[: taxonomy_map.MAX_WORD_CHARS]
    assessment: dict[str, Any] = {
        "word": word,
        "accuracy_score": round(accuracy, 4),
        "error_type": word_error,
        # Speechace word timings are unverified (§R1): no offset is invented.
        "offset_ms": None,
        "duration_ms": None,
        "phonemes": [
            {
                "phoneme": match.expected[:40],
                "score": round(match.score, 4),
                "expected": True,
                "heard": None if match.heard is None else match.heard[:40],
            }
            for match in matches
        ],
    }
    observation = taxonomy_map.WordObservation(
        word=word,
        accuracy=accuracy,
        phonemes=matches,
        error_type=word_error,
        unexpected_break=unexpected,
        missing_break=missing,
        monotone=monotone,
    )
    return assessment, observation


@dataclass(frozen=True, slots=True)
class SpeechaceNormalized:
    """Canonical evidence plus the Speechace-only fields of one assessment."""

    evidence: dict[str, Any]
    cefr_score: str | None
    articulation_rate: float | None
    mean_length_run: float | None
    stress_score: float | None
    pitch_range: float | None
    pauses: tuple[Pause, ...]
    endpoint: str
    model: str

    def sidecar(self) -> dict[str, Any]:
        """The ``ep.utterances.speechace_json`` payload of §3.5."""
        return {
            "engine": ENGINE,
            "model": self.model,
            "endpoint": self.endpoint,
            "cefr_score": self.cefr_score,
            "evidence": self.evidence,
            "fluency": {
                "articulation_rate": self.articulation_rate,
                "mean_length_run": self.mean_length_run,
                "all_pause_list": [pause.as_dict() for pause in self.pauses],
            },
            "prosody": {
                "stress_score": self.stress_score,
                "pitch_range": self.pitch_range,
            },
        }

    def persist_values(self) -> dict[str, Any]:
        """The columns of ``ep.utterances`` (§3.5) this evidence fills."""
        return {
            "speechace_json": self.sidecar(),
            "articulation_rate": self.articulation_rate,
            "mean_length_run": self.mean_length_run,
        }


def _prosody(
    root: Any,
    observations: Sequence[taxonomy_map.WordObservation],
    *,
    stress_score: float | None,
    pitch_range: float | None,
    pauses: tuple[Pause, ...],
) -> dict[str, Any] | None:
    """``acoustic_evidence.prosody`` — or ``None`` when the payload has no intonation."""
    unexpected = _find_bool(root, ("unexpected_break",))
    missing = _find_bool(root, ("missing_break",))
    monotone = _find_bool(root, ("monotone",))
    unexpected = unexpected or any(item.unexpected_break for item in observations)
    missing = missing or any(item.missing_break for item in observations)
    monotone = monotone or any(item.monotone for item in observations)
    if not any((unexpected, missing, monotone, stress_score, pitch_range, pauses)):
        return None
    return {
        "unexpected_break": bool(unexpected),
        "missing_break": bool(missing),
        "monotone": bool(monotone),
        "stress_score": stress_score,
        "pitch_range": pitch_range,
        "all_pause_list": [pause.as_dict() for pause in pauses] or None,
    }


def normalize_assessment(
    assessment: SpeechaceAssessment,
    *,
    utterance_id: Any,
    mode: str | None = None,
    reference_text: str | None = None,
) -> SpeechaceNormalized:
    """Normalise one Speechace response into the canonical ``acoustic_evidence``.

    The evidence is validated against the generated contract model by
    :func:`app.ext.capt.normalize.validate_evidence` (T5.1), so a payload that
    does not satisfy §4.1 never reaches a caller.  ``mode`` defaults to the mode
    recorded on the assessment; ``reference_text`` is only stored for the
    ``score/text`` endpoint (``score/speech`` never graded against it).
    """
    resolved_mode = _validate_mode(mode or assessment.mode)
    root = score_root(assessment.payload)
    words: list[dict[str, Any]] = []
    observations: list[taxonomy_map.WordObservation] = []
    for raw in _word_entries(root):
        if not isinstance(raw, Mapping):
            continue
        built = _word_assessment(raw)
        if built is None:
            continue
        word, observation = built
        words.append(word)
        observations.append(observation)
    accuracy = _metric(
        root, ("quality_score", "accuracy_score", "pronunciation_score", "pron_score")
    )
    if accuracy is None:
        accuracy = (
            sum(word["accuracy_score"] for word in words) / len(words) if words else None
        )
    if accuracy is None:
        raise SpeechaceNormalizationError(
            "the Speechace payload carries no pronunciation score (T5.2); the response "
            "shape is unverified (§R1/ADR-020) — keep the raw payload for diagnosis"
        )
    fluency = _metric(root, ("fluency_score", "fluency", "disfluency_score"))
    intonation = _metric(
        root, ("intonation_score", "prosody_score", "intonation", "intonation_quality_score")
    )
    articulation_rate = _find_measure(root, ("articulation_rate", "articulationrate"))
    mean_length_run = _find_measure(root, ("mean_length_run", "meanlengthrun"))
    stress_score = _find_score(root, ("stress_score", "stressscore")) or _syllable_stress(root)
    pitch_range = _find_measure(root, ("pitch_range", "pitchrange", "pitch_range_hz"))
    pauses = _pause_entries(root)
    cefr_score = _find_cefr(root)
    reference = (
        str(reference_text or "").strip() if assessment.endpoint == ENDPOINT_TEXT else ""
    )
    payload = {
        "engine": ENGINE,
        "utterance_id": str(utterance_id),
        "mode": resolved_mode,
        "reference_text": reference or None,
        "audio_duration_ms": int(max(assessment.duration_ms, 0)),
        "overall": {
            "accuracy_score": round(accuracy, 4),
            "fluency_score": fluency,
            "completeness_score": _metric(root, ("completeness_score", "completeness")),
            "prosody_score": intonation,
            "pron_score": _metric(root, ("pron_score", "pronunciation_overall_score")),
            "cefr_score": cefr_score,
            "expected_score": None,
        },
        "prosody": _prosody(
            root,
            observations,
            stress_score=stress_score,
            pitch_range=pitch_range,
            pauses=pauses,
        ),
        "words": words,
        "deviations": taxonomy_map.deviations(observations),
    }
    try:
        evidence = normalize.validate_evidence(payload)
    except CaptNormalizationError as error:
        raise SpeechaceNormalizationError(
            "the Speechace payload does not satisfy the canonical acoustic_evidence "
            f"contract: {error}"
        ) from error
    return SpeechaceNormalized(
        evidence=evidence,
        cefr_score=cefr_score,
        articulation_rate=articulation_rate,
        mean_length_run=mean_length_run,
        stress_score=stress_score,
        pitch_range=pitch_range,
        pauses=pauses,
        endpoint=assessment.endpoint,
        model=assessment.model,
    )


# --------------------------------------------------------------------------- #
# The usage ledger (one row per request, unit ``units_15s``, fixed plan)
# --------------------------------------------------------------------------- #
async def record_speechace_usage(
    assessment: SpeechaceAssessment,
    *,
    config: SpeechaceConfig | None = None,
    session_id: uuid.UUID | str | None = None,
    session: AsyncSession | None = None,
    ts: datetime | None = None,
) -> int:
    """Write the ``ep.provider_usage`` row of one Speechace request (T2.3, T5.2).

    The plan is a fixed monthly subscription, so ``cost_usd`` is zero and the row
    records the **15-second units** the request consumed; the subscription is
    tracked outside the ledger (see ``estimate_cost_usd``, which refuses
    ``capt_cefr``).  One HTTP request is one row.
    """
    resolved = config or SpeechaceConfig.from_settings()
    units = max(int(assessment.units_15s), 0)
    return await record_usage(
        provider=resolved.provider,
        model=resolved.model,
        unit=UNIT,
        qty=units,
        cost_usd=Decimal(0),
        latency_ms=assessment.latency_ms,
        session_id=session_id,
        profile=SPEECHACE_PROFILE,
        meta={
            "engine": ENGINE,
            "endpoint": assessment.endpoint,
            "mode": assessment.mode,
            "unit_seconds": resolved.unit_seconds,
            "qty_seconds": round(assessment.duration_ms / 1000.0, 3),
            "plan_usd_per_month": float(resolved.cost_usd_per_month),
        },
        session=session,
        ts=ts or utcnow(),
    )


# --------------------------------------------------------------------------- #
# Persistence of the evidence (§3.5 columns; worker seam of T5.1)
# --------------------------------------------------------------------------- #
async def persist_speechace(
    session: AsyncSession,
    utterance_id: uuid.UUID,
    normalized: SpeechaceNormalized,
) -> bool:
    """Write ``speechace_json`` + the two fluency columns, once per utterance.

    Mirrors the ``capt`` worker of T5.1: the conditional ``UPDATE`` keeps a
    duplicate delivery from overwriting evidence (``speechace_json IS NULL``).
    The caller owns the transaction and commits before publishing any event.
    """
    statement = (
        update(Utterance)
        .where(Utterance.id == utterance_id, Utterance.speechace_json.is_(None))
        .values(**normalized.persist_values())
    )
    result = await session.execute(statement)
    return getattr(result, "rowcount", 0) == 1


# --------------------------------------------------------------------------- #
# Application entry point (the orchestration T6.3/T5.2 worker will call)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class SpeechaceEvaluation:
    """One scored recording: canonical evidence plus the cost/latency record."""

    evidence: dict[str, Any]
    normalized: SpeechaceNormalized
    assessment: SpeechaceAssessment
    latency_ms: int
    usage_ids: tuple[int, ...] = ()

    @property
    def utterance_id(self) -> str:
        return str(self.evidence.get("utterance_id", ""))


async def evaluate(
    audio: bytes,
    *,
    reference_text: str | None = None,
    mode: str = MODE_SCRIPTED,
    end_of_session: bool = False,
    utterance_id: uuid.UUID | str | None = None,
    language: str | None = None,
    client: SpeechaceClient | None = None,
    session: AsyncSession | None = None,
    session_id: uuid.UUID | str | None = None,
    record: bool = True,
    profile: str | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> SpeechaceEvaluation:
    """Score one recording (T5.2): flag/cap gate → provider → evidence → ledger.

    ``client``/``session`` are injectable for tests.  The gate runs **before** the
    paid request: when ``record`` is true the ``ultra`` flag and the monthly cap
    of the optional providers are checked first (T2.3), so a disabled profile
    never spends and never writes a ledger row.
    """
    resolved_id = utterance_id or uuid.uuid4()
    provider = client or build_client()
    owns_client = client is None
    try:
        if record:
            await ensure_speechace_allowed(profile=profile, session=session)
        started = clock()
        assessment = await provider.assess(
            audio,
            reference_text=reference_text,
            mode=mode,
            end_of_session=end_of_session,
            language=language,
        )
        normalized = normalize_assessment(
            assessment,
            utterance_id=resolved_id,
            mode=mode,
            reference_text=reference_text,
        )
        latency_ms = int((clock() - started) * 1000.0)
        usage_ids: tuple[int, ...] = ()
        if record:
            usage_ids = (
                await record_speechace_usage(
                    assessment,
                    config=provider.config,
                    session_id=session_id,
                    session=session,
                ),
            )
        return SpeechaceEvaluation(
            evidence=normalized.evidence,
            normalized=normalized,
            assessment=assessment,
            latency_ms=latency_ms,
            usage_ids=usage_ids,
        )
    finally:
        if owns_client:
            await provider.aclose()


# --------------------------------------------------------------------------- #
# §R4.4: the golden-set evaluator (eval side; never imported by app code paths)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class EvaluationSample:
    """One recorded golden-set sample the evaluator can score."""

    id: str
    reference_text: str
    audio: bytes
    duration_ms: int


@dataclass(frozen=True, slots=True)
class SampleRun:
    """What one golden-set sample produced."""

    id: str
    reference_text: str
    evidence: dict[str, Any]
    latency_ms: int
    units_15s: int
    findings: tuple[dict[str, str], ...]


@dataclass(frozen=True, slots=True)
class EvaluationRun:
    """The Speechace side of the §R4.4 comparison."""

    samples: tuple[SampleRun, ...]
    units_15s: int

    @property
    def findings(self) -> list[dict[str, str]]:
        return [finding for sample in self.samples for finding in sample.findings]

    @property
    def latencies(self) -> list[int]:
        return [sample.latency_ms for sample in self.samples]


def findings_from_evidence(sample_id: str, evidence: Mapping[str, Any]) -> list[dict[str, str]]:
    """The findings a normalised ``acoustic_evidence`` payload supports.

    The same shape ``eval/eval_capt.py`` scores against the manifest annotations
    (one finding = one ``taxonomy`` on one ``word`` of one sample).
    """
    findings: list[dict[str, str]] = []
    for deviation in evidence.get("deviations") or ():
        if not isinstance(deviation, Mapping):
            continue
        findings.append(
            {
                "sample_id": sample_id,
                "taxonomy": str(deviation.get("taxonomy", "")),
                "word": str(deviation.get("word", "")),
            }
        )
    return findings


async def evaluate_samples(
    samples: Sequence[EvaluationSample],
    *,
    client: SpeechaceClient,
    max_units: int | None = None,
    end_of_session: bool = False,
) -> EvaluationRun:
    """Score every recorded sample, refusing to exceed the unit budget first."""
    planned = sum(units_for(sample.duration_ms) for sample in samples)
    if max_units is not None and planned > max_units:
        raise SpeechaceBudgetError(
            f"the golden-set run needs {planned} units of {UNIT_SECONDS} s but the budget is "
            f"{max_units}; the fixed plan bills per unit (K2 §2.4) — raise --max-units"
        )
    results: list[SampleRun] = []
    units = 0
    for sample in samples:
        assessment = await client.assess(
            sample.audio,
            reference_text=sample.reference_text,
            mode=MODE_SCRIPTED,
            end_of_session=end_of_session,
        )
        normalized = normalize_assessment(
            assessment,
            utterance_id=uuid.uuid4(),
            reference_text=sample.reference_text,
        )
        units += assessment.units_15s
        if max_units is not None and units > max_units:
            raise SpeechaceBudgetError(
                f"the run already spent {units} units of {UNIT_SECONDS} s, above the "
                f"budget of {max_units} (K2 §2.4)"
            )
        results.append(
            SampleRun(
                id=sample.id,
                reference_text=sample.reference_text,
                evidence=normalized.evidence,
                latency_ms=assessment.latency_ms,
                units_15s=assessment.units_15s,
                findings=tuple(
                    findings_from_evidence(sample.id, normalized.evidence)
                ),
            )
        )
    return EvaluationRun(samples=tuple(results), units_15s=units)


def percentiles(samples_ms: Sequence[int]) -> dict[str, float]:
    """Nearest-rank p50/p95 of the measured latencies (same rule as T5.1)."""
    if not samples_ms:
        return {"p50": 0.0, "p95": 0.0}
    ordered = sorted(int(value) for value in samples_ms)

    def nearest_rank(pct: float) -> float:
        index = max(0, min(len(ordered) - 1, int(round(pct * len(ordered) + 0.5)) - 1))
        return float(ordered[index])

    return {"p50": nearest_rank(0.50), "p95": nearest_rank(0.95)}


def _unique_findings(findings: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    unique: dict[tuple[str, str, str], dict[str, str]] = {}
    for finding in findings:
        sample_id = str(finding.get("sample_id", "")).strip()
        taxonomy = str(finding.get("taxonomy", "")).strip()
        word = str(finding.get("word", "")).strip().lower()
        if not sample_id or not taxonomy or not word:
            continue
        unique.setdefault(
            (sample_id, taxonomy, word),
            {"sample_id": sample_id, "taxonomy": taxonomy, "word": word},
        )
    return list(unique.values())


def score_findings(
    findings: Sequence[Mapping[str, Any]],
    annotations: Sequence[Mapping[str, Any]],
) -> dict[str, object]:
    """Detection rate and precision against the manifest annotations (§R4.3).

    Same formula as ``eval/eval_capt.py::score`` (T5.1).  It is reproduced here so
    the app package never imports the eval scripts; the two must agree.
    """
    truth = {
        (
            str(annotation.get("sample_id", "")),
            str(annotation.get("taxonomy", "")),
            str(annotation.get("word", "")).strip().lower(),
        )
        for annotation in annotations
        if annotation.get("sample_id") and annotation.get("taxonomy") and annotation.get("word")
    }
    unique = _unique_findings(findings)
    hits = 0
    false_positives = 0
    for finding in unique:
        key = (finding["sample_id"], finding["taxonomy"], finding["word"])
        if key in truth:
            hits += 1
        else:
            false_positives += 1
    detection = hits / len(truth) if truth else 0.0
    precision = hits / (hits + false_positives) if hits + false_positives else 0.0
    return {
        "annotated": len(truth),
        "findings": len(unique),
        "hits": hits,
        "false_positives": false_positives,
        "detection_rate": round(detection, 4),
        "precision": round(precision, 4),
    }


def gate(report: Mapping[str, Any]) -> dict[str, Any]:
    """The §R4.4 detection gate; a run without samples is ``SKIP``, never 0%."""
    evaluated = int(report.get("evaluated") or 0)
    if evaluated <= 0:
        return {
            "passed": None,
            "reason": (
                "no assessed sample yet: the H1 recordings (ROADMAP §8) are the human "
                "blocker — run the live evaluator when they exist"
            ),
        }
    failures: list[str] = []
    detection = report.get("detection_rate")
    if not isinstance(detection, (int, float)) or float(detection) < DETECTION_TARGET:
        failures.append(f"detection_rate {detection} < {DETECTION_TARGET}")
    return {
        "passed": not failures,
        "failures": failures,
        "detection_target": DETECTION_TARGET,
    }


def build_report(
    run: EvaluationRun,
    *,
    annotations: Sequence[Mapping[str, Any]],
    mode: str = "live",
    manifest_version: int | None = None,
    config: SpeechaceConfig | None = None,
) -> dict[str, Any]:
    """Shape the Speechace JSON report consumed by the §R4.4 comparison."""
    resolved = config or SpeechaceConfig.from_settings()
    score = score_findings(run.findings, annotations)
    latency = percentiles(run.latencies)
    report: dict[str, Any] = {
        "evaluator": ENGINE,
        "mode": mode,
        "manifest_version": manifest_version,
        "samples": len(run.samples),
        "evaluated": len(run.samples),
        **score,
        "latency_ms": {
            **latency,
            "samples": len(run.latencies),
            "mean": (
                round(sum(run.latencies) / len(run.latencies), 1) if run.latencies else 0.0
            ),
        },
        "units_15s": run.units_15s,
        "cost": {
            "billing": "fixed_monthly",
            "usd_per_month": float(resolved.cost_usd_per_month),
            "units_15s": run.units_15s,
            "marginal_usd": 0.0,
            "note": (
                "fixed plan of §3.6: the ledger records units_15s with cost_usd=0 (T2.3)"
            ),
        },
        "thresholds": {"detection_rate": DETECTION_TARGET},
        "per_sample": [
            {
                "id": sample.id,
                "reference_text": sample.reference_text,
                "latency_ms": sample.latency_ms,
                "units_15s": sample.units_15s,
                "overall": sample.evidence.get("overall"),
                "prosody": sample.evidence.get("prosody"),
                "deviations": sample.evidence.get("deviations"),
            }
            for sample in run.samples
        ],
    }
    report["gate"] = gate(report)
    return report


# --------------------------------------------------------------------------- #
# §R4.4: Azure × Speechace comparison and worksheet
# --------------------------------------------------------------------------- #
_EVALUATOR_ENGINES = {"capt": "azure", "azure": "azure", "speechace": "speechace"}


@dataclass(frozen=True, slots=True)
class EngineReport:
    """One engine's golden-set run, normalised for the comparison table."""

    engine: str
    evaluated: int
    detection_rate: float | None = None
    precision: float | None = None
    latency_p50_ms: float | None = None
    cost_label: str = ""
    source: str = ""

    @property
    def has_evidence(self) -> bool:
        return self.evaluated > 0 and self.detection_rate is not None


def _latency_p50(payload: Mapping[str, Any]) -> float | None:
    for name in ("take_latency_ms", "latency_ms"):
        block = payload.get(name)
        if isinstance(block, Mapping):
            value = block.get("p50")
            number = _number(value)
            if number is not None:
                return number
    return None


def _cost_label(payload: Mapping[str, Any], *, engine: str) -> str:
    block = payload.get("cost")
    if not isinstance(block, Mapping):
        return ""
    if engine == ENGINE:
        usd = _number(block.get("usd_per_month"))
        units = _number(block.get("units_15s"))
        if usd is None:
            return "plano fixo"
        units_text = "" if units is None else f" · {int(units)} unidades de 15 s"
        return f"US$ {usd:.2f}/mês fixo{units_text}"
    spent = _number(block.get("spent_usd"))
    hourly = _number(block.get("usd_per_hour"))
    if spent is None:
        return "—"
    rate = "" if hourly is None else f" (lista US$ {hourly:.2f}/h)"
    return f"US$ {spent:.4f}{rate}"


def engine_report(
    payload: Mapping[str, Any], *, source: str = ""
) -> EngineReport:
    """Read a report JSON (``eval_capt`` or :func:`build_report`) as a comparison side."""
    evaluator = str(payload.get("evaluator") or payload.get("engine") or "").strip().lower()
    engine = _EVALUATOR_ENGINES.get(evaluator, evaluator or "unknown")
    detection = _number(payload.get("detection_rate"))
    precision = _number(payload.get("precision"))
    evaluated_value = _number(payload.get("evaluated"))
    return EngineReport(
        engine=engine,
        evaluated=int(evaluated_value or 0),
        detection_rate=None if detection is None else round(detection, 4),
        precision=None if precision is None else round(precision, 4),
        latency_p50_ms=_latency_p50(payload),
        cost_label=_cost_label(payload, engine=engine),
        source=source,
    )


def load_engine_report(path: Path | str) -> EngineReport:
    """Read one JSON report from disk (zero cost, no provider)."""
    source = Path(path)
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise SpeechaceConfigurationError(
            f"cannot read the report {source}: {error}"
        ) from error
    if not isinstance(payload, Mapping):
        raise SpeechaceConfigurationError(f"the report {source} is not a JSON object")
    return engine_report(payload, source=str(source))


@dataclass(frozen=True, slots=True)
class Comparison:
    """The Azure × Speechace comparison of §R4.4 and its recommendation."""

    azure: EngineReport | None
    speechace: EngineReport | None
    detection_delta_pp: float | None
    recommendation: str
    rationale: str

    @property
    def complete(self) -> bool:
        return bool(self.azure and self.speechace and self.azure.has_evidence and self.speechace.has_evidence)

    def rows(self) -> list[dict[str, Any]]:
        """One row per engine that has a report (table order: Azure, Speechace)."""
        rows: list[dict[str, Any]] = []
        for report in (self.azure, self.speechace):
            if report is None:
                continue
            rows.append(
                {
                    "engine": report.engine,
                    "evaluated": report.evaluated,
                    "detection_rate": report.detection_rate,
                    "precision": report.precision,
                    "latency_p50_ms": report.latency_p50_ms,
                    "cost": report.cost_label or "—",
                    "source": report.source or "—",
                }
            )
        return rows

    def as_dict(self) -> dict[str, Any]:
        return {
            "azure": None
            if self.azure is None
            else {
                "evaluated": self.azure.evaluated,
                "detection_rate": self.azure.detection_rate,
                "precision": self.azure.precision,
                "latency_p50_ms": self.azure.latency_p50_ms,
                "cost": self.azure.cost_label,
            },
            "speechace": None
            if self.speechace is None
            else {
                "evaluated": self.speechace.evaluated,
                "detection_rate": self.speechace.detection_rate,
                "precision": self.speechace.precision,
                "latency_p50_ms": self.speechace.latency_p50_ms,
                "cost": self.speechace.cost_label,
            },
            "detection_delta_pp": self.detection_delta_pp,
            "recommendation": self.recommendation,
            "rationale": self.rationale,
            "complete": self.complete,
        }


def build_comparison(
    azure: EngineReport | None, speechace: EngineReport | None
) -> Comparison:
    """Compare the two engines and decide whether Speechace is worth keeping.

    The recommendation is a documented **eval heuristic**, not a product
    threshold: Speechace earns a ``keep`` only when it (a) still passes the 70%
    detection gate of §R4.3 and (b) beats Azure by at least
    :data:`KEEP_MIN_DETECTION_GAIN_PP` on the same golden set.  Until both reports
    carry evidence the answer is ``undetermined`` — never a fabricated number.
    """
    if azure is None or speechace is None:
        missing = "Speechace" if speechace is None else "Azure"
        return Comparison(
            azure=azure,
            speechace=speechace,
            detection_delta_pp=None,
            recommendation="undetermined",
            rationale=(
                f"falta o relatório do {missing} no golden set; sem as gravações da H1 "
                "(ROADMAP §8) não há comparação possível"
            ),
        )
    if not azure.has_evidence or not speechace.has_evidence:
        return Comparison(
            azure=azure,
            speechace=speechace,
            detection_delta_pp=None,
            recommendation="undetermined",
            rationale=(
                "um dos relatórios não avaliou nenhuma amostra; o gate fica SKIP e nunca "
                "0% (ROADMAP §R4.4)"
            ),
        )
    assert azure.detection_rate is not None and speechace.detection_rate is not None
    delta = round((speechace.detection_rate - azure.detection_rate) * 100, 1)
    passes_target = speechace.detection_rate >= DETECTION_TARGET
    if passes_target and delta >= KEEP_MIN_DETECTION_GAIN_PP:
        return Comparison(
            azure=azure,
            speechace=speechace,
            detection_delta_pp=delta,
            recommendation="keep",
            rationale=(
                f"o Speechace deteta {delta:+.1f} p.p. acima do Azure e ainda passa o alvo "
                f"de {DETECTION_TARGET:.0%}; o custo fixo de "
                f"{speechace.cost_label or 'US$ 125/mês'} passa a ser justificável em §R4.4"
            ),
        )
    reason = (
        "não passa o alvo de deteção de 70%"
        if not passes_target
        else f"ganha apenas {delta:+.1f} p.p. sobre o Azure"
    )
    return Comparison(
        azure=azure,
        speechace=speechace,
        detection_delta_pp=delta,
        recommendation="drop",
        rationale=(
            f"desligar: o Speechace {reason} no mesmo golden set; o plano fixo de "
            f"{speechace.cost_label or 'US$ 125/mês'} não se justifica (o Azure CAPT de "
            "T5.1 continua a cobrir o eixo objetivo)"
        ),
    )


def _format_rate(rate: float | None) -> str:
    return "pendente" if rate is None else f"{rate * 100:.1f}%"


def _format_latency(value: float | None) -> str:
    return "pendente" if value is None else f"{value:.0f} ms"


def _today(date: str | None = None) -> str:
    return date or datetime.now(UTC).strftime("%d/%m/%Y")


def render_table(comparison: Comparison, *, date: str | None = None) -> str:
    """The §R4.4 markdown table of the two engines (paste-ready rows)."""
    stamp = _today(date)
    lines = [
        "| Data | Motor / perfil | Detecção (>= 70%) | Precisão | p50 | Custo | Fonte |",
        "| :-- | :-- | :-: | :-: | :-: | :-: | :-- |",
    ]
    for row in comparison.rows():
        lines.append(
            f"| {stamp} | {row['engine']} | {_format_rate(row['detection_rate'])} | "
            f"{_format_rate(row['precision'])} | {_format_latency(row['latency_p50_ms'])} | "
            f"{row['cost']} | {row['source']} |"
        )
    if not comparison.rows():
        lines.append(
            f"| {stamp} | azure · capt_primary | pendente | pendente | pendente | "
            "US$ 1,30/h (não verificável em §R1) | sem AZURE_SPEECH_KEY e sem gravações H1 |"
        )
        lines.append(
            f"| {stamp} | speechace · capt_cefr (ultra) | pendente | pendente | pendente | "
            "US$ 125/mês fixo (não verificável em §R1) | sem SPEECHACE_API_KEY e sem gravações H1 |"
        )
    return "\n".join(lines)


def render_worksheet(
    comparison: Comparison | None = None,
    *,
    date: str | None = None,
) -> str:
    """The paste-ready §R4.4 worksheet (table + recommendation + how to measure)."""
    resolved = comparison or build_comparison(None, None)
    lines = [
        "**R4.4 · CAPT: precisão no golden set e comparativo Azure × Speechace** "
        "(T5.1, T5.2)",
        "",
        render_table(resolved, date=date),
        "",
        f"**Recomendação:** `{resolved.recommendation}` — {resolved.rationale}.",
    ]
    if not resolved.complete:
        lines.extend(
            [
                "",
                "**Estado:** medição pendente. O bloqueio é a H1 (ROADMAP §8): nenhuma",
                "gravação existe, e não há `SPEECHACE_API_KEY` nesta máquina (ADR-020).",
            ]
        )
    lines.extend(
        [
            "",
            "**Como medir quando houver chave + gravações:**",
            "",
            "```powershell",
            "# Azure (T5.1), scripted, en-GB + passe en-US de prosódia",
            "python eval/eval_capt.py --live --budget 1.00",
            "",
            "# Speechace (T5.2) — exige perfil ultra; o plano fixo cobra por unidade de 15 s",
            "$env:EP_ACTIVE_PROFILE = 'ultra'   # flags.yaml: capt_cefr só liga no ultra",
            "cd backend",
            "python -m app.ext.capt.speechace --live --max-units 100",
            "",
            "# compara os dois relatórios sem tocar em provedor (custo zero)",
            "python -m app.ext.capt.speechace --azure-report eval/reports/capt_<utc>.json ",
            "    --speechace-report eval/reports/speechace_<utc>.json",
            "```",
        ]
    )
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# The live golden-set run and the CLI
# --------------------------------------------------------------------------- #
def _repo_root() -> Path:
    return Path(ext_config.repo_root())


def _default_report_path() -> Path:
    stamp = utcnow().strftime("%Y%m%dT%H%M%SZ")
    return _repo_root() / "eval" / "reports" / f"speechace_{stamp}.json"


def _write_report(report: Mapping[str, Any], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(report), indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def _load_golden_samples(
    manifest_path: Path | None = None, audio_root: Path | None = None
) -> tuple[tuple[EvaluationSample, ...], list[dict[str, str]], int]:
    """Recorded, scripted golden-set samples + the acoustic annotations (eval side).

    The golden-set manifest is owned by ``eval/common.py`` (T1.2), so it is loaded
    lazily from there instead of re-parsing it in the app package.
    """
    root = str(_repo_root())
    if root not in sys.path:
        sys.path.insert(0, root)
    common = importlib.import_module("eval.common")
    manifest = common.load_manifest(manifest_path)
    resolved_root = _audio_root(audio_root, manifest.audio_root)
    annotations: list[dict[str, str]] = []
    for sample in manifest.samples:
        for error in sample.errors:
            taxonomy = str(getattr(error, "taxonomy", ""))
            if taxonomy not in taxonomy_map.ACOUSTIC_TAXONOMIES:
                continue
            annotations.append(
                {
                    "sample_id": str(sample.id),
                    "taxonomy": taxonomy,
                    "word": str(getattr(error, "word", "")),
                }
            )
    samples: list[EvaluationSample] = []
    for sample in manifest.recorded():
        intended = str(getattr(sample, "intended_text", "") or "").strip()
        if not intended or intended.startswith("("):
            continue
        path = Path(sample.audio_path(resolved_root))
        if not path.is_file():
            continue
        audio = path.read_bytes()
        try:
            duration_ms = audio_duration_ms(audio)
        except SpeechaceAudioError as error:
            logger.warning("speechace eval: skipping %s: %s", sample.id, error)
            continue
        samples.append(
            EvaluationSample(
                id=str(sample.id),
                reference_text=intended,
                audio=audio,
                duration_ms=duration_ms,
            )
        )
    return tuple(samples), annotations, int(getattr(manifest, "version", 0))


def _audio_root(audio_root: Path | None, declared: str) -> Path:
    """Where the golden WAVs live: an explicit ``--audio-root`` wins (§R4.4).

    The manifest names its folder (``audio_root: golden``) relative to ``eval/``,
    so the default resolves inside the repository instead of the current
    directory; the CLI flag still accepts any path.
    """
    if audio_root is not None:
        return Path(audio_root)
    name = str(declared or "").strip()
    if not name:
        return _repo_root() / "eval" / "golden"
    candidate = Path(name)
    return candidate if candidate.is_absolute() else _repo_root() / "eval" / candidate


def _run_live(args: argparse.Namespace) -> int:
    """``--live``: score the recorded golden set with the real client."""
    try:
        ensure_speechace_enabled()
    except SpeechaceDisabledError as error:
        raise SystemExit(f"Erro: {error} — Solução: EP_ACTIVE_PROFILE=ultra.") from error
    if not get_settings().SPEECHACE_API_KEY:
        raise SystemExit(
            "Erro: --live requer SPEECHACE_API_KEY — Solução: exporte a chave ou use o "
            "worksheet de custo zero."
        )
    max_units = int(getattr(args, "max_units", 0) or 0)
    if max_units <= 0:
        raise SystemExit(
            "Erro: --live do Speechace cobra unidades de 15 s de um plano fixo e não mede "
            "preço por chamada — Solução: passe --max-units N (ex.: 100)."
        )
    samples, annotations, manifest_version = _load_golden_samples(
        getattr(args, "manifest", None), getattr(args, "audio_root", None)
    )
    if not samples:
        raise SystemExit(
            "Erro: --live não tem gravações para avaliar — Solução: grave a H1 (ROADMAP "
            "§8) ou aponte --audio-root para os WAVs."
        )

    async def run() -> EvaluationRun:
        client = build_client()
        try:
            return await evaluate_samples(samples, client=client, max_units=max_units)
        finally:
            await client.aclose()

    evaluation = asyncio.run(run())
    report = build_report(
        evaluation, annotations=annotations, mode="live", manifest_version=manifest_version
    )
    path = _write_report(report, Path(getattr(args, "report", None) or _default_report_path()))
    latency = report["latency_ms"]
    print(
        f"speechace · {report['evaluated']} amostras · deteção "
        f"{_format_rate(_number(report['detection_rate']))} · precisão "
        f"{_format_rate(_number(report['precision']))} · p50 "
        f"{_format_latency(_number(latency['p50']))} · {report['units_15s']} unidades de 15 s"
    )
    print(f"report written to {path}")
    return 0 if report["gate"].get("passed") is not False else 1


def main(argv: list[str] | None = None) -> int:
    """CLI: §R4.4 worksheet/comparison (default) or the live golden-set run."""
    parser = argparse.ArgumentParser(
        description="Speechace v9 · §R4.4 worksheet and Azure × Speechace comparison (T5.2)"
    )
    parser.add_argument(
        "--worksheet",
        action="store_true",
        help="print the paste-ready §R4.4 worksheet (default; zero cost)",
    )
    parser.add_argument("--azure-report", type=Path, default=None)
    parser.add_argument("--speechace-report", type=Path, default=None)
    parser.add_argument("--live", action="store_true", help="score the recorded golden set")
    parser.add_argument("--manifest", type=Path, default=None)
    parser.add_argument("--audio-root", type=Path, default=None)
    parser.add_argument(
        "--max-units",
        type=int,
        default=0,
        help=f"hard cap in units of {UNIT_SECONDS} s for --live (the plan bills per unit)",
    )
    parser.add_argument("--report", type=Path, default=None)
    parser.add_argument("--json", action="store_true", help="print the comparison as JSON")
    args = parser.parse_args(argv)

    if args.live:
        return _run_live(args)

    azure = load_engine_report(args.azure_report) if args.azure_report else None
    speechace = load_engine_report(args.speechace_report) if args.speechace_report else None
    comparison = build_comparison(azure, speechace)
    if args.json:
        print(json.dumps(comparison.as_dict(), indent=2, ensure_ascii=False))
        return 0
    print(render_worksheet(comparison))
    return 0


__all__ = [
    "AUDIO_CONTENT_TYPE",
    "AUDIO_FILENAME",
    "CEFR_BANDS",
    "DEFAULT_BASE_URL",
    "DEFAULT_DIALECT",
    "DETECTION_TARGET",
    "ENDPOINT_SPEECH",
    "ENDPOINT_TEXT",
    "ENGINE",
    "KEEP_MIN_DETECTION_GAIN_PP",
    "LONG_ANSWER_MS",
    "PAUSE_UNIT_MS",
    "SCORE_SPEECH_PATH",
    "SCORE_TEXT_PATH",
    "SPEECHACE_PROFILE",
    "UNIT",
    "UNIT_SECONDS",
    "Comparison",
    "EngineReport",
    "EvaluationRun",
    "EvaluationSample",
    "Pause",
    "SampleRun",
    "SpeechaceAssessment",
    "SpeechaceAudioError",
    "SpeechaceAuthError",
    "SpeechaceBudgetError",
    "SpeechaceConfig",
    "SpeechaceConfigurationError",
    "SpeechaceDisabledError",
    "SpeechaceError",
    "SpeechaceEvaluation",
    "SpeechaceNormalizationError",
    "SpeechaceNormalized",
    "SpeechaceProviderError",
    "SpeechaceRateLimitError",
    "SpeechaceTimeoutError",
    "audio_duration_ms",
    "build_client",
    "build_comparison",
    "build_report",
    "check_payload",
    "choose_endpoint",
    "dialect_for",
    "engine_report",
    "ensure_speechace_allowed",
    "ensure_speechace_enabled",
    "evaluate",
    "evaluate_samples",
    "findings_from_evidence",
    "gate",
    "load_engine_report",
    "main",
    "normalize_assessment",
    "percentiles",
    "persist_speechace",
    "record_speechace_usage",
    "render_table",
    "render_worksheet",
    "score_findings",
    "score_root",
    "speechace_enabled",
    "units_for",
]


if __name__ == "__main__":  # pragma: no cover - CLI entry point (worksheet/comparison)
    raise SystemExit(main())

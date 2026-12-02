"""Azure Speech pronunciation assessment (ROADMAP T5.1, §3.4 step 6, §R1, ADR-019).

Transport
---------
The primary transport is the **speech-to-text REST API for short audio**
(``POST https://{region}.stt.speech.microsoft.com/speech/recognition/conversation/
cognitiveservices/v1``).  §R1 corrected the original premise: the shorter REST
endpoint does accept the ``Pronunciation-Assessment`` header, so the first cut of
T5.1 needs no SDK at all.  The header is base64-encoded JSON built exactly as the
official sample documents it (:func:`build_pronunciation_config` /
:func:`encode_pronunciation_header`):

* ``Granularity: Phoneme``, ``PhonemeAlphabet: IPA``, ``Dimension: Comprehensive``,
  ``GradingSystem: HundredMark``;
* ``EnableMiscue`` and ``EnableProsodyAssessment`` (prosody exists only in
  ``en-US`` — ADR-019 keeps accuracy/fluency on the plan locale and runs prosody as
  a second pass);
* ``NBestPhonemeCount: 5`` — the heard candidates are what the PB→EN taxonomy
  mapper consumes (:mod:`app.ext.capt.taxonomy_map`).

Statements match the official sample's wire form: boolean/number values are
serialised as strings (``"EnableMiscue": "True"``) because that is what the
Microsoft REST sample encodes; JSON booleans are not sent.

The Speech SDK adapter (:class:`AzureSdkAdapter`) is an optional, lazily imported
alternative with the same public contract; when the SDK is not installed
:func:`build_client` returns the REST client (offline CI stays green).

Limits implemented here
-----------------------
* **30 s per request.**  The REST endpoint documents "no more than 30 seconds" for
  pronunciation assessment; longer recordings are segmented by
  :func:`segment_wav` and each segment is assessed separately, its word offsets
  shifted back onto the original timeline by the normaliser.
* **Miscue is a single-request feature.**  In continuous mode (segmented audio)
  ``EnableMiscue`` is off and omission/insertion comparison stays manual —
  :attr:`AzureAssessment.miscue_manual` records that fact.
* **No free hour is invented.**  ``capt_primary`` carries
  ``free_hours_per_month`` and ``flags.yaml`` owns ``azure_tier``; :func:`capt_budget`
  answers whether the next request may run (F0: free hours then refusal; S0: the
  paid add-on) and every request is billed through
  :func:`app.ext.telemetry.usage.record_usage`.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import io
import json
import logging
import math
import os
import re
import tempfile
import time
import uuid
import wave
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Final, Literal, cast

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core import config as ext_config
from app.ext.core.clock import utcnow
from app.ext.core.settings import ExtSettings, get_settings
from app.ext.db.models import ProviderUsage
from app.ext.db.session import session_scope
from app.ext.telemetry import budget as budget_module
from app.ext.telemetry.usage import (
    estimate_cost_usd,
    hourly_rate,
    record_usage,
)
from app.ext.tts.formats import (
    AudioFormatError,
    is_wav_pcm16_16k_mono,
    wav_info,
)

logger = logging.getLogger(__name__)

#: ``config/providers.yaml`` profile of the objective CAPT core (§3.6).
CAPT_PROFILE = "capt_primary"

#: Engine name of the evidence (``acoustic_evidence.engine`` enum, §4.1).
ENGINE = "azure"

#: Project canonical target language (AGENTS.md); the plan locale of the main pass.
DEFAULT_CAPT_LANGUAGE = "en-GB"

#: REST short-audio pronunciation assessment limit (docs: "no more than 30 seconds").
MAX_SEGMENT_MS = 30_000

#: Provider-recommended confidence cut-off for the prosody *break* signals (0.75).
PROSODY_CONFIDENCE_THRESHOLD = 0.75

#: Provider-documented word accuracy below which a word is a mispronunciation.
MISPRONUNCIATION_THRESHOLD = 60.0

#: Documented header values.
GRADING_SYSTEM = "HundredMark"
DIMENSION = "Comprehensive"
GRANULARITIES: tuple[str, ...] = ("Phoneme", "Syllable", "Word", "FullText")
PHONEME_ALPHABETS: tuple[str, ...] = ("IPA", "SAPI")
DIMENSIONS: tuple[str, ...] = ("Basic", "Comprehensive")
GRADING_SYSTEMS: tuple[str, ...] = ("FivePoint", "HundredMark")
ENDPOINT_TEMPLATE = (
    "https://{region}.stt.speech.microsoft.com/speech/recognition/conversation/"
    "cognitiveservices/v1"
)
WAV_CONTENT_TYPE = "audio/wav; codecs=audio/pcm; samplerate=16000"

#: Pass purposes (the en-US prosody pass of ADR-019 is the second one).
Purpose = Literal["assessment", "prosody"]
PURPOSE_ASSESSMENT: Final[Purpose] = "assessment"
PURPOSE_PROSODY: Final[Purpose] = "prosody"

#: Evidence modes of ``acoustic_evidence.mode`` (§4.1).
Mode = Literal["scripted", "spontaneous"]
MODE_SCRIPTED: Final[Mode] = "scripted"
MODE_SPONTANEOUS: Final[Mode] = "spontaneous"
RegionName = re.compile(r"^[a-z0-9]+$")


# --------------------------------------------------------------------------- #
# Typed failures
# --------------------------------------------------------------------------- #
class CaptError(RuntimeError):
    """Base class of the CAPT track."""


class CaptConfigurationError(CaptError):
    """The provider, region or pronunciation-assessment config is unusable."""


class CaptProviderError(CaptError):
    """Azure answered with an error or an unusable assessment payload."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class CaptAuthError(CaptProviderError):
    """The API key was rejected (401/403) — a configuration error, never retried."""


class CaptRateLimitError(CaptProviderError):
    """The provider asked for back-off (429).  The bus retry is the right answer."""


class CaptTimeoutError(CaptProviderError):
    """The request exceeded the configured timeout."""


class CaptAudioError(CaptError):
    """The bytes are not the ADR-006 audit format (WAV PCM16, 16 kHz, mono)."""


class CaptNoSpeechError(CaptError):
    """Azure recognised no speech: retrying the same audio cannot heal it."""


class CaptBudgetError(CaptError):
    """The monthly free tier is exhausted and the profile has no paid add-on."""


class CaptNormalizationError(CaptError):
    """The provider payload cannot be normalised into the canonical evidence."""


# --------------------------------------------------------------------------- #
# Pronunciation-assessment config (the documented header)
# --------------------------------------------------------------------------- #
def _enum_value(value: Any, accepted: Sequence[str], *, default: str, name: str) -> str:
    """Map a generated-config value onto the provider's documented enum."""
    text = str(value or default).strip()
    for candidate in accepted:
        if text.casefold() == candidate.casefold():
            return candidate
    raise CaptConfigurationError(
        f"{CAPT_PROFILE} param {name!r} is {text!r}; the provider accepts {sorted(accepted)}"
    )


def build_pronunciation_config(
    reference_text: str,
    *,
    granularity: str = "Phoneme",
    phoneme_alphabet: str = "IPA",
    prosody: bool = True,
    miscue: bool = True,
    nbest_phonemes: int = 5,
    grading_system: str = GRADING_SYSTEM,
    dimension: str = DIMENSION,
) -> dict[str, Any]:
    """The ``Pronunciation-Assessment`` JSON, in the wire form Azure documents.

    The official REST sample serialises the boolean/number values as strings
    (``"True"``/``"5"``); the SDK's own ``ToJson`` is what the values are compared
    against here.  ``ReferenceText`` is the sentence the audio is graded against
    (scripted: the card target; spontaneous: the validated verbatim — T5.1).
    """
    if not str(reference_text or "").strip():
        raise CaptConfigurationError(
            "ReferenceText is required: a pronunciation assessment without a "
            "reference text cannot produce word/phoneme evidence (T5.1)"
        )
    config: dict[str, Any] = {
        "GradingSystem": grading_system,
        "Granularity": granularity,
        "Dimension": dimension,
        "ReferenceText": reference_text,
        "PhonemeAlphabet": phoneme_alphabet,
        "EnableMiscue": "True" if miscue else "False",
        "NBestPhonemeCount": str(int(nbest_phonemes)),
    }
    if prosody:
        config["EnableProsodyAssessment"] = "True"
    return config


def validate_pronunciation_config(config: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the header payload against the documented contract.

    Returns the validated copy.  This is the "documented header validation" of
    T5.1: the REST endpoint rejects (or silently ignores) a malformed header, so
    every field is checked before a paid request is made.
    """
    payload = dict(config)
    reference = str(payload.get("ReferenceText") or "").strip()
    if not reference:
        raise CaptConfigurationError("ReferenceText is required by the REST endpoint")
    if any(ord(char) < 0x20 and char not in "\t\n" for char in reference):
        raise CaptConfigurationError("ReferenceText contains control characters")
    problems: list[str] = []
    for field, accepted in (
        ("GradingSystem", GRADING_SYSTEMS),
        ("Granularity", GRANULARITIES),
        ("Dimension", DIMENSIONS),
        ("PhonemeAlphabet", PHONEME_ALPHABETS),
    ):
        value = payload.get(field)
        if not isinstance(value, str) or value not in accepted:
            problems.append(f"{field}={value!r} (accepted: {list(accepted)})")
    for field in ("EnableMiscue", "EnableProsodyAssessment"):
        value = payload.get(field)
        if value is not None and value not in {"True", "False"}:
            problems.append(f"{field}={value!r} (accepted: 'True'/'False')")
    best = payload.get("NBestPhonemeCount")
    if best is not None:
        try:
            count = int(str(best))
        except ValueError:
            problems.append(f"NBestPhonemeCount={best!r} is not an integer")
        else:
            if not 0 <= count <= 5:
                problems.append(f"NBestPhonemeCount={count} (accepted: 0..5)")
    if problems:
        raise CaptConfigurationError(
            "invalid Pronunciation-Assessment header: " + "; ".join(problems)
        )
    return payload


def encode_pronunciation_header(config: Mapping[str, Any]) -> str:
    """Base64-encode the validated config exactly as the header expects it."""
    payload = validate_pronunciation_config(config)
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return base64.b64encode(raw).decode("ascii")


def decode_pronunciation_header(value: str) -> dict[str, Any]:
    """Decode a ``Pronunciation-Assessment`` header value (tests, diagnostics)."""
    try:
        raw = base64.b64decode(str(value or "").encode("ascii"), validate=True)
        payload = json.loads(raw.decode("utf-8"))
    except (binascii.Error, UnicodeError, ValueError) as error:
        raise CaptConfigurationError(f"Pronunciation-Assessment header is invalid: {error}") from error
    if not isinstance(payload, dict):
        raise CaptConfigurationError("Pronunciation-Assessment header is not a JSON object")
    return cast(dict[str, Any], payload)


# --------------------------------------------------------------------------- #
# Configuration: the generated profile + the environment
# --------------------------------------------------------------------------- #
def profile_config() -> dict[str, Any]:
    """Read ``capt_primary`` from ``config/providers.yaml`` (§3.6, generated)."""
    return dict(ext_config.profile(CAPT_PROFILE))


def capt_profile_enabled() -> bool:
    """Is the ``capt_primary`` profile configured to run (§3.6)?

    The canonical profile is ``provider: none`` (plan BYOK §0.5): neither OpenAI
    nor OpenRouter offers acoustic pronunciation assessment.  The Azure code is
    kept for forks that re-enable the profile.
    """
    try:
        return ext_config.profile_enabled(profile_config())
    except ext_config.ConfigError:
        return False


def _disabled_error() -> CaptConfigurationError:
    return CaptConfigurationError(
        f"{CAPT_PROFILE} is disabled in config/providers.yaml ({CAPT_PROFILE} has "
        "provider: none): neither OpenAI nor OpenRouter offers acoustic "
        "pronunciation assessment (plan BYOK §0.5).  Pronunciation is reported as "
        "not measured; the Azure code stays for forks that re-enable the profile."
    )


def _explicit(settings: ExtSettings, field: str) -> bool:
    """True when the environment (not the default) supplied ``field``."""
    return field in settings.model_fields_set


def _resolve_region(settings: ExtSettings, spec: Mapping[str, Any]) -> str:
    """Region: the profile's (canonical) value, else the configurable env fallback."""
    profile_region = str(spec.get("region") or "").strip().lower()
    environment_region = str(settings.AZURE_SPEECH_REGION or "").strip().lower()
    region = environment_region if _explicit(settings, "AZURE_SPEECH_REGION") else profile_region
    if not region:
        region = environment_region or profile_region
    if not region:
        raise CaptConfigurationError(
            f"{CAPT_PROFILE} has no region and AZURE_SPEECH_REGION is empty (§3.6)"
        )
    if not RegionName.match(region):
        raise CaptConfigurationError(f"Azure Speech region {region!r} is not a region name")
    return region


def _free_hours(settings: ExtSettings, spec: Mapping[str, Any]) -> float:
    """Monthly free hours: the profile's value, overridable through settings.

    ``EP_CAPT_ARCHIVE_HOURS`` is the existing environment knob (defaults to 5, the
    F0 allowance of §R1).  The ROADMAP does not name it; until the docs agent
    records a cleaner name the profile value stays canonical and the environment
    only overrides when it was set explicitly.
    """
    if _explicit(settings, "EP_CAPT_ARCHIVE_HOURS"):
        return max(float(settings.EP_CAPT_ARCHIVE_HOURS), 0.0)
    return max(float(spec.get("free_hours_per_month", 0.0) or 0.0), 0.0)


def _profile_model(spec: Mapping[str, Any]) -> str:
    """The ``model`` column for the usage ledger (the profile has no model id)."""
    return str(spec.get("model") or spec.get("provider") or "azure-speech")


@dataclass(frozen=True, slots=True)
class CaptConfig:
    """Everything one Azure CAPT request needs, read from config + environment."""

    provider: str
    region: str
    language: str
    prosody_locale: str
    granularity: str
    phoneme_alphabet: str
    prosody: bool
    miscue: bool
    nbest_phonemes: int
    free_hours_per_month: float
    cost_usd_per_hour: Decimal
    timeout_s: float
    model: str

    @classmethod
    def from_settings(
        cls, settings: ExtSettings | None = None, *, language: str | None = None
    ) -> CaptConfig:
        """Build the config from ``providers.yaml`` and the environment (§3.6)."""
        resolved = settings or get_settings()
        spec = profile_config()
        if not ext_config.profile_enabled(spec):
            raise _disabled_error()
        params = dict(spec.get("params") or {})
        resolved_language = str(language or DEFAULT_CAPT_LANGUAGE).strip()
        if not resolved_language:
            raise CaptConfigurationError("the CAPT language cannot be empty")
        return cls(
            provider=str(spec.get("provider") or "azure-speech"),
            region=_resolve_region(resolved, spec),
            language=resolved_language,
            prosody_locale=str(params.get("prosody_locale") or "en-US").strip(),
            granularity=_enum_value(
                params.get("granularity"), GRANULARITIES, default="Phoneme", name="granularity"
            ),
            phoneme_alphabet=_enum_value(
                params.get("phoneme_alphabet"),
                PHONEME_ALPHABETS,
                default="IPA",
                name="phoneme_alphabet",
            ),
            prosody=bool(params.get("prosody", True)),
            miscue=bool(params.get("miscue", True)),
            nbest_phonemes=int(params.get("nbest_phonemes", 5)),
            free_hours_per_month=_free_hours(resolved, spec),
            cost_usd_per_hour=hourly_rate(CAPT_PROFILE),
            timeout_s=float(resolved.EP_HTTP_TIMEOUT_S),
            model=_profile_model(spec),
        )

    def pronunciation_config(
        self,
        reference_text: str,
        *,
        prosody: bool | None = None,
        miscue: bool | None = None,
    ) -> dict[str, Any]:
        """The assessment header payload for one request."""
        return build_pronunciation_config(
            reference_text,
            granularity=self.granularity,
            phoneme_alphabet=self.phoneme_alphabet,
            prosody=self.prosody if prosody is None else prosody,
            miscue=self.miscue if miscue is None else miscue,
            nbest_phonemes=self.nbest_phonemes,
        )


# --------------------------------------------------------------------------- #
# Audio segmentation and reference-text splitting
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class ReferenceWord:
    """One validated verbatim word with its timings (for >30 s segmentation)."""

    text: str
    start_ms: float
    end_ms: float


@dataclass(frozen=True, slots=True)
class WavSegment:
    """One self-contained WAV file (RIFF header included) of ≤ 30 s."""

    index: int
    start_ms: int
    end_ms: int
    data: bytes


def segment_wav(audio: bytes, *, max_segment_ms: int = MAX_SEGMENT_MS) -> tuple[WavSegment, ...]:
    """Split a turn into assessment-sized WAVs (the REST endpoint's 30 s limit).

    The audio store guarantees WAV PCM16/16 kHz/mono (ADR-006); anything else is a
    typed :class:`CaptAudioError` because Azure would reject it anyway.  A turn
    that already fits is returned byte-for-byte (no re-encode, no new header).
    """
    if not audio:
        raise CaptAudioError("empty audio payload: nothing to assess")
    try:
        header = wav_info(audio)
    except AudioFormatError as error:
        raise CaptAudioError(f"not a readable WAV: {error}") from error
    if not is_wav_pcm16_16k_mono(audio):
        raise CaptAudioError(
            "audio must be WAV PCM16 16 kHz mono (ADR-006, §3.9); got "
            f"{header.channels} channel(s), {header.sample_rate} Hz, "
            f"{header.sample_width * 8}-bit"
        )
    if header.duration_ms <= max_segment_ms:
        return (WavSegment(index=0, start_ms=0, end_ms=header.duration_ms, data=audio),)

    frames_per_segment = max(int(header.sample_rate * max_segment_ms / 1000), 1)
    segments: list[WavSegment] = []
    with wave.open(io.BytesIO(audio), "rb") as reader:
        index = 0
        while True:
            frames = reader.readframes(frames_per_segment)
            if not frames:
                break
            buffer = io.BytesIO()
            with wave.open(buffer, "wb") as writer:
                writer.setnchannels(reader.getnchannels())
                writer.setsampwidth(reader.getsampwidth())
                writer.setframerate(reader.getframerate())
                writer.writeframes(frames)
            start_frame = index * frames_per_segment
            end_frame = start_frame + len(frames) // (reader.getnchannels() * reader.getsampwidth())
            start_ms = round(start_frame * 1000 / reader.getframerate())
            end_ms = round(end_frame * 1000 / reader.getframerate())
            segments.append(
                WavSegment(index=index, start_ms=start_ms, end_ms=end_ms, data=buffer.getvalue())
            )
            index += 1
    return tuple(segments)


def split_reference(
    reference_text: str,
    segments: Sequence[WavSegment],
    *,
    words: Sequence[ReferenceWord] = (),
) -> tuple[str, ...]:
    """Distribute the reference text over the segments.

    The verbatim's word timings are the honest way to know what a 30 s window
    contains; without them (a card sentence, or a verbatim whose timing pass
    produced no words) the tokens are distributed evenly over the segments.  An
    empty result for a window is legitimate (silence) and that window is skipped.
    """
    text = str(reference_text or "").strip()
    if len(segments) <= 1:
        return (text,)
    if words:
        buckets: list[list[str]] = [[] for _ in segments]
        last = len(segments) - 1
        for word in words:
            centre = (float(word.start_ms) + float(word.end_ms)) / 2.0
            target = next(
                (
                    segment.index
                    for segment in segments
                    if segment.start_ms <= centre < segment.end_ms
                ),
                last,
            )
            buckets[target].append(word.text)
        return tuple(" ".join(bucket) for bucket in buckets)
    tokens = text.split()
    if not tokens:
        return tuple("" for _ in segments)
    per_segment = math.ceil(len(tokens) / len(segments))
    return tuple(
        " ".join(tokens[index * per_segment : (index + 1) * per_segment])
        for index in range(len(segments))
    )


def reference_words_from_payload(payload: Mapping[str, Any] | None) -> tuple[ReferenceWord, ...]:
    """Read the T4.2 ``words_json`` timings (``ep.utterances.words_json``)."""
    if not payload:
        return ()
    raw_words = payload.get("words") or []
    words: list[ReferenceWord] = []
    for raw in raw_words:
        if not isinstance(raw, Mapping):
            continue
        text = str(raw.get("text") or raw.get("word") or "").strip()
        start = raw.get("start")
        end = raw.get("end")
        if not text or start is None or end is None:
            continue
        words.append(ReferenceWord(text=text, start_ms=float(start), end_ms=float(end)))
    return tuple(words)


# --------------------------------------------------------------------------- #
# Planned / returned request structures
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class PlannedRequest:
    """One HTTP request: a WAV window plus its pronunciation-assessment config."""

    language: str
    purpose: Purpose
    prosody: bool
    miscue: bool
    segment_index: int
    segment_count: int
    start_ms: int
    end_ms: int
    reference_text: str
    pronunciation: Mapping[str, Any]
    audio: bytes = b""

    @property
    def duration_ms(self) -> int:
        return max(self.end_ms - self.start_ms, 0)

    def header(self) -> str:
        """The base64 ``Pronunciation-Assessment`` header value."""
        return encode_pronunciation_header(self.pronunciation)


@dataclass(frozen=True, slots=True)
class SegmentResult:
    """One answered request and its measured round-trip."""

    request: PlannedRequest
    payload: Mapping[str, Any]
    latency_ms: int


@dataclass(frozen=True, slots=True)
class LocalePass:
    """Every request of one locale (ADR-019: plan locale + optional en-US prosody)."""

    language: str
    purpose: Purpose
    prosody: bool
    segments: tuple[SegmentResult, ...] = ()
    error: str = ""


@dataclass(frozen=True, slots=True)
class AzureAssessment:
    """One utterance assessed: the raw payloads plus their provenance."""

    passes: tuple[LocalePass, ...]
    audio_duration_ms: int
    segmented: bool
    miscue_manual: bool
    requests: int
    latency_ms: int

    @property
    def main(self) -> LocalePass:
        """The accuracy/fluency pass (the plan locale)."""
        for locale_pass in self.passes:
            if locale_pass.purpose == PURPOSE_ASSESSMENT:
                return locale_pass
        raise CaptProviderError("the assessment produced no accuracy/fluency pass")

    @property
    def prosody_pass(self) -> LocalePass | None:
        """The en-US prosody pass of ADR-019, when it ran."""
        for locale_pass in self.passes:
            if locale_pass.purpose == PURPOSE_PROSODY:
                return locale_pass
        return None

    @property
    def has_prosody(self) -> bool:
        locale_pass = self.prosody_pass
        return bool(locale_pass and locale_pass.segments)

    @property
    def total_seconds(self) -> float:
        """Audio seconds billed by this assessment (one row per request)."""
        return sum(
            result.request.duration_ms / 1000.0
            for locale_pass in self.passes
            for result in locale_pass.segments
        )


# --------------------------------------------------------------------------- #
# The REST client
# --------------------------------------------------------------------------- #
class AzureSpeechClient:
    """Short-audio REST client for pronunciation assessment (T5.1)."""

    provider = "azure-speech"
    engine = ENGINE

    def __init__(
        self,
        *,
        api_key: str,
        config: CaptConfig,
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not api_key:
            raise CaptConfigurationError(
                "AZURE_SPEECH_KEY is not configured: the CAPT worker needs it (T5.1)"
            )
        if not config.region:
            raise CaptConfigurationError(
                f"{CAPT_PROFILE} has no region and AZURE_SPEECH_REGION is empty"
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
        clock: Callable[[], float] = time.monotonic,
    ) -> AzureSpeechClient:
        """Build the client from the environment and ``config/providers.yaml``."""
        resolved = settings or get_settings()
        config = CaptConfig.from_settings(resolved, language=language)
        return cls(
            api_key=resolved.AZURE_SPEECH_KEY,
            config=config,
            transport=transport,
            clock=clock,
        )

    @property
    def config(self) -> CaptConfig:
        return self._config

    # -- planning ------------------------------------------------------------
    def pass_specs(
        self, language: str | None = None, *, enable_prosody: bool | None = None
    ) -> tuple[tuple[str, Purpose, bool], ...]:
        """The locale passes of one utterance (ADR-019).

        Accuracy/fluency run on the plan locale (``en-GB`` by default, the project
        canonical target language).  Prosody exists only in ``en-US``, so when the
        plan locale differs the prosody axis is a second pass; when the caller is
        already in ``en-US`` a single pass carries both axes.
        """
        resolved = str(language or self._config.language).strip()
        if not resolved:
            raise CaptConfigurationError("the CAPT language cannot be empty")
        requested = self._config.prosody if enable_prosody is None else bool(enable_prosody)
        if not requested:
            return ((resolved, PURPOSE_ASSESSMENT, False),)
        if resolved.casefold() == self._config.prosody_locale.casefold():
            return ((resolved, PURPOSE_ASSESSMENT, True),)
        return (
            (resolved, PURPOSE_ASSESSMENT, False),
            (self._config.prosody_locale, PURPOSE_PROSODY, True),
        )

    def plan_requests(
        self,
        audio: bytes,
        *,
        reference_text: str,
        language: str | None = None,
        reference_words: Sequence[ReferenceWord] = (),
        enable_prosody: bool | None = None,
        enable_miscue: bool | None = None,
    ) -> tuple[PlannedRequest, ...]:
        """Plan every request of one assessment (public: tests assert the contract)."""
        segments = segment_wav(audio)
        return tuple(
            request
            for _, _, _, requests in self._plan_passes(
                segments,
                reference_text,
                reference_words,
                language,
                enable_prosody,
                enable_miscue,
            )
            for request in requests
        )

    def _plan_passes(
        self,
        segments: Sequence[WavSegment],
        reference_text: str,
        reference_words: Sequence[ReferenceWord],
        language: str | None,
        enable_prosody: bool | None,
        enable_miscue: bool | None,
    ) -> tuple[
        tuple[str, Purpose, bool, tuple[PlannedRequest, ...]], ...
    ]:
        """Plan one request tuple per locale pass (ADR-019), in pass order."""
        references = split_reference(reference_text, segments, words=reference_words)
        segmented = len(segments) > 1
        # Continuous mode does not support EnableMiscue (provider docs, T5.1).
        miscue_allowed = self._config.miscue if enable_miscue is None else bool(enable_miscue)
        specs = self.pass_specs(language, enable_prosody=enable_prosody)
        plans: list[tuple[str, Purpose, bool, tuple[PlannedRequest, ...]]] = []
        for pass_language, purpose, prosody in specs:
            requests: list[PlannedRequest] = []
            for segment, reference in zip(segments, references, strict=True):
                if not reference.strip():
                    logger.info(
                        "capt: segment %d of %d has no reference words; skipped",
                        segment.index,
                        len(segments),
                    )
                    continue
                requests.append(
                    PlannedRequest(
                        language=pass_language,
                        purpose=purpose,
                        prosody=prosody,
                        miscue=miscue_allowed and not segmented,
                        segment_index=segment.index,
                        segment_count=len(segments),
                        start_ms=segment.start_ms,
                        end_ms=segment.end_ms,
                        reference_text=reference,
                        pronunciation=self._config.pronunciation_config(
                            reference,
                            prosody=prosody,
                            miscue=miscue_allowed and not segmented,
                        ),
                        audio=segment.data,
                    )
                )
            plans.append((pass_language, purpose, prosody, tuple(requests)))
        return tuple(plans)

    def estimate_seconds(self, audio: bytes, *, enable_prosody: bool | None = None) -> float:
        """Audio seconds the assessment will bill (budget gate, before paying)."""
        segments = segment_wav(audio)
        passes = len(self.pass_specs(None, enable_prosody=enable_prosody))
        return sum(segment.end_ms - segment.start_ms for segment in segments) / 1000.0 * passes

    # -- HTTP plumbing -------------------------------------------------------
    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self._config.timeout_s,
                transport=self._transport,
                headers={"Ocp-Apim-Subscription-Key": self._api_key},
            )
        return self._client

    async def _request(self, request: PlannedRequest) -> Mapping[str, Any]:
        """One provider request; the SDK adapter overrides this method."""
        url = ENDPOINT_TEMPLATE.format(region=self._config.region)
        headers = {
            "Ocp-Apim-Subscription-Key": self._api_key,
            "Content-Type": WAV_CONTENT_TYPE,
            "Accept": "application/json",
            "Pronunciation-Assessment": request.header(),
        }
        params = {
            "language": request.language,
            "format": "detailed",
            "X-ConnectionId": f"{request.segment_index}-{int(self._clock() * 1000)}",
        }
        try:
            response = await self._http().post(
                url, params=params, headers=headers, content=request.audio
            )
        except httpx.TimeoutException as error:
            raise CaptTimeoutError(f"Azure Speech timed out: {error}") from error
        except httpx.HTTPError as error:
            raise CaptProviderError(f"Azure Speech request failed: {error}") from error
        if response.status_code in {401, 403}:
            raise CaptAuthError(
                "Azure Speech rejected AZURE_SPEECH_KEY", status_code=response.status_code
            )
        if response.status_code == 429:
            raise CaptRateLimitError(
                "Azure Speech rate-limited the CAPT worker", status_code=429
            )
        if response.status_code >= 400:
            raise CaptProviderError(
                f"Azure Speech answered {response.status_code}: {_detail(response)}",
                status_code=response.status_code,
            )
        try:
            payload = response.json()
        except ValueError as error:
            raise CaptProviderError("Azure Speech did not return JSON") from error
        if not isinstance(payload, Mapping):
            raise CaptProviderError("Azure Speech did not return a JSON object")
        return check_recognition(cast(Mapping[str, Any], payload))

    async def _dispatch(self, request: PlannedRequest) -> SegmentResult:
        started = self._clock()
        payload = await self._request(request)
        latency_ms = int((self._clock() - started) * 1000.0)
        return SegmentResult(request=request, payload=payload, latency_ms=latency_ms)

    # -- assessment ----------------------------------------------------------
    async def assess(
        self,
        audio: bytes,
        *,
        reference_text: str,
        mode: str = MODE_SCRIPTED,
        language: str | None = None,
        reference_words: Sequence[ReferenceWord] = (),
        enable_prosody: bool | None = None,
        enable_miscue: bool | None = None,
    ) -> AzureAssessment:
        """Assess one recording (scripted or spontaneous — T5.1).

        All requests of an utterance are dispatched concurrently; the en-US
        prosody pass is best-effort (a provider failure there never discards the
        accuracy/fluency evidence — the T6.2 rubric falls back without prosody).
        """
        if mode not in {MODE_SCRIPTED, MODE_SPONTANEOUS}:
            raise CaptConfigurationError(
                f"unknown CAPT mode {mode!r}; expected {MODE_SCRIPTED!r} or "
                f"{MODE_SPONTANEOUS!r}"
            )
        segments = segment_wav(audio)
        pass_plans = self._plan_passes(
            segments, reference_text, reference_words, language, enable_prosody, enable_miscue
        )
        planned = [request for *_, requests in pass_plans for request in requests]
        if not planned:
            raise CaptNoSpeechError(
                "the reference text has no words inside the audio: nothing to assess"
            )
        started = self._clock()
        outcomes = await asyncio.gather(
            *(self._dispatch(request) for request in planned), return_exceptions=True
        )
        built: list[LocalePass] = []
        cursor = 0
        for pass_language, purpose, prosody, requests in pass_plans:
            count = len(requests)
            window = outcomes[cursor : cursor + count]
            cursor += count
            error = next((item for item in window if isinstance(item, BaseException)), None)
            if error is not None:
                if purpose == PURPOSE_ASSESSMENT:
                    raise error
                logger.warning(
                    "capt: the %s prosody pass failed (%s); evidence goes without prosody",
                    pass_language,
                    error,
                )
                built.append(
                    LocalePass(
                        language=pass_language,
                        purpose=purpose,
                        prosody=prosody,
                        error=f"{type(error).__name__}: {error}",
                    )
                )
                continue
            built.append(
                LocalePass(
                    language=pass_language,
                    purpose=purpose,
                    prosody=prosody,
                    segments=tuple(cast(SegmentResult, item) for item in window),
                )
            )
        return AzureAssessment(
            passes=tuple(built),
            audio_duration_ms=segments[-1].end_ms,
            segmented=len(segments) > 1,
            miscue_manual=bool(self._config.miscue) and len(segments) > 1,
            requests=len(planned),
            latency_ms=int((self._clock() - started) * 1000.0),
        )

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
        for key in ("error", "message", "detail"):
            if key in payload:
                return str(payload[key])[:200]
    return response.text[:200]


def check_recognition(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    """Reject a payload Azure did not recognise (T5.1 no-evidence rule).

    ``RecognitionStatus`` is documented per recognition; only ``Success`` carries
    pronunciation scores.  ``NoMatch``/``InitialSilenceTimeout``/``BabbleTimeout``
    mean the audio has no usable speech at all: retrying the same audio cannot
    heal that, so :class:`CaptNoSpeechError` is raised instead of a provider error.
    """
    status = str(payload.get("RecognitionStatus") or "").strip()
    if status and status != "Success":
        if status in {"NoMatch", "InitialSilenceTimeout", "BabbleTimeout"}:
            raise CaptNoSpeechError(f"Azure recognised no speech (RecognitionStatus {status})")
        raise CaptProviderError(f"Azure recognition failed (RecognitionStatus {status})")
    candidates = payload.get("NBest")
    if (
        isinstance(candidates, Sequence)
        and not isinstance(candidates, (str, bytes))
        and not candidates
    ):
        raise CaptNoSpeechError("Azure returned an empty NBest list (no speech assessed)")
    return payload


# --------------------------------------------------------------------------- #
# Optional Speech SDK adapter (lazy import; REST stays the default)
# --------------------------------------------------------------------------- #
def sdk_available() -> bool:
    """True when ``azure-cognitiveservices-speech`` is importable (optional)."""
    from importlib.util import find_spec

    try:
        return find_spec("azure.cognitiveservices.speech") is not None
    except (ImportError, ValueError):  # pragma: no cover - broken azure namespace
        return False


def _import_speechsdk() -> Any:
    try:
        import azure.cognitiveservices.speech as speechsdk
    except ImportError as error:
        raise CaptConfigurationError(
            "the Azure Speech SDK is not installed: the REST transport is the default"
        ) from error
    return speechsdk


class AzureSdkAdapter(AzureSpeechClient):
    """Speech SDK transport (optional).  Same public contract as the REST client.

    The SDK is imported lazily inside the request path and executed in a worker
    thread, so importing the backend never requires it.  The SDK path is what
    enables streaming/continuous mode later (§R1 impact item 5); T5.1 ships it as
    an optimisation behind :func:`build_client`.
    """

    async def _request(self, request: PlannedRequest) -> Mapping[str, Any]:
        return await asyncio.to_thread(self._recognize, request)

    def _recognize(self, request: PlannedRequest) -> Mapping[str, Any]:
        speechsdk = _import_speechsdk()
        path = ""
        recognizer: Any = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as handle:
                handle.write(request.audio)
                path = handle.name
            speech_config = speechsdk.SpeechConfig(
                subscription=self._api_key, region=self._config.region
            )
            speech_config.speech_recognition_language = request.language
            audio_config = speechsdk.audio.AudioConfig(filename=path)
            recognizer = speechsdk.SpeechRecognizer(
                speech_config=speech_config, audio_config=audio_config
            )
            grading = {
                "HundredMark": speechsdk.PronunciationAssessmentGradingSystem.HundredMark,
                "FivePoint": speechsdk.PronunciationAssessmentGradingSystem.FivePoint,
            }[str(request.pronunciation.get("GradingSystem", GRADING_SYSTEM))]
            granularity = {
                "Phoneme": speechsdk.PronunciationAssessmentGranularity.Phoneme,
                "Syllable": speechsdk.PronunciationAssessmentGranularity.Syllable,
                "Word": speechsdk.PronunciationAssessmentGranularity.Word,
                "FullText": speechsdk.PronunciationAssessmentGranularity.FullText,
            }[str(request.pronunciation.get("Granularity", "Phoneme"))]
            assessment = speechsdk.PronunciationAssessmentConfig(
                reference_text=request.reference_text,
                grading_system=grading,
                granularity=granularity,
                enable_miscue=request.miscue,
            )
            assessment.phoneme_alphabet = str(
                request.pronunciation.get("PhonemeAlphabet", "IPA")
            )
            assessment.nbest_phoneme_count = int(
                str(request.pronunciation.get("NBestPhonemeCount", "5"))
            )
            if request.prosody:
                assessment.enable_prosody_assessment()
            assessment.apply_to(recognizer)
            result = recognizer.recognize_once()
            if result.reason == speechsdk.ResultReason.NoMatch:
                raise CaptNoSpeechError(
                    f"the Speech SDK recognised no speech in segment "
                    f"{request.segment_index} ({request.language})"
                )
            if result.reason == speechsdk.ResultReason.Canceled:
                details = result.cancellation_details
                raise CaptProviderError(
                    f"the Speech SDK cancelled the assessment: {details.reason}"
                )
            raw = result.properties.get(
                speechsdk.PropertyId.SpeechServiceResponse_JsonResult
            )
            payload = json.loads(raw)
        finally:
            if recognizer is not None:
                recognizer.close()
            if path and os.path.exists(path):
                os.unlink(path)
        if not isinstance(payload, Mapping):
            raise CaptProviderError("the Speech SDK returned no JSON assessment")
        return cast(Mapping[str, Any], payload)


def build_client(
    settings: ExtSettings | None = None,
    *,
    language: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    prefer_sdk: bool = True,
) -> AzureSpeechClient:
    """The configured client: the SDK adapter when present, the REST client otherwise."""
    if not capt_profile_enabled():
        raise _disabled_error()
    if prefer_sdk and sdk_available():
        try:
            return AzureSdkAdapter.from_settings(settings, language=language)
        except CaptConfigurationError:
            logger.info("capt: falling back to the REST transport")
    return AzureSpeechClient.from_settings(
        settings, language=language, transport=transport
    )


# --------------------------------------------------------------------------- #
# Free tier, paid add-on and the usage ledger
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class CaptBudget:
    """The Azure CAPT spend state of the current UTC month (§2.5, T5.1)."""

    tier: str
    free_hours: float
    used_hours: float
    paid: bool

    @property
    def free_tier(self) -> bool:
        return not self.paid

    @property
    def remaining_free_hours(self) -> float:
        return max(self.free_hours - self.used_hours, 0.0)

    def allows(self, seconds: float) -> bool:
        """May ``seconds`` more audio be sent on this resource/profile?"""
        if self.paid:
            return True
        return self.used_hours + max(float(seconds), 0.0) / 3600.0 <= self.free_hours

    def as_meta(self) -> dict[str, Any]:
        return {
            "azure_tier": self.tier,
            "free_tier": self.free_tier,
            "free_hours": round(self.free_hours, 3),
            "used_hours": round(self.used_hours, 3),
        }


def capt_tier(profile: str | None = None) -> str:
    """The ``azure_tier`` of the budget profile (``flags.yaml``, §3.6)."""
    flags = ext_config.profile_flags(profile)
    return str(flags.get("azure_tier", "F0")).strip().upper() or "F0"


async def _capt_usage_seconds(session: AsyncSession, since: datetime) -> float:
    spec = profile_config()
    statement = select(func.coalesce(func.sum(ProviderUsage.qty), 0)).where(
        ProviderUsage.provider == str(spec.get("provider") or "azure-speech"),
        ProviderUsage.profile == CAPT_PROFILE,
        ProviderUsage.unit == "audio_seconds",
        ProviderUsage.ts >= since,
    )
    value = (await session.execute(statement)).scalar_one()
    return float(value or 0.0)


async def capt_usage_seconds(
    *, session: AsyncSession | None = None, now: datetime | None = None
) -> float:
    """Audio seconds already billed to ``capt_primary`` in the current UTC month."""
    since = budget_module.month_start(now)
    if session is not None:
        return await _capt_usage_seconds(session, since)
    async with session_scope() as owned:
        return await _capt_usage_seconds(owned, since)


async def capt_budget(
    *, session: AsyncSession | None = None, now: datetime | None = None
) -> CaptBudget:
    """Free-tier/paid state of the canonical profile for the active budget profile.

    ``F0`` is the free resource: the profile gets ``free_hours_per_month`` and no
    paid overage (a request beyond that is refused — the ROADMAP's "5 h grátis no
    F0 antes de ir para o tier pago, conforme o perfil").  ``S0`` (elite/ultra) is
    the paid add-on and is always allowed; its cost is the list price of
    ``providers.yaml`` recorded by :func:`record_capt_usage`.
    """
    config = CaptConfig.from_settings()
    tier = capt_tier()
    used_seconds = await capt_usage_seconds(session=session, now=now)
    used_hours = round(used_seconds / 3600.0, 6)
    return CaptBudget(
        tier=tier,
        free_hours=config.free_hours_per_month,
        used_hours=used_hours,
        paid=tier != "F0",
    )


async def ensure_capt_budget(
    seconds_needed: float,
    *,
    session: AsyncSession | None = None,
    now: datetime | None = None,
) -> CaptBudget:
    """Gate one assessment; raises :class:`CaptBudgetError` on an F0 overage."""
    state = await capt_budget(session=session, now=now)
    if not state.allows(seconds_needed):
        raise CaptBudgetError(
            f"Azure CAPT free tier exhausted: {state.used_hours:.3f} h of "
            f"{state.free_hours:.1f} h used on tier {state.tier}, "
            f"{seconds_needed / 3600.0:.3f} h needed (T5.1); the paid add-on is "
            "only enabled by the S0 tier of the budget profile"
        )
    return state


async def record_capt_usage(
    assessment: AzureAssessment,
    *,
    budget: CaptBudget,
    session_id: uuid.UUID | str | None = None,
    session: AsyncSession | None = None,
    ts: datetime | None = None,
) -> tuple[int, ...]:
    """Write one ``ep.provider_usage`` row per HTTP request (T2.3, T5.1).

    ``audio_seconds`` is the billed unit.  On the free tier (F0) the cost is zero
    instead of the list price — the ledger must reflect what Azure actually
    charges, and the free hours are accounted for separately by
    :func:`capt_usage_seconds`.
    """
    config = CaptConfig.from_settings()
    usage_ids: list[int] = []
    for locale_pass in assessment.passes:
        for result in locale_pass.segments:
            seconds = result.request.duration_ms / 1000.0
            cost = (
                estimate_cost_usd(CAPT_PROFILE, "audio_seconds", seconds)
                if budget.paid
                else Decimal(0)
            )
            usage_ids.append(
                await record_usage(
                    provider=config.provider,
                    model=config.model,
                    unit="audio_seconds",
                    qty=seconds,
                    cost_usd=cost,
                    latency_ms=result.latency_ms,
                    session_id=session_id,
                    profile=CAPT_PROFILE,
                    meta={
                        "engine": ENGINE,
                        "purpose": result.request.purpose,
                        "language": result.request.language,
                        "segment_index": result.request.segment_index,
                        "segment_count": result.request.segment_count,
                        "segmented": assessment.segmented,
                        "miscue": result.request.miscue,
                        "manual_miscue": assessment.miscue_manual,
                        "prosody": result.request.prosody,
                        "qty_seconds": round(seconds, 3),
                        **budget.as_meta(),
                    },
                    session=session,
                    ts=ts or utcnow(),
                )
            )
    return tuple(usage_ids)


__all__ = [
    "CAPT_PROFILE",
    "DEFAULT_CAPT_LANGUAGE",
    "DIMENSION",
    "DIMENSIONS",
    "ENDPOINT_TEMPLATE",
    "ENGINE",
    "GRADING_SYSTEM",
    "GRADING_SYSTEMS",
    "GRANULARITIES",
    "MAX_SEGMENT_MS",
    "MISPRONUNCIATION_THRESHOLD",
    "MODE_SCRIPTED",
    "MODE_SPONTANEOUS",
    "PURPOSE_ASSESSMENT",
    "PURPOSE_PROSODY",
    "PHONEME_ALPHABETS",
    "PROSODY_CONFIDENCE_THRESHOLD",
    "WAV_CONTENT_TYPE",
    "AzureAssessment",
    "AzureSdkAdapter",
    "AzureSpeechClient",
    "CaptAudioError",
    "CaptAuthError",
    "CaptBudget",
    "CaptBudgetError",
    "CaptConfig",
    "CaptConfigurationError",
    "CaptError",
    "CaptNoSpeechError",
    "CaptNormalizationError",
    "CaptProviderError",
    "CaptRateLimitError",
    "CaptTimeoutError",
    "LocalePass",
    "PlannedRequest",
    "ReferenceWord",
    "SegmentResult",
    "WavSegment",
    "build_client",
    "build_pronunciation_config",
    "capt_budget",
    "capt_tier",
    "capt_usage_seconds",
    "check_recognition",
    "decode_pronunciation_header",
    "encode_pronunciation_header",
    "ensure_capt_budget",
    "profile_config",
    "record_capt_usage",
    "reference_words_from_payload",
    "sdk_available",
    "segment_wav",
    "split_reference",
    "validate_pronunciation_config",
]

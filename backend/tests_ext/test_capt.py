"""The CAPT track end to end, offline (ROADMAP T5.1 acceptance criteria).

What is exercised here, with no provider, no network and no MinIO:

* the **documented header** — every field of the ``Pronunciation-Assessment``
  config (Granularity=Phoneme, PhonemeAlphabet=IPA, EnableProsodyAssessment,
  EnableMiscue, NBestPhonemeCount=5) plus the validation of an invalid one;
* the **transport** — the short-audio REST request (URL, query, headers, body) via
  ``respx``, the auth/rate-limit/timeout mapping, and the optional SDK adapter
  staying behind a lazy import;
* the **segmentation** — recordings over 30 s become several requests, the
  verbatim timings split the ReferenceText, and miscue turns into a manual
  comparison (continuous mode);
* the **normaliser** — a golden payload becomes the canonical
  ``acoustic_evidence`` (validated by the generated model), with word/phoneme
  scores, expected vs heard IPA, error types, prosody flags and segment offsets;
* the **taxonomy mapper** — the PB→EN rules of ``content/taxonomy/pb_en.yaml`` and
  no invented key;
* the **worker** — ``utterance.verbatim_ready`` → ``azure_capt_json`` →
  ``utterance.capt_ready`` after commit, one usage row per request, idempotent,
  budget-gated before the paid call;
* the **synchronous take path** — ``evaluate_take`` is one request per locale pass,
  under the 2 s p50 budget, and bills the ledger;
* the **evaluator** — dry run, budget refusal, JSON report and the ≥ 70% detection
  gate of §R4.4.
"""

from __future__ import annotations

import copy
import io
import json
import time
import uuid
import wave
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
import respx
from sqlalchemy import select

from app.ext.capt import azure, normalize, taxonomy_map
from app.ext.capt import worker as capt_worker
from app.ext.capt.azure import (
    MAX_SEGMENT_MS,
    PURPOSE_ASSESSMENT,
    PURPOSE_PROSODY,
    WAV_CONTENT_TYPE,
    AzureAssessment,
    AzureSdkAdapter,
    AzureSpeechClient,
    CaptAudioError,
    CaptAuthError,
    CaptBudgetError,
    CaptConfig,
    CaptConfigurationError,
    CaptNormalizationError,
    CaptNoSpeechError,
    CaptProviderError,
    CaptRateLimitError,
    CaptTimeoutError,
    LocalePass,
    PlannedRequest,
    ReferenceWord,
    SegmentResult,
    build_pronunciation_config,
    decode_pronunciation_header,
    encode_pronunciation_header,
)
from app.ext.capt.sync_takes import TakeAssessor, evaluate_take, planned_seconds
from app.ext.capt.worker import handle
from app.ext.core import config as ext_config
from app.ext.core.settings import get_settings
from app.ext.db.models import ProviderUsage, Utterance, VoiceSession
from app.ext.db.session import session_factory
from app.ext.events import Envelope, EventBus
from app.ext.telemetry.usage import record_usage
from app.ext.tts.cache import MemoryTTSStore
from app.ext.verbatim.storage import UtteranceAudioStore, set_audio_store
from app.ext.workers.__main__ import GROUPS
from eval.common import Manifest, Sample
from eval.eval_capt import (
    DETECTION_TARGET,
    TAKE_LATENCY_P50_TARGET_MS,
    build_report,
    findings_from_evidence,
    load_findings,
    percentiles,
    score,
)

FROZEN = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
USER_ID = 7
SESSION_ID = uuid.uuid4()
UTTERANCE_ID = uuid.uuid4()
REFERENCE = "The ship left the sheep behind."

#: The Azure CAPT engine is kept for forks; the canonical profile is
#: ``provider: none`` (plan BYOK §0.5).  These module tests therefore install the
#: fork configuration explicitly, so the kept code still has a green suite.  The
#: *disabled* canonical behaviour is asserted in ``test_premium_config.py``.
FORK_CAPT_PROFILE: dict[str, Any] = {
    "provider": "azure-speech",
    "region": "brazilsouth",
    "params": {
        "granularity": "phoneme",
        "phoneme_alphabet": "IPA",
        "prosody": True,
        "miscue": True,
        "nbest_phonemes": 5,
        "prosody_locale": "en-US",
    },
    "cost_usd_per_hour": {"base": 1.0, "prosody": 0.3},
    "free_hours_per_month": 5,
}


def install_fork_capt_profiles(monkeypatch: pytest.MonkeyPatch) -> None:
    """Point ``ext_config`` at the fork CAPT profile (canonical: ``provider: none``)."""
    canonical = copy.deepcopy(ext_config.providers())
    canonical["profiles"]["capt_primary"] = copy.deepcopy(FORK_CAPT_PROFILE)
    real_read_yaml = ext_config.read_yaml
    real_flags = ext_config.profile_flags

    def read_yaml(relative_path: str) -> dict[str, Any]:
        if relative_path == "config/providers.yaml":
            return copy.deepcopy(canonical)
        return real_read_yaml(relative_path)

    def profile_flags(name: str | None = None) -> dict[str, Any]:
        data = dict(real_flags(name))
        data.update(
            {
                "capt_primary": True,
                "capt_cefr": False,
                "capt_local": False,
                "azure_tier": "S0",
            }
        )
        return data

    monkeypatch.setattr(ext_config, "read_yaml", read_yaml)
    monkeypatch.setattr(ext_config, "profile_flags", profile_flags)
    ext_config.clear_config_cache()


@pytest.fixture(autouse=True)
def fork_capt_profiles(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every CAPT test runs the fork configuration the module exercises."""
    install_fork_capt_profiles(monkeypatch)

#: The golden provider payload (REST flattened shape, as Azure documents it).
GOLDEN_PAYLOAD: dict[str, Any] = {
    "RecognitionStatus": "Success",
    "Offset": 0,
    "Duration": 30000000,
    "DisplayText": REFERENCE,
    "NBest": [
        {
            "Confidence": 0.92,
            "Lexical": "the ship left the sheep behind",
            "Display": REFERENCE,
            "AccuracyScore": 72.5,
            "FluencyScore": 88.0,
            "ProsodyScore": 81.0,
            "CompletenessScore": 100.0,
            "PronScore": 78.4,
            "Words": [
                {
                    "Word": "the",
                    "Offset": 0,
                    "Duration": 3000000,
                    "AccuracyScore": 100.0,
                    "ErrorType": "None",
                    "Phonemes": [{"Phoneme": "ð", "AccuracyScore": 100.0}],
                },
                {
                    "Word": "ship",
                    "Offset": 3000000,
                    "Duration": 5000000,
                    "AccuracyScore": 42.0,
                    "ErrorType": "Mispronunciation",
                    "Feedback": {
                        "Prosody": {
                            "Break": {
                                "ErrorTypes": ["None"],
                                "UnexpectedBreak": {"Confidence": 0.1},
                                "MissingBreak": {"Confidence": 0.9},
                            },
                            "Intonation": {"ErrorTypes": [], "Monotone": {"Confidence": 0.0}},
                        }
                    },
                    "Phonemes": [
                        {
                            "Phoneme": "ʃ",
                            "AccuracyScore": 95.0,
                            "NBestPhonemes": [{"Phoneme": "ʃ", "Score": 95.0}],
                        },
                        {
                            "Phoneme": "ɪ",
                            "AccuracyScore": 40.0,
                            "NBestPhonemes": [
                                {"Phoneme": "i", "Score": 60.0},
                                {"Phoneme": "ɪ", "Score": 40.0},
                            ],
                        },
                        {"Phoneme": "p", "AccuracyScore": 100.0},
                    ],
                },
                {
                    "Word": "left",
                    "Offset": 8000000,
                    "Duration": 4000000,
                    "AccuracyScore": 90.0,
                    "ErrorType": "None",
                    "Phonemes": [
                        {"Phoneme": "l", "AccuracyScore": 100.0},
                        {"Phoneme": "ɛ", "AccuracyScore": 90.0},
                        {"Phoneme": "f", "AccuracyScore": 95.0},
                        {"Phoneme": "t", "AccuracyScore": 95.0},
                    ],
                },
            ],
        }
    ],
}


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _wav(ms: float = 3000, *, sample_rate: int = 16_000, channels: int = 1) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(channels)
        writer.setsampwidth(2)
        writer.setframerate(sample_rate)
        writer.writeframes(b"\x10\x00" * int(sample_rate * ms / 1000) * channels)
    return buffer.getvalue()


def _payload(**overrides: Any) -> dict[str, Any]:
    payload = copy.deepcopy(GOLDEN_PAYLOAD)
    payload.update(overrides)
    return payload


def _scored_payload(accuracy: float) -> dict[str, Any]:
    """The golden payload with a different full-text accuracy score."""
    payload = _payload()
    payload["NBest"][0]["AccuracyScore"] = accuracy
    return payload


def _request(
    *,
    language: str = "en-GB",
    purpose: str = PURPOSE_ASSESSMENT,
    prosody: bool = False,
    start_ms: int = 0,
    end_ms: int = 3000,
    reference: str = REFERENCE,
    miscue: bool = True,
) -> PlannedRequest:
    return PlannedRequest(
        language=language,
        purpose=purpose,  # type: ignore[arg-type]
        prosody=prosody,
        miscue=miscue,
        segment_index=0,
        segment_count=1,
        start_ms=start_ms,
        end_ms=end_ms,
        reference_text=reference,
        pronunciation=build_pronunciation_config(
            reference, prosody=prosody, miscue=miscue
        ),
    )


def _result(
    payload: Mapping[str, Any] | None = None,
    *,
    language: str = "en-GB",
    purpose: str = PURPOSE_ASSESSMENT,
    prosody: bool = False,
    start_ms: int = 0,
    end_ms: int = 3000,
    reference: str = REFERENCE,
    latency_ms: int = 500,
) -> SegmentResult:
    return SegmentResult(
        request=_request(
            language=language,
            purpose=purpose,
            prosody=prosody,
            start_ms=start_ms,
            end_ms=end_ms,
            reference=reference,
        ),
        payload=payload or _payload(),
        latency_ms=latency_ms,
    )


def _locale_pass(
    results: Sequence[SegmentResult],
    *,
    language: str = "en-GB",
    purpose: str = PURPOSE_ASSESSMENT,
    prosody: bool = False,
    error: str = "",
) -> LocalePass:
    return LocalePass(
        language=language,
        purpose=purpose,  # type: ignore[arg-type]
        prosody=prosody,
        segments=tuple(results),
        error=error,
    )


def _assessment(
    passes: Sequence[LocalePass],
    *,
    audio_duration_ms: int = 3000,
    segmented: bool = False,
    miscue_manual: bool = False,
) -> AzureAssessment:
    return AzureAssessment(
        passes=tuple(passes),
        audio_duration_ms=audio_duration_ms,
        segmented=segmented,
        miscue_manual=miscue_manual,
        requests=sum(len(item.segments) for item in passes),
        latency_ms=900,
    )


class FakeClock:
    """A monotonic clock the fake provider advances by its scripted latency."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, ms: float) -> None:
        self.now += ms / 1000.0


class FakeAzureClient(AzureSpeechClient):
    """Scripted CAPT client: the real planning/assessment pipeline, no HTTP."""

    def __init__(
        self,
        payloads: Sequence[Mapping[str, Any]] | Mapping[str, Any] = (),
        *,
        config: CaptConfig | None = None,
        clock: FakeClock | None = None,
        provider_latency_ms: float = 0.0,
        fail_languages: Sequence[str] = (),
    ) -> None:
        self._payloads = (
            [payloads] if isinstance(payloads, Mapping) else [item for item in payloads]
        )
        if not self._payloads:
            self._payloads = [_payload()]
        self.requests_seen: list[PlannedRequest] = []
        self.closed = 0
        self._fake_clock = clock
        self._provider_latency_ms = provider_latency_ms
        self._fail_languages = set(fail_languages)
        base_clock = clock if clock is not None else time.monotonic
        super().__init__(
            api_key="test-key",
            config=config or CaptConfig.from_settings(),
            clock=base_clock,
        )

    async def _request(self, request: PlannedRequest) -> Mapping[str, Any]:
        self.requests_seen.append(request)
        if self._fake_clock is not None:
            self._fake_clock.advance(self._provider_latency_ms)
        if request.language in self._fail_languages:
            raise CaptProviderError(f"scripted failure for {request.language}")
        payload = (
            self._payloads.pop(0) if len(self._payloads) > 1 else self._payloads[0]
        )
        return azure.check_recognition(payload)

    async def aclose(self) -> None:
        self.closed += 1


@pytest_asyncio.fixture
async def patched_scope(session, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    """Point the worker's own transaction scope at the test session."""

    @asynccontextmanager
    async def scope() -> AsyncIterator[Any]:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        await session.commit()

    monkeypatch.setattr(capt_worker, "session_scope", scope)
    yield


@pytest.fixture
def audio_store() -> Iterator[MemoryTTSStore]:
    store = MemoryTTSStore(bucket="ep-test")
    set_audio_store(store)
    yield store
    set_audio_store(None)


def _envelope(utterance_id: uuid.UUID = UTTERANCE_ID, session_id: uuid.UUID = SESSION_ID) -> Envelope:
    return Envelope(
        id="1-1",
        event="utterance.verbatim_ready",
        key=str(utterance_id),
        payload={"utterance_id": str(utterance_id), "session_id": str(session_id)},
        stream="ep:utterance.verbatim_ready",
    )


async def _turn(
    session,
    store: MemoryTTSStore,
    *,
    verbatim: str | None = REFERENCE,
    audio: bytes | None = None,
    audio_ms: float = 3000,
    words: Sequence[Mapping[str, Any]] = (),
    dialogue: str | None = None,
) -> tuple[VoiceSession, Utterance]:
    """One learner turn with audio and the T4.2 verbatim (the CAPT input)."""
    voice_session = VoiceSession(
        user_id=USER_ID, kind="conversation", engine="cascade", started_at=FROZEN
    )
    session.add(voice_session)
    await session.flush()
    row = Utterance(
        session_id=voice_session.id,
        user_id=USER_ID,
        turn_index=0,
        speaker="learner",
        transcript_stream=dialogue,
        duration_ms=int(audio_ms),
    )
    session.add(row)
    await session.flush()
    wav = audio if audio is not None else _wav(audio_ms)
    key = f"utterances/{USER_ID}/{voice_session.id}/{row.id}.wav"
    store.objects[key] = wav
    row.audio_s3_uri = key
    row.transcript_verbatim = verbatim
    row.words_json = {
        "provider": "assemblyai",
        "model": "assemblyai-stt-3-7",
        "audio_duration_ms": audio_ms,
        "metrics": {},
        "words": [dict(word) for word in words],
    }
    await session.commit()
    return voice_session, row


async def _stored_row(session, utterance_id: uuid.UUID) -> Utterance:
    statement = (
        select(Utterance)
        .where(Utterance.id == utterance_id)
        .execution_options(populate_existing=True)
    )
    row = (await session.execute(statement)).scalar_one_or_none()
    assert row is not None
    return row


async def _usage_rows(session) -> list[ProviderUsage]:
    statement = select(ProviderUsage).execution_options(populate_existing=True)
    return list((await session.execute(statement)).scalars().all())


def _finding(sample_id: str, taxonomy: str, word: str) -> dict[str, str]:
    return {"sample_id": sample_id, "taxonomy": taxonomy, "word": word}


async def _seed_usage(session, *, hours: float) -> None:
    await record_usage(
        provider="azure-speech",
        model="azure-speech",
        unit="audio_seconds",
        qty=hours * 3600.0,
        cost_usd=0.0,
        profile="capt_primary",
        session=session,
    )
    await session.commit()


# --------------------------------------------------------------------------- #
# Header / configuration
# --------------------------------------------------------------------------- #
def test_the_pronunciation_header_carries_every_documented_field() -> None:
    config = build_pronunciation_config(
        REFERENCE, granularity="Phoneme", phoneme_alphabet="IPA", prosody=True, miscue=True
    )

    assert config == {
        "GradingSystem": "HundredMark",
        "Granularity": "Phoneme",
        "Dimension": "Comprehensive",
        "ReferenceText": REFERENCE,
        "PhonemeAlphabet": "IPA",
        "EnableMiscue": "True",
        "NBestPhonemeCount": "5",
        "EnableProsodyAssessment": "True",
    }


def test_the_header_is_base64_json_and_round_trips() -> None:
    config = build_pronunciation_config(REFERENCE, prosody=True, miscue=True)
    header = encode_pronunciation_header(config)

    json.loads(__import__("base64").b64decode(header))
    assert decode_pronunciation_header(header) == config


def test_a_config_without_reference_text_is_refused() -> None:
    with pytest.raises(CaptConfigurationError, match="ReferenceText"):
        build_pronunciation_config("")


@pytest.mark.parametrize(
    "overrides",
    [
        {"Granularity": "Sentence"},
        {"Dimension": "Full"},
        {"GradingSystem": "TenPoint"},
        {"PhonemeAlphabet": "ARPABET"},
    ],
)
def test_the_documented_header_validation_rejects_invalid_values(
    overrides: dict[str, Any],
) -> None:
    config = {**build_pronunciation_config(REFERENCE), **overrides}
    with pytest.raises(CaptConfigurationError):
        azure.validate_pronunciation_config(config)


def test_nbest_phonemes_is_validated_against_the_documented_range() -> None:
    assert azure.validate_pronunciation_config(
        build_pronunciation_config(REFERENCE, nbest_phonemes=5)
    )
    invalid = {**build_pronunciation_config(REFERENCE), "NBestPhonemeCount": "9"}
    with pytest.raises(CaptConfigurationError, match="NBestPhonemeCount"):
        azure.validate_pronunciation_config(invalid)


def test_the_generated_profile_sets_region_params_and_free_hours() -> None:
    config = CaptConfig.from_settings()

    assert config.provider == "azure-speech"
    assert config.region == "brazilsouth"
    assert config.granularity == "Phoneme"
    assert config.phoneme_alphabet == "IPA"
    assert config.prosody is True and config.miscue is True
    assert config.nbest_phonemes == 5
    assert config.prosody_locale == "en-US", "ADR-019: prosody is an en-US pass"
    assert config.language == "en-GB", "AGENTS.md: en-GB is the canonical default"
    assert config.free_hours_per_month == 5.0
    assert float(config.cost_usd_per_hour) > 0.0


def test_the_region_falls_back_to_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AZURE_SPEECH_REGION", "eastus")
    get_settings.cache_clear()
    ext_config.clear_config_cache()

    assert CaptConfig.from_settings().region == "eastus"


def test_the_plan_locale_that_is_already_en_us_runs_one_pass() -> None:
    client = FakeAzureClient()
    assert client.pass_specs("en-US") == (("en-US", PURPOSE_ASSESSMENT, True),)


def test_the_en_gb_plan_locale_runs_two_passes() -> None:
    client = FakeAzureClient()
    assert client.pass_specs("en-GB") == (
        ("en-GB", PURPOSE_ASSESSMENT, False),
        ("en-US", PURPOSE_PROSODY, True),
    )


def test_disabling_prosody_runs_a_single_pass() -> None:
    client = FakeAzureClient()
    assert client.pass_specs("en-GB", enable_prosody=False) == (
        ("en-GB", PURPOSE_ASSESSMENT, False),
    )


def test_the_configured_client_needs_a_key() -> None:
    with pytest.raises(CaptConfigurationError, match="AZURE_SPEECH_KEY"):
        AzureSpeechClient.from_settings()


def test_the_sdk_adapter_is_behind_a_lazy_import(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(azure, "sdk_available", lambda: False)
    rest = azure.build_client(settings=azure.ExtSettings(AZURE_SPEECH_KEY="key"))
    assert isinstance(rest, AzureSpeechClient)
    assert not isinstance(rest, AzureSdkAdapter)

    monkeypatch.setattr(azure, "sdk_available", lambda: True)
    sdk = azure.build_client(settings=azure.ExtSettings(AZURE_SPEECH_KEY="key"))
    assert isinstance(sdk, AzureSdkAdapter)


# --------------------------------------------------------------------------- #
# Segmentation and reference splitting
# --------------------------------------------------------------------------- #
def test_audio_up_to_thirty_seconds_is_one_request() -> None:
    client = FakeAzureClient()
    planned = client.plan_requests(_wav(29_000), reference_text=REFERENCE, enable_prosody=False)

    assert len(planned) == 1
    assert planned[0].duration_ms == 29_000
    assert planned[0].audio.startswith(b"RIFF")


def test_audio_over_thirty_seconds_is_segmented() -> None:
    client = FakeAzureClient()
    planned = client.plan_requests(_wav(65_000), reference_text=REFERENCE, enable_prosody=False)

    assert len(planned) == 3
    assert [request.duration_ms for request in planned] == [30_000, 30_000, 5_000]
    frames = 0
    for request in planned:
        with wave.open(io.BytesIO(request.audio), "rb") as reader:
            assert reader.getframerate() == 16_000
            frames += reader.getnframes()
    assert frames == 65_000 * 16


def test_segmented_audio_disables_miscue_and_flags_manual_comparison() -> None:
    client = FakeAzureClient()
    planned = client.plan_requests(
        _wav(35_000), reference_text=REFERENCE, reference_words=(), enable_prosody=False
    )

    assert len(planned) == 2
    assert all(request.miscue is False for request in planned)
    assert all(request.pronunciation["EnableMiscue"] == "False" for request in planned)
    assert all(MAX_SEGMENT_MS >= request.duration_ms for request in planned)

    assessment = _assessment(
        [_locale_pass([_result(start_ms=0, end_ms=30_000), _result(start_ms=30_000, end_ms=35_000)])],
        audio_duration_ms=35_000,
        segmented=True,
        miscue_manual=True,
    )
    assert assessment.segmented is True and assessment.miscue_manual is True


def test_the_reference_text_is_split_by_the_verbatim_timings() -> None:
    client = FakeAzureClient()
    words = (
        ReferenceWord("one", 0.0, 1000.0),
        ReferenceWord("two", 5000.0, 6000.0),
        ReferenceWord("three", 32_000.0, 33_000.0),
        ReferenceWord("four", 45_000.0, 46_000.0),
        ReferenceWord("five", 62_000.0, 63_000.0),
    )
    planned = client.plan_requests(
        _wav(65_000),
        reference_text="one two three four five",
        reference_words=words,
        enable_prosody=False,
    )

    assert [request.reference_text for request in planned] == [
        "one two",
        "three four",
        "five",
    ]


def test_the_reference_text_without_timings_is_split_evenly() -> None:
    client = FakeAzureClient()
    planned = client.plan_requests(
        _wav(65_000), reference_text="a b c d e f", enable_prosody=False
    )

    assert [request.reference_text for request in planned] == ["a b", "c d", "e f"]


def test_audio_outside_the_adr006_format_is_rejected() -> None:
    with pytest.raises(CaptAudioError, match="16 kHz mono"):
        azure.segment_wav(_wav(1000, sample_rate=8000))
    with pytest.raises(CaptAudioError, match="16 kHz mono"):
        azure.segment_wav(_wav(1000, channels=2))
    with pytest.raises(CaptAudioError):
        azure.segment_wav(b"not a wav")
    with pytest.raises(CaptAudioError):
        azure.segment_wav(b"")


def test_the_budget_estimate_counts_every_locale_pass() -> None:
    client = FakeAzureClient()
    assert client.estimate_seconds(_wav(10_000)) == pytest.approx(20.0)
    assert client.estimate_seconds(_wav(10_000), enable_prosody=False) == pytest.approx(10.0)


# --------------------------------------------------------------------------- #
# REST transport (respx)
# --------------------------------------------------------------------------- #
AZURE_URL = (
    "https://brazilsouth.stt.speech.microsoft.com/speech/recognition/conversation/"
    "cognitiveservices/v1"
)


def _azure_route(mock: respx.MockRouter, payload: Mapping[str, Any] | None = None) -> respx.Route:
    return mock.post(url__regex=r"https://brazilsouth\.stt\.speech\.microsoft\.com/.*").mock(
        return_value=httpx.Response(200, json=payload or _payload())
    )


async def test_the_client_posts_the_documented_request() -> None:
    client = AzureSpeechClient(api_key="secret", config=CaptConfig.from_settings())
    wav = _wav(1000)
    with respx.mock() as mock:
        route = _azure_route(mock)
        assessment = await client.assess(wav, reference_text=REFERENCE, enable_prosody=False)
    await client.aclose()

    assert route.call_count == 1
    request = route.calls.last.request
    assert str(request.url).startswith(AZURE_URL)
    assert request.url.params["language"] == "en-GB"
    assert request.url.params["format"] == "detailed"
    assert request.headers["Ocp-Apim-Subscription-Key"] == "secret"
    assert request.headers["Content-Type"] == WAV_CONTENT_TYPE
    assert request.headers["Accept"] == "application/json"
    assert request.content == wav
    header = decode_pronunciation_header(request.headers["Pronunciation-Assessment"])
    assert header["ReferenceText"] == REFERENCE
    assert header["Granularity"] == "Phoneme"
    assert header["PhonemeAlphabet"] == "IPA"
    assert header["NBestPhonemeCount"] == "5"
    assert header["EnableMiscue"] == "True"
    assert "EnableProsodyAssessment" not in header
    assert assessment.requests == 1


async def test_the_prosody_pass_is_a_second_request_in_en_us() -> None:
    client = AzureSpeechClient(api_key="secret", config=CaptConfig.from_settings())
    with respx.mock() as mock:
        route = _azure_route(mock)
        assessment = await client.assess(_wav(1000), reference_text=REFERENCE)
    await client.aclose()

    assert route.call_count == 2
    requests = [call.request for call in route.calls]
    languages = [request.url.params["language"] for request in requests]
    assert languages == ["en-GB", "en-US"]
    headers = [
        decode_pronunciation_header(request.headers["Pronunciation-Assessment"])
        for request in requests
    ]
    assert "EnableProsodyAssessment" not in headers[0]
    assert headers[1]["EnableProsodyAssessment"] == "True"
    assert assessment.prosody_pass is not None
    assert assessment.prosody_pass.language == "en-US"


@pytest.mark.parametrize("status", [401, 403])
async def test_auth_failures_are_typed(status: int) -> None:
    client = AzureSpeechClient(api_key="bad", config=CaptConfig.from_settings())
    with respx.mock() as mock:
        _azure_route(mock).mock(return_value=httpx.Response(status, json={"error": "denied"}))
        with pytest.raises(CaptAuthError):
            await client.assess(_wav(1000), reference_text=REFERENCE, enable_prosody=False)
    await client.aclose()


async def test_rate_limit_is_retryable() -> None:
    client = AzureSpeechClient(api_key="secret", config=CaptConfig.from_settings())
    with respx.mock() as mock:
        _azure_route(mock).mock(return_value=httpx.Response(429, json={"error": "slow down"}))
        with pytest.raises(CaptRateLimitError):
            await client.assess(_wav(1000), reference_text=REFERENCE, enable_prosody=False)
    await client.aclose()


async def test_a_server_error_is_a_provider_error() -> None:
    client = AzureSpeechClient(api_key="secret", config=CaptConfig.from_settings())
    with respx.mock() as mock:
        _azure_route(mock).mock(return_value=httpx.Response(503, text="unavailable"))
        with pytest.raises(CaptProviderError, match="503"):
            await client.assess(_wav(1000), reference_text=REFERENCE, enable_prosody=False)
    await client.aclose()


async def test_a_timeout_is_a_timeout_error() -> None:
    client = AzureSpeechClient(api_key="secret", config=CaptConfig.from_settings())
    with respx.mock() as mock:
        _azure_route(mock).mock(side_effect=httpx.ConnectTimeout("too slow"))
        with pytest.raises(CaptTimeoutError):
            await client.assess(_wav(1000), reference_text=REFERENCE, enable_prosody=False)
    await client.aclose()


@pytest.mark.parametrize("status", ["NoMatch", "InitialSilenceTimeout", "BabbleTimeout"])
async def test_silence_is_never_retried_as_an_error(status: str) -> None:
    client = AzureSpeechClient(api_key="secret", config=CaptConfig.from_settings())
    with respx.mock() as mock:
        _azure_route(mock, {"RecognitionStatus": status})
        with pytest.raises(CaptNoSpeechError):
            await client.assess(_wav(1000), reference_text=REFERENCE, enable_prosody=False)
    await client.aclose()


async def test_a_provider_payload_without_nbest_is_a_provider_error() -> None:
    client = AzureSpeechClient(api_key="secret", config=CaptConfig.from_settings())
    with respx.mock() as mock:
        _azure_route(mock, {"RecognitionStatus": "Success", "NBest": []})
        with pytest.raises(CaptNoSpeechError):
            await client.assess(_wav(1000), reference_text=REFERENCE, enable_prosody=False)
    await client.aclose()


# --------------------------------------------------------------------------- #
# Normalisation → acoustic_evidence
# --------------------------------------------------------------------------- #
def test_a_golden_payload_normalises_to_the_canonical_schema() -> None:
    assessment = _assessment([_locale_pass([_result()])])
    evidence = normalize.normalize_assessment(
        assessment, utterance_id=UTTERANCE_ID, mode="scripted", reference_text=REFERENCE
    )

    model = normalize.acoustic_evidence_model()
    validated = model.model_validate(evidence)
    assert validated.engine == "azure"
    assert str(validated.utterance_id) == str(UTTERANCE_ID)
    assert validated.mode == "scripted"
    assert validated.reference_text == REFERENCE
    assert validated.audio_duration_ms == 3000
    assert validated.overall.accuracy_score == pytest.approx(72.5)


def test_the_word_and_phoneme_level_fields_are_normalised() -> None:
    evidence = normalize.normalize_assessment(
        _assessment([_locale_pass([_result()])]),
        utterance_id=UTTERANCE_ID,
        mode="spontaneous",
        reference_text=REFERENCE,
    )

    words = evidence["words"]
    assert [word["word"] for word in words] == ["the", "ship", "left"]
    ship = words[1]
    assert ship["accuracy_score"] == pytest.approx(42.0)
    assert ship["error_type"] == "mispronunciation"
    assert ship["offset_ms"] == 300
    phonemes = ship["phonemes"]
    assert phonemes[1]["phoneme"] == "ɪ"
    assert phonemes[1]["heard"] == "i"
    assert phonemes[1]["expected"] is True
    assert phonemes[1]["score"] == pytest.approx(40.0)


def test_word_offsets_are_shifted_by_the_segment_start() -> None:
    second_payload = _payload()
    second_payload["NBest"][0]["Words"][1]["Offset"] = 500000
    assessment = _assessment(
        [
            _locale_pass(
                [
                    _result(start_ms=0, end_ms=30_000),
                    _result(second_payload, start_ms=30_000, end_ms=35_000),
                ]
            ),
        ],
        audio_duration_ms=35_000,
        segmented=True,
    )

    evidence = normalize.normalize_assessment(
        assessment, utterance_id=UTTERANCE_ID, mode="spontaneous", reference_text=REFERENCE
    )

    offsets = [word["offset_ms"] for word in evidence["words"]]
    assert offsets[0] == 0
    assert offsets[4] == 30_050, "the second segment is back on the original timeline"


def test_the_full_text_scores_are_duration_weighted() -> None:
    loud = _scored_payload(90.0)
    quiet = _scored_payload(50.0)
    assessment = _assessment(
        [
            _locale_pass(
                [
                    _result(loud, start_ms=0, end_ms=10_000),
                    _result(quiet, start_ms=10_000, end_ms=30_000),
                ]
            )
        ],
        audio_duration_ms=30_000,
        segmented=True,
    )

    evidence = normalize.normalize_assessment(
        assessment, utterance_id=UTTERANCE_ID, mode="spontaneous", reference_text=REFERENCE
    )

    assert evidence["overall"]["accuracy_score"] == pytest.approx(63.3333, abs=1e-3)


def test_prosody_feedback_sets_the_break_and_intonation_flags() -> None:
    payload = _payload()
    words = payload["NBest"][0]["Words"]
    words[1]["Feedback"]["Prosody"]["Break"]["UnexpectedBreak"] = {"Confidence": 0.92}
    words[1]["Feedback"]["Prosody"]["Intonation"] = {
        "ErrorTypes": ["Monotone"],
        "Monotone": {"Confidence": 0.4},
    }
    assessment = _assessment(
        [
            _locale_pass([_result(payload)]),
            _locale_pass(
                [_result(payload, language="en-US", purpose=PURPOSE_PROSODY, prosody=True)],
                language="en-US",
                purpose=PURPOSE_PROSODY,
                prosody=True,
            ),
        ]
    )

    evidence = normalize.normalize_assessment(
        assessment, utterance_id=UTTERANCE_ID, mode="spontaneous", reference_text=REFERENCE
    )

    prosody = evidence["prosody"]
    assert prosody is not None
    assert prosody["unexpected_break"] is True
    assert prosody["missing_break"] is True
    assert prosody["monotone"] is True
    assert prosody["stress_score"] is None
    assert evidence["overall"]["prosody_score"] == pytest.approx(81.0)


def test_the_sdk_nested_shape_is_parsed_like_the_rest_shape() -> None:
    rest = normalize.normalize_assessment(
        _assessment([_locale_pass([_result()])]),
        utterance_id=UTTERANCE_ID,
        mode="scripted",
        reference_text=REFERENCE,
    )
    nested = copy.deepcopy(GOLDEN_PAYLOAD)
    nbest = nested["NBest"][0]
    nbest["PronunciationAssessment"] = {
        "AccuracyScore": nbest.pop("AccuracyScore"),
        "FluencyScore": nbest.pop("FluencyScore"),
        "ProsodyScore": nbest.pop("ProsodyScore"),
        "CompletenessScore": nbest.pop("CompletenessScore"),
        "PronScore": nbest.pop("PronScore"),
    }
    for word in nbest["Words"]:
        word["PronunciationAssessment"] = {
            "AccuracyScore": word.pop("AccuracyScore"),
            "ErrorType": word.pop("ErrorType"),
        }
        for phoneme in word["Phonemes"]:
            phoneme["PronunciationAssessment"] = {"AccuracyScore": phoneme.pop("AccuracyScore")}
    sdk = normalize.normalize_assessment(
        _assessment([_locale_pass([_result(nested)])]),
        utterance_id=UTTERANCE_ID,
        mode="scripted",
        reference_text=REFERENCE,
    )

    assert sdk["overall"] == rest["overall"]
    assert [word["accuracy_score"] for word in sdk["words"]] == [
        word["accuracy_score"] for word in rest["words"]
    ]
    assert sdk["deviations"] == rest["deviations"]


@pytest.mark.parametrize(
    ("provider_type", "expected"),
    [("Omission", "omission"), ("Insertion", "insertion"), ("None", "none")],
)
def test_miscue_error_types_are_mapped(provider_type: str, expected: str) -> None:
    payload = _payload()
    payload["NBest"][0]["Words"][2]["ErrorType"] = provider_type

    evidence = normalize.normalize_assessment(
        _assessment([_locale_pass([_result(payload)])]),
        utterance_id=UTTERANCE_ID,
        mode="scripted",
        reference_text=REFERENCE,
    )

    assert evidence["words"][2]["error_type"] == expected


def test_prosody_is_null_when_the_prosody_pass_was_not_requested() -> None:
    payload = _payload()
    payload["NBest"][0].pop("ProsodyScore")
    for word in payload["NBest"][0]["Words"]:
        word.pop("Feedback", None)
    evidence = normalize.normalize_assessment(
        _assessment([_locale_pass([_result(payload, prosody=False)])]),
        utterance_id=UTTERANCE_ID,
        mode="spontaneous",
        reference_text=REFERENCE,
    )

    assert evidence["prosody"] is None
    assert evidence["overall"]["prosody_score"] is None


async def test_a_failing_prosody_pass_degrades_instead_of_discarding_the_evidence() -> None:
    # The fake raises for the en-US pass only; the en-GB assessment must survive.
    client = FakeAzureClient(fail_languages=("en-US",))

    assessment = await client.assess(
        _wav(3000), reference_text=REFERENCE, language="en-GB"
    )
    await client.aclose()

    assert assessment.prosody_pass is not None
    assert assessment.prosody_pass.segments == ()
    assert assessment.prosody_pass.error.startswith("CaptProviderError")
    evidence = normalize.normalize_assessment(
        assessment, utterance_id=UTTERANCE_ID, mode="spontaneous", reference_text=REFERENCE
    )
    assert evidence["prosody"] is None
    assert evidence["overall"]["accuracy_score"] == pytest.approx(72.5)


def test_a_prosody_pass_failure_keeps_the_main_evidence() -> None:
    assessment = _assessment(
        [
            _locale_pass([_result()]),
            _locale_pass(
                [],
                language="en-US",
                purpose=PURPOSE_PROSODY,
                prosody=True,
                error="CaptProviderError: scripted failure",
            ),
        ]
    )

    evidence = normalize.normalize_assessment(
        assessment, utterance_id=UTTERANCE_ID, mode="spontaneous", reference_text=REFERENCE
    )

    assert evidence["prosody"] is None
    assert evidence["overall"]["accuracy_score"] == pytest.approx(72.5)


def test_an_unknown_mode_is_rejected() -> None:
    with pytest.raises(CaptNormalizationError, match="mode"):
        normalize.normalize_assessment(
            _assessment([_locale_pass([_result()])]),
            utterance_id=UTTERANCE_ID,
            mode="freeform",
            reference_text=REFERENCE,
        )


# --------------------------------------------------------------------------- #
# Taxonomy mapping
# --------------------------------------------------------------------------- #
def test_the_mapping_agrees_with_the_canonical_taxonomy() -> None:
    assert taxonomy_map.mapping_problems() == []
    taxonomy_map.validate_mapping()


def _observation(name: str, phonemes: Sequence[tuple[str, str | None, float]], **kwargs: Any) -> taxonomy_map.WordObservation:
    return taxonomy_map.WordObservation(
        word=name,
        accuracy=kwargs.pop("accuracy", 40.0),
        phonemes=tuple(
            taxonomy_map.PhonemeMatch(expected, heard, score)
            for expected, heard, score in phonemes
        ),
        **kwargs,
    )


def test_the_vowel_collapse_rules_come_from_pb_en_yaml() -> None:
    cases = [
        (("ɪ", "i", 40.0), "vowel_collapse", "vowel_i_ih_merge"),
        (("æ", "ɛ", 35.0), "vowel_collapse", "vowel_e_ae_merge"),
        (("ʊ", "u", 30.0), "vowel_collapse", "vowel_u_uh_merge"),
    ]
    for phoneme, taxonomy, pattern_key in cases:
        deviations = taxonomy_map.deviations_for(
            _observation("word", [("w", None, 100.0), phoneme, ("d", None, 100.0)])
        )
        assert [deviation.taxonomy for deviation in deviations] == [taxonomy]
        assert pattern_key in deviations[0].rule


def test_the_palatalization_rules_cover_medial_and_final_t() -> None:
    medial = taxonomy_map.deviations_for(
        _observation("team", [("t", "tʃ", 30.0), ("i", None, 80.0), ("m", None, 90.0)])
    )
    assert medial[0].taxonomy == "pb_palatalization"
    assert "palatalization_t_before_i" in medial[0].rule

    final = taxonomy_map.deviations_for(
        _observation("about", [("aʊ", None, 90.0), ("t", "tʃ", 25.0)])
    )
    assert "palatalization_final_t" in final[0].rule

    voiced = taxonomy_map.deviations_for(_observation("due", [("d", "dʒ", 30.0)]))
    assert voiced[0].taxonomy == "pb_palatalization"
    assert "palatalization_d_before_i" in voiced[0].rule


def test_the_epenthesis_rules_cover_the_three_pattern_keys() -> None:
    initial = taxonomy_map.deviations_for(_observation("sky", [("s", "ɪ", 20.0), ("k", None, 80.0)]))
    assert "epenthesis_initial_s_cluster" in initial[0].rule

    worked = taxonomy_map.deviations_for(
        _observation("worked", [("k", None, 90.0), ("t", "ɪ", 20.0)])
    )
    assert "epenthesis_ed_suffix" in worked[0].rule

    coda = taxonomy_map.deviations_for(_observation("dog", [("d", None, 90.0), ("g", "i", 20.0)]))
    assert "epenthesis_final_coda" in coda[0].rule


def test_the_prosody_errors_map_to_stress_timing() -> None:
    cases = {
        "unexpected_break": "even_syllable_timing",
        "missing_break": "even_syllable_timing",
        "monotone": "lexical_stress_shift",
    }
    for error_type, pattern_key in cases.items():
        deviations = taxonomy_map.deviations_for(
            _observation(
                "record",
                [("ɹ", None, 90.0), ("ɛ", None, 80.0)],
                error_type=error_type,
            )
        )
        assert [deviation.taxonomy for deviation in deviations] == ["stress_timing"]
        assert pattern_key in deviations[0].rule


def test_no_deviation_is_made_from_a_confident_phoneme() -> None:
    deviations = taxonomy_map.deviations_for(
        _observation("ship", [("ɪ", "i", 92.0)], accuracy=95.0)
    )
    assert deviations == ()


def test_an_unmapped_phoneme_pair_produces_no_invented_taxonomy() -> None:
    assert taxonomy_map.deviations_for(_observation("box", [("b", "p", 30.0)])) == ()


def test_deviations_respect_the_schema_length_caps() -> None:
    long_word = "x" * 200
    long_phonemes = [("ɪ", "i", 10.0) for _ in range(150)]
    deviations = taxonomy_map.deviations_for(
        _observation(long_word, long_phonemes, accuracy=20.0)
    )

    deviation = deviations[0].as_dict()
    assert len(deviation["word"]) <= taxonomy_map.MAX_WORD_CHARS
    assert len(deviation["expected_ipa"]) <= taxonomy_map.MAX_IPA_CHARS
    assert len(deviation["heard_ipa"]) <= taxonomy_map.MAX_IPA_CHARS
    assert len(deviation["rule"]) <= taxonomy_map.MAX_RULE_CHARS


def test_the_mapper_only_emits_canonical_acoustic_taxonomies() -> None:
    for taxonomy in taxonomy_map.ACOUSTIC_TAXONOMIES:
        assert taxonomy in taxonomy_map.pb_en()
        assert taxonomy in (ext_config.taxonomy_keys().get("taxonomy") or {})


# --------------------------------------------------------------------------- #
# Worker: utterance.verbatim_ready → azure_capt_json → capt_ready
# --------------------------------------------------------------------------- #
async def test_the_worker_writes_the_evidence_and_publishes_capt_ready(
    session, patched_scope, audio_store, bus: EventBus
) -> None:
    voice_session, row = await _turn(session, audio_store)
    client = FakeAzureClient()
    queue = bus.subscribe("utterance.capt_ready")

    outcome = await handle(
        _envelope(row.id, voice_session.id), client=client, store=UtteranceAudioStore(audio_store)
    )

    assert outcome.updated is True and outcome.reason == "assessed"
    assert outcome.requests == 2, "en-GB assessment + en-US prosody pass"
    stored = await _stored_row(session, row.id)
    assert stored.azure_capt_json is not None
    assert stored.azure_capt_json["engine"] == "azure"
    assert stored.azure_capt_json["mode"] == "spontaneous"
    assert stored.azure_capt_json["reference_text"] == REFERENCE
    normalize.validate_evidence(stored.azure_capt_json)

    envelope = queue.get_nowait()
    assert envelope.event == "utterance.capt_ready"
    assert envelope.key == f"{row.id}:azure"
    assert envelope.payload == {
        "utterance_id": str(row.id),
        "session_id": str(voice_session.id),
        "engine": "azure",
    }


async def test_the_worker_records_one_usage_row_per_request(
    session, patched_scope, audio_store, bus: EventBus
) -> None:
    voice_session, row = await _turn(session, audio_store)
    await handle(
        _envelope(row.id, voice_session.id),
        client=FakeAzureClient(),
        store=UtteranceAudioStore(audio_store),
    )

    usage = [item for item in await _usage_rows(session) if item.profile == "capt_primary"]
    assert len(usage) == 2
    assert {item.provider for item in usage} == {"azure-speech"}
    assert {item.unit for item in usage} == {"audio_seconds"}
    assert {float(item.qty) for item in usage} == {3.0}
    assert {item.session_id for item in usage} == {voice_session.id}
    assert all(float(item.cost_usd) > 0.0 for item in usage), "elite is the paid S0 tier"
    assert {item.meta["purpose"] for item in usage} == {"assessment", "prosody"}


async def test_capt_ready_is_published_only_after_the_commit(
    session, patched_scope, audio_store, engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    voice_session, row = await _turn(session, audio_store)
    seen: list[bool] = []

    class CommitSpyBus:
        calls: list[tuple[str, str, dict[str, Any]]] = []

        async def publish(self, event: str, key: str, payload: dict[str, Any]) -> str:
            factory = session_factory(engine)
            async with factory() as fresh:
                persisted = await fresh.get(Utterance, uuid.UUID(payload["utterance_id"]))
            seen.append(persisted is not None and persisted.azure_capt_json is not None)
            self.calls.append((event, key, payload))
            return "1-1"

    monkeypatch.setattr(capt_worker, "get_bus", lambda: CommitSpyBus())
    await handle(
        _envelope(row.id, voice_session.id),
        client=FakeAzureClient(),
        store=UtteranceAudioStore(audio_store),
    )

    assert seen == [True], "the row is committed before the ready event is published"


async def test_the_worker_is_idempotent_for_the_same_turn(
    session, patched_scope, audio_store, bus: EventBus
) -> None:
    voice_session, row = await _turn(session, audio_store)
    client = FakeAzureClient()
    store = UtteranceAudioStore(audio_store)
    queue = bus.subscribe("utterance.capt_ready")

    first = await handle(_envelope(row.id, voice_session.id), client=client, store=store)
    second = await handle(_envelope(row.id, voice_session.id), client=client, store=store)

    assert first.updated is True
    assert second.updated is False and second.reason == "already_done"
    assert len(client.requests_seen) == 2, "the second delivery never calls the provider again"
    usage = [item for item in await _usage_rows(session) if item.profile == "capt_primary"]
    assert len(usage) == 2, "one assessment, one billing row per request"
    assert queue.qsize() == 1, "the ready event is deduplicated by the bus"


async def test_the_spontaneous_reference_text_is_the_verbatim(
    session, patched_scope, audio_store, bus: EventBus
) -> None:
    dialogue = "It is very important to align the timeline."
    verbatim = "Is very important to align the timeline."
    voice_session, row = await _turn(
        session, audio_store, verbatim=verbatim, dialogue=dialogue
    )
    client = FakeAzureClient()

    await handle(
        _envelope(row.id, voice_session.id), client=client, store=UtteranceAudioStore(audio_store)
    )

    assert {request.reference_text for request in client.requests_seen} == {verbatim}
    stored = await _stored_row(session, row.id)
    assert stored.azure_capt_json["reference_text"] == verbatim
    assert stored.transcript_stream == dialogue, "the dialogue STT is untouched"


async def test_a_turn_without_verbatim_is_skipped(
    session, patched_scope, audio_store
) -> None:
    voice_session, row = await _turn(session, audio_store, verbatim=None)
    client = FakeAzureClient()

    outcome = await handle(
        _envelope(row.id, voice_session.id), client=client, store=UtteranceAudioStore(audio_store)
    )

    assert outcome.reason == "no_verbatim" and outcome.updated is False
    assert client.requests_seen == []


async def test_a_turn_without_audio_is_skipped(session, patched_scope, audio_store) -> None:
    voice_session = VoiceSession(
        user_id=USER_ID, kind="conversation", engine="cascade", started_at=FROZEN
    )
    session.add(voice_session)
    await session.flush()
    row = Utterance(
        session_id=voice_session.id,
        user_id=USER_ID,
        turn_index=0,
        speaker="learner",
        transcript_stream="Only the dialogue STT saw this turn.",
        transcript_verbatim="Only the dialogue STT saw this turn.",
    )
    session.add(row)
    await session.commit()
    client = FakeAzureClient()

    outcome = await handle(
        _envelope(row.id, voice_session.id), client=client, store=UtteranceAudioStore(audio_store)
    )

    assert outcome.reason == "no_audio"
    assert client.requests_seen == []


async def test_an_event_for_a_missing_utterance_is_not_retried(
    session, patched_scope, audio_store
) -> None:
    client = FakeAzureClient()
    outcome = await handle(
        _envelope(uuid.uuid4(), uuid.uuid4()),
        client=client,
        store=UtteranceAudioStore(audio_store),
    )

    assert outcome.reason == "missing"
    assert client.requests_seen == []


async def test_no_speech_leaves_the_row_without_evidence(
    session, patched_scope, audio_store, bus: EventBus
) -> None:
    voice_session, row = await _turn(session, audio_store)
    client = FakeAzureClient({"RecognitionStatus": "NoMatch"})
    queue = bus.subscribe("utterance.capt_ready")

    outcome = await handle(
        _envelope(row.id, voice_session.id), client=client, store=UtteranceAudioStore(audio_store)
    )

    assert outcome.reason == "no_speech" and outcome.updated is False
    stored = await _stored_row(session, row.id)
    assert stored.azure_capt_json is None
    assert queue.empty()
    assert [item for item in await _usage_rows(session) if item.profile == "capt_primary"] == []


async def test_the_free_tier_refuses_before_the_paid_call(
    session,
    patched_scope,
    audio_store,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    voice_session, row = await _turn(session, audio_store)
    monkeypatch.setattr(azure, "capt_tier", lambda profile=None: "F0")
    await _seed_usage(session, hours=5.0)
    client = FakeAzureClient()

    outcome = await handle(
        _envelope(row.id, voice_session.id), client=client, store=UtteranceAudioStore(audio_store)
    )

    assert outcome.reason == "budget_refused"
    assert client.requests_seen == [], "the F0 allowance was spent before the request"
    stored = await _stored_row(session, row.id)
    assert stored.azure_capt_json is None


async def test_the_free_tier_within_the_allowance_is_billed_at_zero(
    session, patched_scope, audio_store, monkeypatch: pytest.MonkeyPatch
) -> None:
    voice_session, row = await _turn(session, audio_store)
    monkeypatch.setattr(azure, "capt_tier", lambda profile=None: "F0")
    await _seed_usage(session, hours=1.0)

    await handle(
        _envelope(row.id, voice_session.id),
        client=FakeAzureClient(),
        store=UtteranceAudioStore(audio_store),
    )

    usage = [item for item in await _usage_rows(session) if item.profile == "capt_primary"]
    free = [item for item in usage if item.meta.get("free_tier") is True]
    assert len(free) == 2
    assert all(float(item.cost_usd) == 0.0 for item in free)
    assert all(item.meta["azure_tier"] == "F0" for item in free)


def test_the_capt_worker_group_is_registered() -> None:
    assert GROUPS["capt"] == (
        ("utterance.verbatim_ready",),
        "app.ext.capt.worker:handle",
    )


# --------------------------------------------------------------------------- #
# Synchronous take path (< 2 s p50)
# --------------------------------------------------------------------------- #
async def test_evaluate_take_returns_schema_valid_evidence_fast() -> None:
    clock = FakeClock()
    client = FakeAzureClient(clock=clock, provider_latency_ms=400.0)

    take = await evaluate_take(
        _wav(3000),
        reference_text=REFERENCE,
        mode="scripted",
        utterance_id=UTTERANCE_ID,
        client=client,
        record=False,
        clock=clock,
    )

    normalize.validate_evidence(take.evidence)
    assert take.requests == 2
    assert len(client.requests_seen) == 2, "one request per locale pass, no polling"
    assert take.latency_ms == 800
    assert take.latency_ms < TAKE_LATENCY_P50_TARGET_MS
    assert take.provider_latency_ms == 800


async def test_the_scripted_take_uses_the_card_target_sentence() -> None:
    client = FakeAzureClient()
    target = "Send me the record."
    take = await evaluate_take(
        _wav(2000),
        reference_text=target,
        mode="scripted",
        client=client,
        record=False,
    )

    assert {request.reference_text for request in client.requests_seen} == {target}
    assert take.evidence["mode"] == "scripted"
    assert take.evidence["reference_text"] == target


async def test_the_spontaneous_take_uses_the_validated_verbatim() -> None:
    client = FakeAzureClient()
    verbatim = "Is very important to align the timeline."
    take = await evaluate_take(
        _wav(2000),
        reference_text=verbatim,
        mode="spontaneous",
        client=client,
        record=False,
    )

    assert {request.reference_text for request in client.requests_seen} == {verbatim}
    assert take.evidence["mode"] == "spontaneous"


async def test_evaluate_take_records_the_ledger(session) -> None:
    client = FakeAzureClient()
    take = await evaluate_take(
        _wav(2000),
        reference_text=REFERENCE,
        client=client,
        session=session,
        record=True,
    )

    assert len(take.usage_ids) == 2
    usage = [item for item in await _usage_rows(session) if item.profile == "capt_primary"]
    assert len(usage) == 2
    assert all(float(item.cost_usd) > 0.0 for item in usage)
    assert all(float(item.qty) == pytest.approx(2.0) for item in usage)


async def test_the_take_path_is_budget_gated_before_paying(
    session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(azure, "capt_tier", lambda profile=None: "F0")
    await _seed_usage(session, hours=5.0)
    client = FakeAzureClient()

    with pytest.raises(CaptBudgetError):
        await evaluate_take(
            _wav(2000),
            reference_text=REFERENCE,
            client=client,
            session=session,
            record=True,
        )
    assert client.requests_seen == []


def test_the_planned_seconds_cover_both_passes() -> None:
    client = FakeAzureClient()
    assert planned_seconds(_wav(3000), client=client) == pytest.approx(6.0)
    assert planned_seconds(_wav(3000), client=client, enable_prosody=False) == pytest.approx(3.0)


async def test_the_take_assessor_does_not_touch_the_network() -> None:
    client = FakeAzureClient()
    with respx.mock(assert_all_called=False) as mock:
        take = await TakeAssessor(client).assess(_wav(1000), reference_text=REFERENCE)
    assert len(mock.calls) == 0
    assert take.requests == 2


# --------------------------------------------------------------------------- #
# Evaluator
# --------------------------------------------------------------------------- #
def test_the_evaluator_scores_findings_by_word_and_taxonomy() -> None:
    manifest = __import__("eval.common", fromlist=["load_manifest"]).load_manifest()
    truth = [
        _finding(sample_id, taxonomy, word)
        for sample_id, taxonomy, word in __import__(
            "eval.eval_capt", fromlist=["phonetic_errors"]
        ).phonetic_errors(manifest)
    ]

    assert score([], manifest)["detection_rate"] == 0.0
    full = score(truth, manifest)
    assert full["detection_rate"] == 1.0
    assert full["precision"] == 1.0
    wrong = score([_finding("d01", "stress_timing", "ship")], manifest)
    assert wrong["hits"] == 0 and wrong["false_positives"] == 1
    assert score(truth + truth, manifest)["findings"] == len(truth), "duplicates are one finding"


def test_findings_are_derived_from_the_evidence_deviations() -> None:
    assessment = _assessment([_locale_pass([_result()])])
    evidence = normalize.normalize_assessment(
        assessment, utterance_id=UTTERANCE_ID, mode="scripted", reference_text=REFERENCE
    )

    findings = findings_from_evidence("d01", evidence)

    assert findings == [{"sample_id": "d01", "taxonomy": "vowel_collapse", "word": "ship"}]


def test_the_detection_gate_passes_at_seventy_percent() -> None:
    manifest = __import__("eval.common", fromlist=["load_manifest"]).load_manifest()
    truth = [
        _finding(sample_id, taxonomy, word)
        for sample_id, taxonomy, word in __import__(
            "eval.eval_capt", fromlist=["phonetic_errors"]
        ).phonetic_errors(manifest)
    ]
    hits = truth[: 7]

    report = build_report(
        manifest, hits, [800, 850, 900], evaluated=7, mode="offline"
    )

    assert report["detection_rate"] >= DETECTION_TARGET
    assert report["gate"]["passed"] is True


def test_the_detection_gate_fails_below_seventy_percent() -> None:
    manifest = __import__("eval.common", fromlist=["load_manifest"]).load_manifest()
    report = build_report(manifest, [], [], evaluated=9, mode="offline")

    assert report["gate"]["passed"] is False
    assert any("detection_rate" in failure for failure in report["gate"]["failures"])


def test_the_take_latency_gate_uses_p50() -> None:
    manifest = __import__("eval.common", fromlist=["load_manifest"]).load_manifest()
    truth = [
        _finding(sample_id, taxonomy, word)
        for sample_id, taxonomy, word in __import__(
            "eval.eval_capt", fromlist=["phonetic_errors"]
        ).phonetic_errors(manifest)
    ]
    slow = build_report(manifest, truth, [2_400, 2_500, 2_600], evaluated=9, mode="offline")
    quick = build_report(manifest, truth, [800, 900, 1_000], evaluated=9, mode="offline")

    assert slow["gate"]["passed"] is False
    assert any("take latency" in failure for failure in slow["gate"]["failures"])
    assert quick["gate"]["passed"] is True
    assert percentiles([100, 200, 300, 400])["p50"] in {200.0, 300.0}
    assert percentiles([]) == {"p50": 0.0, "p95": 0.0}


def test_the_gate_is_skipped_without_recordings() -> None:
    manifest = __import__("eval.common", fromlist=["load_manifest"]).load_manifest()
    report = build_report(manifest, [], [], evaluated=0, mode="dry-run")

    assert report["gate"]["passed"] is None
    assert "H1" in report["gate"]["reason"]


def test_the_live_evaluator_refuses_the_budget_before_any_call(tmp_path: Path) -> None:
    from eval.eval_capt import run_live

    audio = tmp_path / "d01_ship_sheep.wav"
    audio.write_bytes(_wav(1000))
    sample = Sample(
        id="d01",
        kind="deliberate_error",
        status="recorded",
        audio=audio.name,
        intended_text=REFERENCE,
        expected_verbatim=REFERENCE,
    )
    manifest = Manifest(version=1, audio_root=str(tmp_path), samples=(sample,))

    with pytest.raises(SystemExit, match="excede --budget"):
        run_live(manifest, tmp_path, budget_usd=0.0)


def test_the_offline_report_is_written(tmp_path: Path) -> None:
    from eval.eval_capt import main

    manifest = __import__("eval.common", fromlist=["load_manifest"]).load_manifest()
    truth = [
        _finding(sample_id, taxonomy, word)
        for sample_id, taxonomy, word in __import__(
            "eval.eval_capt", fromlist=["phonetic_errors"]
        ).phonetic_errors(manifest)
    ]
    findings_path = tmp_path / "findings.json"
    findings_path.write_text(json.dumps(truth[:7]), encoding="utf-8")
    latencies_path = tmp_path / "latencies.json"
    latencies_path.write_text(json.dumps([700, 800, 900]), encoding="utf-8")
    report_path = tmp_path / "capt.json"

    exit_code = main(
        [
            "--findings",
            str(findings_path),
            "--latencies",
            str(latencies_path),
            "--report",
            str(report_path),
        ]
    )

    assert exit_code == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["evaluator"] == "capt"
    assert report["detection_rate"] == pytest.approx(7 / 9, rel=1e-3)
    assert report["gate"]["passed"] is True
    assert load_findings(findings_path)[0] == truth[0]


def test_the_dry_run_needs_no_provider(tmp_path: Path) -> None:
    from eval.eval_capt import main

    report_path = tmp_path / "dry.json"
    assert main(["--dry-run", "--report", str(report_path)]) == 0
    assert not report_path.exists(), "a dry run writes no report unless asked"

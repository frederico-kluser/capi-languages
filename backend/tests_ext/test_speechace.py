"""The Speechace v9 adapter, offline (ROADMAP T5.2 acceptance criteria).

What is exercised here, with no provider, no network and no database server:

* the **flag gate** — off by default, on only for the ``ultra`` budget profile
  (§2.5/§3.6), checked before any paid request, plus the monthly cap of the
  optional providers (T2.3);
* the **two endpoints** — ``score/text`` with ``include_fluency=1`` and
  ``include_intonation=1`` for a scripted card (or a short turn with a validated
  verbatim) and ``score/speech`` at the end of a session and for spontaneous
  answers longer than 20 s (T5.2);
* the **normalisation** — both payloads become the same ``acoustic_evidence``
  contract as T5.1 (validated against the generated model) plus the
  Speechace-only fields: ``cefr_score``, ``articulation_rate``,
  ``mean_length_run``, ``all_pause_list``, ``stress_score`` and ``pitch_range``;
* the **cost ledger** — one ``ep.provider_usage`` row per request, unit
  ``units_15s`` and ``cost_usd=0`` (fixed monthly plan of §3.6);
* the **typed failures** — auth, rate limit, timeout, transport, unusable JSON
  and contract violations;
* the **§R4.4 comparison** — the report/eval path, the Azure × Speechace
  worksheet and the keep/drop recommendation; with no recording the worksheet
  says ``pendente`` and never a fabricated number.
"""

from __future__ import annotations

import copy
import io
import json
import uuid
import wave
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from sqlalchemy import select

from app.ext.capt import normalize, speechace
from app.ext.capt.azure import MODE_SCRIPTED, MODE_SPONTANEOUS, CaptNormalizationError
from app.ext.capt.speechace import (
    ENDPOINT_SPEECH,
    ENDPOINT_TEXT,
    EngineReport,
    EvaluationRun,
    EvaluationSample,
    SampleRun,
    SpeechaceAssessment,
    SpeechaceAudioError,
    SpeechaceAuthError,
    SpeechaceBudgetError,
    SpeechaceClient,
    SpeechaceConfig,
    SpeechaceConfigurationError,
    SpeechaceDisabledError,
    SpeechaceNormalizationError,
    SpeechaceProviderError,
    SpeechaceRateLimitError,
    SpeechaceTimeoutError,
)
from app.ext.core import config as ext_config
from app.ext.core.settings import get_settings
from app.ext.db.models import ProviderUsage, Utterance, VoiceSession
from app.ext.telemetry.usage import PriceNotFoundError, record_usage

FROZEN = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
USER_ID = 7
SESSION_ID = uuid.uuid4()
UTTERANCE_ID = uuid.uuid4()
REFERENCE = "The ship left the sheep behind."

#: The Speechace engine is kept for forks; the canonical profile is
#: ``provider: none`` (plan BYOK §0.5).  These tests install the fork profile and
#: the ``ultra`` flag it used to need, so the kept code still has a green suite;
#: the *disabled* canonical behaviour is asserted in ``test_premium_config.py``.
FORK_SPEECHACE_PROFILE: dict[str, Any] = {
    "provider": "speechace",
    "model": "v9",
    "params": {"include_fluency": 1, "include_intonation": 1},
    "cost_usd_per_month": 125,
    "flag": "ultra",
}


def install_fork_speechace_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    """Point ``ext_config`` at the fork Speechace profile (canonical: none)."""
    canonical = copy.deepcopy(ext_config.providers())
    canonical["profiles"]["capt_cefr"] = copy.deepcopy(FORK_SPEECHACE_PROFILE)
    real_read_yaml = ext_config.read_yaml
    real_flags = ext_config.profile_flags

    def read_yaml(relative_path: str) -> dict[str, Any]:
        if relative_path == "config/providers.yaml":
            return copy.deepcopy(canonical)
        return real_read_yaml(relative_path)

    def profile_flags(name: str | None = None) -> dict[str, Any]:
        data = dict(real_flags(name))
        resolved = name or ext_config.active_profile()
        data["capt_cefr"] = resolved == "ultra"
        return data

    monkeypatch.setattr(ext_config, "read_yaml", read_yaml)
    monkeypatch.setattr(ext_config, "profile_flags", profile_flags)
    ext_config.clear_config_cache()


@pytest.fixture(autouse=True)
def fork_speechace_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every Speechace test runs the fork configuration the module exercises."""
    install_fork_speechace_profile(monkeypatch)

#: The golden ``score/text`` payload (shape documented by K2 §2.4; unverified, §R1).
TEXT_PAYLOAD: dict[str, Any] = {
    "status": "success",
    "quota_remaining": 9876,
    "text_score": {
        "text": REFERENCE,
        "quality_score": 72.5,
        "fluency_score": 88.0,
        "intonation_score": 81.0,
        "cefr_score": "B2",
        "pitch_range": 145.5,
        "stress_score": 60.0,
        "all_pause_list": [
            {"start": 120, "duration": 25},
            {"start": 300, "duration": 40},
        ],
        "syllable_score_list": [
            {"syllable": "the", "stress_score": 55.0},
            {"syllable": "ship", "stress_score": 45.0},
        ],
        "word_score_list": [
            {
                "word": "the",
                "quality_score": 100.0,
                "error_type": "None",
                "phone_score_list": [{"phone": "ð", "quality_score": 100.0}],
            },
            {
                "word": "ship",
                "quality_score": 42.0,
                "error_type": "Mispronunciation",
                "phone_score_list": [
                    {"phone": "ʃ", "quality_score": 95.0},
                    {
                        "phone": "ɪ",
                        "quality_score": 40.0,
                        "sound_most_like": [
                            {"phone": "i", "score": 80.0},
                            {"phone": "ɪ", "score": 40.0},
                        ],
                    },
                    {"phone": "p", "quality_score": 100.0},
                ],
            },
            {
                "word": "left",
                "quality_score": 90.0,
                "error_type": "None",
                "phone_score_list": [
                    {"phone": "l", "quality_score": 100.0},
                    {"phone": "ɛ", "quality_score": 90.0},
                    {"phone": "f", "quality_score": 95.0},
                    {"phone": "t", "quality_score": 95.0},
                ],
            },
        ],
    },
}

#: The golden spontaneous payload (adds the fluency/CEFR fields of ``score/speech``).
SPEECH_PAYLOAD: dict[str, Any] = {
    "status": "success",
    "speech_score": {
        "quality_score": 68.0,
        "fluency_score": 74.0,
        "intonation_score": 65.0,
        "cefr_score": {"overall": "B1"},
        "articulation_rate": 3.7,
        "mean_length_run": 7.4,
        "stress_score": 62.0,
        "pitch_range": 132.0,
        "all_pause_list": [{"start_ms": 1500, "duration_ms": 300}],
        "word_score_list": [
            {
                "word": "well",
                "quality_score": 70.0,
                "error_type": "None",
                "phone_score_list": [
                    {"phone": "w", "quality_score": 95.0},
                    {"phone": "ɛ", "quality_score": 70.0},
                    {"phone": "l", "quality_score": 90.0},
                ],
            }
        ],
    },
}


# --------------------------------------------------------------------------- #
# Helpers and fakes
# --------------------------------------------------------------------------- #
def _wav(ms: float = 3000, *, sample_rate: int = 16_000, channels: int = 1) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(channels)
        writer.setsampwidth(2)
        writer.setframerate(sample_rate)
        writer.writeframes(b"\x10\x00" * int(sample_rate * ms / 1000) * channels)
    return buffer.getvalue()


def _config() -> SpeechaceConfig:
    return SpeechaceConfig.from_settings()


def _client(**kwargs: Any) -> SpeechaceClient:
    return SpeechaceClient(api_key="secret", config=_config(), **kwargs)


def _assessment(
    payload: Any = None,
    *,
    endpoint: str = ENDPOINT_TEXT,
    mode: str = MODE_SCRIPTED,
    duration_ms: int = 3000,
    latency_ms: int = 350,
) -> SpeechaceAssessment:
    return SpeechaceAssessment(
        endpoint=endpoint,
        mode=mode,
        payload=copy.deepcopy(payload if payload is not None else TEXT_PAYLOAD),
        latency_ms=latency_ms,
        duration_ms=duration_ms,
        units_15s=speechace.units_for(duration_ms),
        provider="speechace",
        model="v9",
    )


def _normalized(
    payload: Any = None,
    *,
    endpoint: str = ENDPOINT_TEXT,
    mode: str = MODE_SCRIPTED,
    duration_ms: int = 3000,
    reference_text: str | None = REFERENCE,
) -> speechace.SpeechaceNormalized:
    return speechace.normalize_assessment(
        _assessment(payload, endpoint=endpoint, mode=mode, duration_ms=duration_ms),
        utterance_id=UTTERANCE_ID,
        mode=mode,
        reference_text=reference_text,
    )


def _finding(sample_id: str, taxonomy: str, word: str) -> dict[str, str]:
    return {"sample_id": sample_id, "taxonomy": taxonomy, "word": word}


class FakeClock:
    """A monotonic clock the fake HTTP call advances by a scripted latency."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, ms: float) -> None:
        self.now += ms / 1000.0


class FakeSpeechaceClient(SpeechaceClient):
    """Scripted client: the real assessment contract, no HTTP and no provider."""

    def __init__(self, payloads: Any = None) -> None:
        super().__init__(api_key="test-key", config=_config())
        if payloads is None:
            items = [TEXT_PAYLOAD]
        elif isinstance(payloads, dict):
            items = [payloads]
        else:
            items = list(payloads)
        self.payloads = [copy.deepcopy(item) for item in items]
        self.calls: list[str] = []
        self.closed = 0

    async def assess(
        self,
        audio: bytes,
        *,
        reference_text: str | None = None,
        mode: str = MODE_SCRIPTED,
        end_of_session: bool = False,
        language: str | None = None,
    ) -> SpeechaceAssessment:
        duration_ms = speechace.audio_duration_ms(audio)
        endpoint = self.endpoint_for(
            mode=mode,
            duration_ms=duration_ms,
            end_of_session=end_of_session,
            reference_text=reference_text,
        )
        self.calls.append(endpoint)
        payload = self.payloads.pop(0) if len(self.payloads) > 1 else self.payloads[0]
        return SpeechaceAssessment(
            endpoint=endpoint,
            mode=mode,
            payload=payload,
            latency_ms=350,
            duration_ms=duration_ms,
            units_15s=speechace.units_for(duration_ms),
            provider="speechace",
            model="v9",
        )

    async def aclose(self) -> None:
        self.closed += 1


def _route(
    mock: respx.MockRouter,
    endpoint: str,
    response: httpx.Response | Exception | None = None,
) -> respx.Route:
    route = mock.post(url__regex=rf"https://api\.speechace\.co/api/score/{endpoint}")
    if isinstance(response, Exception):
        return route.mock(side_effect=response)
    if response is not None:
        return route.mock(return_value=response)
    payload = TEXT_PAYLOAD if endpoint == "text" else SPEECH_PAYLOAD
    return route.mock(return_value=httpx.Response(200, json=payload))


async def _utterance(session) -> Utterance:
    voice_session = VoiceSession(
        user_id=USER_ID, kind="conversation", engine="cascade", started_at=FROZEN
    )
    session.add(voice_session)
    await session.flush()
    row = Utterance(session_id=voice_session.id, user_id=USER_ID, turn_index=0, speaker="learner")
    session.add(row)
    await session.commit()
    return row


async def _usage_rows(session) -> list[ProviderUsage]:
    statement = select(ProviderUsage).execution_options(populate_existing=True)
    return list((await session.execute(statement)).scalars().all())


@pytest.fixture
def ultra(monkeypatch: pytest.MonkeyPatch) -> None:
    """The only budget profile that enables ``capt_cefr`` (§2.5/§3.6)."""
    monkeypatch.setenv("EP_ACTIVE_PROFILE", "ultra")
    get_settings.cache_clear()


@pytest.fixture
def configured(ultra: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """``ultra`` plus the key the live CLI path needs before spending."""
    monkeypatch.setenv("SPEECHACE_API_KEY", "test-key")
    get_settings.cache_clear()


# --------------------------------------------------------------------------- #
# Flag gate and configuration (§2.5, §3.6)
# --------------------------------------------------------------------------- #
def test_the_flag_is_off_by_default_and_on_only_in_the_ultra_profile(
    ultra: None,
) -> None:
    assert speechace.speechace_enabled("lite") is False
    assert speechace.speechace_enabled("elite") is False
    assert speechace.speechace_enabled("ultra") is True
    assert speechace.speechace_enabled() is True, "the environment selects the ultra profile"


def test_the_default_profile_refuses_to_build_the_client() -> None:
    with pytest.raises(SpeechaceDisabledError, match="ultra"):
        speechace.build_client()


def test_an_explicit_lite_profile_refuses_the_gate() -> None:
    with pytest.raises(SpeechaceDisabledError):
        speechace.ensure_speechace_enabled("lite")


async def test_the_client_is_built_under_the_ultra_profile(configured: None) -> None:
    client = speechace.build_client()
    try:
        assert isinstance(client, SpeechaceClient)
        assert client.config.dialect == "en-gb"
    finally:
        await client.aclose()


def test_the_optional_provider_is_declared_in_the_generated_config() -> None:
    spec = ext_config.profile("capt_cefr")
    assert spec["provider"] == "speechace"
    assert spec["model"] == "v9"
    assert spec["flag"] == "ultra"
    assert float(spec["cost_usd_per_month"]) == 125.0
    assert ext_config.profile_flags("ultra")["capt_cefr"] is True
    assert ext_config.profile_flags("lite")["capt_cefr"] is False
    assert ext_config.profile_flags("elite")["capt_cefr"] is False


def test_a_fixed_monthly_plan_has_no_per_unit_price() -> None:
    from app.ext.telemetry.usage import estimate_cost_usd

    with pytest.raises(PriceNotFoundError):
        estimate_cost_usd("capt_cefr", "units_15s", 4)


def test_the_generated_profile_carries_the_documented_include_flags() -> None:
    config = _config()
    assert config.provider == "speechace"
    assert config.model == "v9"
    assert config.include_fluency == 1
    assert config.include_intonation == 1
    assert config.unit_seconds == 15
    assert config.cost_usd_per_month == 125
    assert config.base_url == "https://api.speechace.co"
    assert 0 < config.timeout_s


@pytest.mark.parametrize(
    ("language", "expected"),
    [("en-GB", "en-gb"), ("en-US", "en-us"), (None, "en-gb"), ("en_gb", "en-gb")],
)
def test_the_dialect_follows_the_plan_locale(language: str | None, expected: str) -> None:
    assert speechace.dialect_for(language) == expected


def test_a_non_english_dialect_is_refused() -> None:
    with pytest.raises(SpeechaceConfigurationError, match="English dialects"):
        speechace.dialect_for("pt-BR")


def test_the_client_needs_the_documented_api_key() -> None:
    with pytest.raises(SpeechaceConfigurationError, match="SPEECHACE_API_KEY"):
        SpeechaceClient(api_key="", config=_config())


def test_a_config_override_of_the_unverified_host_is_explicit() -> None:
    config = SpeechaceConfig.from_settings(base_url="https://capt.test/")
    assert config.base_url == "https://capt.test"


# --------------------------------------------------------------------------- #
# Routing: score/text × score/speech (§7 T5.2)
# --------------------------------------------------------------------------- #
def test_a_scripted_card_uses_score_text() -> None:
    assert speechace.choose_endpoint(mode=MODE_SCRIPTED, duration_ms=3000) == ENDPOINT_TEXT


@pytest.mark.parametrize(("duration_ms", "expected"), [(20_000, "text"), (20_001, "speech")])
def test_a_spontaneous_answer_over_twenty_seconds_uses_score_speech(
    duration_ms: int, expected: str
) -> None:
    assert speechace.choose_endpoint(mode=MODE_SPONTANEOUS, duration_ms=duration_ms) == expected


def test_the_end_of_the_session_uses_score_speech() -> None:
    endpoint = speechace.choose_endpoint(
        mode=MODE_SCRIPTED, duration_ms=3000, end_of_session=True
    )
    assert endpoint == ENDPOINT_SPEECH


def test_a_spontaneous_answer_without_a_reference_uses_score_speech() -> None:
    endpoint = speechace.choose_endpoint(
        mode=MODE_SPONTANEOUS, duration_ms=3000, has_reference=False
    )
    assert endpoint == ENDPOINT_SPEECH


def test_the_client_uses_the_same_routing() -> None:
    client = _client()
    assert (
        client.endpoint_for(mode=MODE_SCRIPTED, duration_ms=3000, reference_text=REFERENCE)
        == ENDPOINT_TEXT
    )
    assert (
        client.endpoint_for(mode=MODE_SPONTANEOUS, duration_ms=21_000, reference_text=REFERENCE)
        == ENDPOINT_SPEECH
    )
    assert client.endpoint_for(mode=MODE_SPONTANEOUS, duration_ms=3000) == ENDPOINT_SPEECH


def test_an_unknown_mode_is_rejected() -> None:
    with pytest.raises(SpeechaceConfigurationError, match="unknown CAPT mode"):
        speechace.choose_endpoint(mode="debate", duration_ms=1000)


# --------------------------------------------------------------------------- #
# HTTP: both documented payloads (respx, no network)
# --------------------------------------------------------------------------- #
async def test_the_text_request_posts_the_documented_multipart_form() -> None:
    client = _client()
    wav = _wav(1000)
    with respx.mock() as mock:
        route = _route(mock, "text")
        assessment = await client.score_text(wav, reference_text=REFERENCE)
    await client.aclose()

    assert route.call_count == 1
    request = route.calls.last.request
    assert str(request.url).startswith("https://api.speechace.co/api/score/text")
    assert request.url.params["key"] == "secret"
    assert request.url.params["dialect"] == "en-gb"
    assert request.url.params["include_fluency"] == "1"
    assert request.url.params["include_intonation"] == "1"
    assert request.headers["accept"] == "application/json"
    assert request.headers["content-type"].startswith("multipart/form-data")
    assert b'name="text"' in request.content
    assert REFERENCE.encode() in request.content
    assert b'name="user_audio_file"' in request.content
    assert speechace.AUDIO_FILENAME.encode() in request.content
    assert wav in request.content
    assert assessment.endpoint == ENDPOINT_TEXT
    assert assessment.duration_ms == 1000
    assert assessment.units_15s == 1


async def test_the_speech_request_sends_no_reference_text() -> None:
    client = _client()
    with respx.mock() as mock:
        route = _route(mock, "speech")
        assessment = await client.score_speech(_wav(21_000), mode=MODE_SPONTANEOUS)
    await client.aclose()

    assert route.call_count == 1
    request = route.calls.last.request
    assert str(request.url).startswith("https://api.speechace.co/api/score/speech")
    assert request.url.params["include_fluency"] == "1"
    assert b'name="text"' not in request.content
    assert assessment.endpoint == ENDPOINT_SPEECH
    assert assessment.mode == MODE_SPONTANEOUS


async def test_the_response_keeps_the_quota_and_the_measured_latency() -> None:
    clock = FakeClock()
    client = SpeechaceClient(api_key="secret", config=_config(), clock=clock)
    with respx.mock() as mock:
        _route(mock, "text").mock(side_effect=lambda request: _respond(clock, 250))
        assessment = await client.score_text(_wav(1000), reference_text=REFERENCE)
    await client.aclose()

    assert assessment.quota_remaining == 9876
    assert assessment.latency_ms == 250
    assert assessment.provider == "speechace"
    assert assessment.model == "v9"


def _respond(clock: FakeClock, advance_ms: float) -> httpx.Response:
    clock.advance(advance_ms)
    return httpx.Response(200, json=TEXT_PAYLOAD)


@pytest.mark.parametrize(
    ("audio", "reason"),
    [
        (_wav(1000, sample_rate=44_100), "16 kHz"),
        (_wav(1000, channels=2), "channel"),
        (b"", "empty"),
        (b"not a wave at all", "WAV"),
    ],
)
def test_the_audio_must_be_the_adr006_wav(audio: bytes, reason: str) -> None:
    with pytest.raises(SpeechaceAudioError, match=reason):
        speechace.audio_duration_ms(audio)


def test_the_recording_duration_is_measured_from_the_wav() -> None:
    assert speechace.audio_duration_ms(_wav(3200)) == 3200


# --------------------------------------------------------------------------- #
# Typed provider failures
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("status", [401, 403])
async def test_auth_failures_are_typed(status: int) -> None:
    client = _client()
    with respx.mock() as mock:
        _route(mock, "text", httpx.Response(status, json={"error": "denied"}))
        with pytest.raises(SpeechaceAuthError) as error:
            await client.score_text(_wav(1000), reference_text=REFERENCE)
    await client.aclose()
    assert error.value.status_code == status


async def test_rate_limit_is_retryable() -> None:
    client = _client()
    with respx.mock() as mock:
        _route(mock, "text", httpx.Response(429, json={"error": "slow down"}))
        with pytest.raises(SpeechaceRateLimitError) as error:
            await client.score_text(_wav(1000), reference_text=REFERENCE)
    await client.aclose()
    assert error.value.status_code == 429


async def test_a_server_error_is_a_provider_error() -> None:
    client = _client()
    with respx.mock() as mock:
        _route(mock, "text", httpx.Response(503, text="unavailable"))
        with pytest.raises(SpeechaceProviderError, match="503"):
            await client.score_text(_wav(1000), reference_text=REFERENCE)
    await client.aclose()


async def test_a_timeout_is_a_timeout_error() -> None:
    client = _client()
    with respx.mock() as mock:
        _route(mock, "text", httpx.ConnectTimeout("too slow"))
        with pytest.raises(SpeechaceTimeoutError):
            await client.score_text(_wav(1000), reference_text=REFERENCE)
    await client.aclose()


async def test_a_transport_failure_is_a_provider_error() -> None:
    client = _client()
    with respx.mock() as mock:
        _route(mock, "text", httpx.ConnectError("no route to host"))
        with pytest.raises(SpeechaceProviderError, match="request failed"):
            await client.score_text(_wav(1000), reference_text=REFERENCE)
    await client.aclose()


async def test_a_non_json_response_is_a_provider_error() -> None:
    client = _client()
    with respx.mock() as mock:
        _route(mock, "text", httpx.Response(200, text="<html>not json</html>"))
        with pytest.raises(SpeechaceProviderError, match="did not return JSON"):
            await client.score_text(_wav(1000), reference_text=REFERENCE)
    await client.aclose()


async def test_a_payload_with_an_error_status_is_a_provider_error() -> None:
    client = _client()
    payload = {"status": "error", "message": "invalid dialect"}
    with respx.mock() as mock:
        _route(mock, "text", httpx.Response(200, json=payload))
        with pytest.raises(SpeechaceProviderError, match="invalid dialect"):
            await client.score_text(_wav(1000), reference_text=REFERENCE)
    await client.aclose()


async def test_a_json_array_is_not_a_scored_payload() -> None:
    client = _client()
    with respx.mock() as mock:
        _route(mock, "text", httpx.Response(200, json=[]))
        with pytest.raises(SpeechaceProviderError, match="JSON object"):
            await client.score_text(_wav(1000), reference_text=REFERENCE)
    await client.aclose()


async def test_a_text_request_needs_a_reference() -> None:
    client = _client()
    with pytest.raises(SpeechaceConfigurationError, match="reference text"):
        await client.score_text(_wav(1000), reference_text="  ")
    await client.aclose()


def test_a_missing_score_is_a_typed_normalization_error() -> None:
    assessment = _assessment({"speech_score": {"text": "nothing was scored"}})
    with pytest.raises(SpeechaceNormalizationError, match="no pronunciation score"):
        speechace.normalize_assessment(assessment, utterance_id=UTTERANCE_ID)


def test_a_contract_violation_is_a_typed_normalization_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(payload: Any) -> dict[str, Any]:
        raise CaptNormalizationError("missing required property 'overall'")

    monkeypatch.setattr(normalize, "validate_evidence", broken)
    with pytest.raises(SpeechaceNormalizationError, match="canonical acoustic_evidence"):
        speechace.normalize_assessment(_assessment(), utterance_id=UTTERANCE_ID)


# --------------------------------------------------------------------------- #
# Normalisation → acoustic_evidence (the T5.1 contract, plus the T5.2 fields)
# --------------------------------------------------------------------------- #
def test_a_golden_text_payload_normalises_to_the_canonical_schema() -> None:
    normalized = _normalized()
    model = normalize.acoustic_evidence_model()
    validated = model.model_validate(normalized.evidence)

    assert validated.engine == "speechace"
    assert str(validated.utterance_id) == str(UTTERANCE_ID)
    assert validated.mode == "scripted"
    assert validated.reference_text == REFERENCE
    assert validated.audio_duration_ms == 3000
    assert validated.overall.accuracy_score == pytest.approx(72.5)
    assert validated.overall.fluency_score == pytest.approx(88.0)
    assert validated.overall.prosody_score == pytest.approx(81.0)
    assert validated.overall.cefr_score == "B2"
    assert [word.word for word in validated.words] == ["the", "ship", "left"]


def test_the_word_and_phoneme_level_fields_are_normalised() -> None:
    evidence = _normalized().evidence

    ship = evidence["words"][1]
    assert ship["word"] == "ship"
    assert ship["accuracy_score"] == pytest.approx(42.0)
    assert ship["error_type"] == "mispronunciation"
    phoneme = ship["phonemes"][1]
    assert phoneme == {
        "phoneme": "ɪ",
        "score": pytest.approx(40.0),
        "expected": True,
        "heard": "i",
    }


def test_the_pb_taxonomy_deviation_is_derived_from_the_phoneme_pairs() -> None:
    evidence = _normalized().evidence
    deviations = evidence["deviations"]

    assert len(deviations) == 1
    deviation = deviations[0]
    assert deviation["taxonomy"] == "vowel_collapse"
    assert deviation["word"] == "ship"
    assert deviation["expected_ipa"] == "ʃɪp"
    assert deviation["heard_ipa"] == "ʃip"
    assert deviation["rule"] == "vowel_i_ih_merge: ɪ→i"
    assert deviation["taxonomy"] in normalize.taxonomy_map.ACOUSTIC_TAXONOMIES


def test_word_timings_are_not_invented() -> None:
    words = _normalized().evidence["words"]
    assert {word["offset_ms"] for word in words} == {None}
    assert {word["duration_ms"] for word in words} == {None}


def test_the_extra_fields_are_mapped() -> None:
    normalized = _normalized()

    assert normalized.cefr_score == "B2"
    assert normalized.stress_score == pytest.approx(60.0)
    assert normalized.pitch_range == pytest.approx(145.5)
    assert normalized.articulation_rate is None
    assert normalized.mean_length_run is None
    assert normalized.pauses == (
        speechace.Pause(start_ms=1200, duration_ms=250),
        speechace.Pause(start_ms=3000, duration_ms=400),
    )
    prosody = normalized.evidence["prosody"]
    assert prosody["stress_score"] == pytest.approx(60.0)
    assert prosody["pitch_range"] == pytest.approx(145.5)
    assert prosody["all_pause_list"] == [
        {"start_ms": 1200, "duration_ms": 250},
        {"start_ms": 3000, "duration_ms": 400},
    ]


def test_the_pause_list_uses_the_documented_ten_millisecond_unit() -> None:
    text = _normalized()
    assert [pause.duration_ms for pause in text.pauses] == [250, 400]

    speech = _normalized(SPEECH_PAYLOAD, endpoint=ENDPOINT_SPEECH, mode=MODE_SPONTANEOUS)
    assert speech.pauses == (speechace.Pause(start_ms=1500, duration_ms=300),)


def test_the_speech_endpoint_adds_articulation_rate_and_mean_length_run() -> None:
    normalized = _normalized(
        SPEECH_PAYLOAD, endpoint=ENDPOINT_SPEECH, mode=MODE_SPONTANEOUS, duration_ms=21_000
    )

    assert normalized.cefr_score == "B1"
    assert normalized.articulation_rate == pytest.approx(3.7)
    assert normalized.mean_length_run == pytest.approx(7.4)
    assert normalized.evidence["audio_duration_ms"] == 21_000
    assert normalized.evidence["overall"]["cefr_score"] == "B1"


def test_the_sidecar_and_persisted_columns_carry_the_extra_fields() -> None:
    normalized = _normalized(SPEECH_PAYLOAD, endpoint=ENDPOINT_SPEECH, mode=MODE_SPONTANEOUS)
    sidecar = normalized.sidecar()

    assert sidecar["engine"] == "speechace"
    assert sidecar["model"] == "v9"
    assert sidecar["endpoint"] == "speech"
    assert sidecar["cefr_score"] == "B1"
    assert sidecar["evidence"] == normalized.evidence
    assert sidecar["fluency"]["articulation_rate"] == pytest.approx(3.7)
    assert sidecar["fluency"]["mean_length_run"] == pytest.approx(7.4)
    assert sidecar["fluency"]["all_pause_list"] == [{"start_ms": 1500, "duration_ms": 300}]
    assert sidecar["prosody"]["stress_score"] == pytest.approx(62.0)
    assert sidecar["prosody"]["pitch_range"] == pytest.approx(132.0)
    values = normalized.persist_values()
    assert values["speechace_json"] == sidecar
    assert values["articulation_rate"] == pytest.approx(3.7)
    assert values["mean_length_run"] == pytest.approx(7.4)


def test_the_syllable_stress_is_the_fallback() -> None:
    payload = {
        "speech_score": {
            "quality_score": 80.0,
            "syllable_score_list": [
                {"syllable": "one", "stress_score": 50.0},
                {"syllable": "two", "stress_score": 70.0},
                {"syllable": "three", "stress_score": 60.0},
            ],
        }
    }
    normalized = _normalized(payload, endpoint=ENDPOINT_SPEECH, mode=MODE_SPONTANEOUS)
    assert normalized.stress_score == pytest.approx(60.0)
    assert normalized.evidence["prosody"]["stress_score"] == pytest.approx(60.0)


@pytest.mark.parametrize(("value", "expected"), [("Z9", None), ("native", None), ("b2", "B2")])
def test_an_out_of_band_cefr_value_is_not_stored(value: str, expected: str | None) -> None:
    payload = {"speech_score": {"quality_score": 80.0, "cefr_score": value}}
    normalized = _normalized(payload, endpoint=ENDPOINT_SPEECH, mode=MODE_SPONTANEOUS)
    assert normalized.evidence["overall"]["cefr_score"] == expected


def test_prosody_is_null_when_the_payload_has_no_intonation() -> None:
    normalized = _normalized({"speech_score": {"quality_score": 80.0}})
    assert normalized.evidence["prosody"] is None
    assert normalized.pauses == ()


def test_a_spontaneous_reference_is_never_graded() -> None:
    normalized = _normalized(
        SPEECH_PAYLOAD,
        endpoint=ENDPOINT_SPEECH,
        mode=MODE_SPONTANEOUS,
        reference_text=REFERENCE,
    )
    assert normalized.evidence["reference_text"] is None


# --------------------------------------------------------------------------- #
# Cost: one ledger row per request, the plan's 15-second unit
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("duration_ms", "units"),
    [(0, 1), (3000, 1), (15_000, 1), (15_001, 2), (31_000, 3)],
)
def test_the_fifteen_second_units_round_up(duration_ms: int, units: int) -> None:
    assert speechace.units_for(duration_ms) == units


async def test_one_usage_row_per_request_records_the_units(session) -> None:
    assessment = _assessment(duration_ms=3200)
    usage_id = await speechace.record_speechace_usage(
        assessment, config=_config(), session_id=SESSION_ID, session=session
    )
    await session.commit()

    rows = await _usage_rows(session)
    assert len(rows) == 1
    row = rows[0]
    assert usage_id == row.id
    assert row.provider == "speechace"
    assert row.model == "v9"
    assert row.profile == "capt_cefr"
    assert row.unit == "units_15s"
    assert float(row.qty) == 1.0
    assert float(row.cost_usd) == 0.0
    assert row.latency_ms == 350
    assert row.session_id == SESSION_ID
    assert row.meta["engine"] == "speechace"
    assert row.meta["endpoint"] == ENDPOINT_TEXT
    assert row.meta["mode"] == MODE_SCRIPTED
    assert row.meta["unit_seconds"] == 15
    assert row.meta["qty_seconds"] == pytest.approx(3.2)
    assert row.meta["plan_usd_per_month"] == 125.0


async def test_the_evaluation_writes_the_ledger_row(session, ultra: None) -> None:
    client = FakeSpeechaceClient()
    evaluation = await speechace.evaluate(
        _wav(3200),
        reference_text=REFERENCE,
        session_id=SESSION_ID,
        client=client,
        session=session,
        record=True,
    )
    await session.commit()

    rows = await _usage_rows(session)
    assert len(rows) == 1
    assert evaluation.usage_ids == (rows[0].id,)
    assert evaluation.evidence["engine"] == "speechace"
    assert rows[0].profile == "capt_cefr"
    assert float(rows[0].qty) == 1.0
    assert float(rows[0].cost_usd) == 0.0


async def test_the_evaluation_without_recording_writes_nothing(session) -> None:
    client = FakeSpeechaceClient()
    evaluation = await speechace.evaluate(
        _wav(3000),
        reference_text=REFERENCE,
        client=client,
        session=session,
        record=False,
    )

    assert client.calls == [ENDPOINT_TEXT]
    assert evaluation.usage_ids == ()
    assert await _usage_rows(session) == []


async def test_the_disabled_profile_never_calls_the_provider(session) -> None:
    client = FakeSpeechaceClient()
    with pytest.raises(SpeechaceDisabledError):
        await speechace.evaluate(
            _wav(3000),
            reference_text=REFERENCE,
            client=client,
            session=session,
            record=True,
        )

    assert client.calls == [], "the gate runs before the paid request"
    assert await _usage_rows(session) == []


async def test_the_monthly_cap_blocks_the_optional_provider(session, ultra: None) -> None:
    await record_usage(
        provider="azure-speech",
        model="azure-speech",
        unit="audio_seconds",
        qty=3600.0,
        cost_usd=100.0,
        profile="capt_primary",
        session=session,
    )
    await session.commit()
    client = FakeSpeechaceClient()

    with pytest.raises(SpeechaceDisabledError, match="monthly cap"):
        await speechace.evaluate(
            _wav(3000),
            reference_text=REFERENCE,
            client=client,
            session=session,
            record=True,
        )

    assert client.calls == []
    assert len(await _usage_rows(session)) == 1, "only the seeded row"


async def test_the_evaluation_routes_a_long_answer_to_score_speech(
    session, ultra: None
) -> None:
    client = FakeSpeechaceClient(SPEECH_PAYLOAD)
    evaluation = await speechace.evaluate(
        _wav(21_000), mode=MODE_SPONTANEOUS, client=client, session=session, record=False
    )

    assert client.calls == [ENDPOINT_SPEECH]
    assert evaluation.normalized.endpoint == ENDPOINT_SPEECH
    assert evaluation.normalized.articulation_rate == pytest.approx(3.7)


async def test_the_evaluation_routes_the_end_of_the_session_to_score_speech(
    session, ultra: None
) -> None:
    client = FakeSpeechaceClient(SPEECH_PAYLOAD)
    await speechace.evaluate(
        _wav(3000),
        reference_text=REFERENCE,
        end_of_session=True,
        client=client,
        session=session,
        record=False,
    )

    assert client.calls == [ENDPOINT_SPEECH]


# --------------------------------------------------------------------------- #
# Persistence of the evidence (ep.utterances.speechace_json, §3.5)
# --------------------------------------------------------------------------- #
async def test_the_evidence_is_persisted_once_per_utterance(session) -> None:
    row = await _utterance(session)
    normalized = _normalized(
        SPEECH_PAYLOAD,
        endpoint=ENDPOINT_SPEECH,
        mode=MODE_SPONTANEOUS,
        duration_ms=21_000,
    )

    first = await speechace.persist_speechace(session, row.id, normalized)
    await session.commit()
    statement = (
        select(Utterance).where(Utterance.id == row.id).execution_options(populate_existing=True)
    )
    stored = (await session.execute(statement)).scalar_one()
    assert first is True
    assert stored.speechace_json is not None
    assert stored.speechace_json["engine"] == "speechace"
    assert stored.speechace_json["cefr_score"] == "B1"
    assert float(stored.articulation_rate) == pytest.approx(3.7)
    assert float(stored.mean_length_run) == pytest.approx(7.4)
    normalize.validate_evidence(stored.speechace_json["evidence"])

    second = await speechace.persist_speechace(session, row.id, normalized)
    assert second is False, "a duplicate delivery never overwrites the evidence"


# --------------------------------------------------------------------------- #
# §R4.4: report, comparison, worksheet
# --------------------------------------------------------------------------- #
def _report(
    engine: str,
    *,
    evaluated: int = 9,
    detection: float | None = 0.75,
    precision: float | None = 0.8,
    latency: float | None = 800.0,
    cost: str = "",
) -> EngineReport:
    return EngineReport(
        engine=engine,
        evaluated=evaluated,
        detection_rate=detection,
        precision=precision,
        latency_p50_ms=latency,
        cost_label=cost,
    )


def test_the_findings_are_derived_from_the_evidence_deviations() -> None:
    normalized = _normalized()
    findings = speechace.findings_from_evidence("g01", normalized.evidence)
    assert findings == [{"sample_id": "g01", "taxonomy": "vowel_collapse", "word": "ship"}]


def test_the_detection_score_counts_hits_and_false_positives() -> None:
    findings = [
        _finding("g01", "vowel_collapse", "ship"),
        _finding("g01", "pb_epenthesis", "box"),
    ]
    annotations = [{"sample_id": "g01", "taxonomy": "vowel_collapse", "word": "Ship"}]
    score = speechace.score_findings(findings, annotations)

    assert score["annotated"] == 1
    assert score["hits"] == 1
    assert score["false_positives"] == 1
    assert score["detection_rate"] == 1.0
    assert score["precision"] == 0.5


def test_the_gate_is_skipped_without_samples() -> None:
    result = speechace.gate({"evaluated": 0})
    assert result["passed"] is None
    assert "H1" in result["reason"]
    assert speechace.gate({"evaluated": 1, "detection_rate": 0.8})["passed"] is True


def test_the_report_projects_the_fixed_monthly_plan() -> None:
    normalized = _normalized()
    sample = SampleRun(
        id="g01",
        reference_text=REFERENCE,
        evidence=normalized.evidence,
        latency_ms=350,
        units_15s=1,
        findings=tuple(speechace.findings_from_evidence("g01", normalized.evidence)),
    )
    run = EvaluationRun(samples=(sample,), units_15s=1)
    annotations = [{"sample_id": "g01", "taxonomy": "vowel_collapse", "word": "ship"}]
    report = speechace.build_report(run, annotations=annotations, manifest_version=2)

    assert report["evaluated"] == 1
    assert report["detection_rate"] == 1.0
    assert report["units_15s"] == 1
    assert report["cost"]["billing"] == "fixed_monthly"
    assert report["cost"]["usd_per_month"] == 125.0
    assert report["cost"]["units_15s"] == 1
    assert report["cost"]["marginal_usd"] == 0.0
    assert report["latency_ms"]["p50"] == pytest.approx(350.0)
    assert report["per_sample"][0]["id"] == "g01"
    assert report["gate"]["passed"] is True


def test_the_engine_report_reads_the_azure_report() -> None:
    report = speechace.engine_report(
        {
            "evaluator": "capt",
            "evaluated": 9,
            "detection_rate": 0.6667,
            "precision": 0.75,
            "take_latency_ms": {"p50": 800.0, "p95": 1200.0},
            "cost": {"spent_usd": 0.12, "usd_per_hour": 1.3},
        }
    )
    assert report.engine == "azure"
    assert report.evaluated == 9
    assert report.detection_rate == 0.6667
    assert report.latency_p50_ms == 800.0
    assert "0.1200" in report.cost_label
    assert "1.30" in report.cost_label
    assert report.has_evidence is True


def test_the_engine_report_reads_the_speechace_report() -> None:
    report = speechace.engine_report(
        {
            "evaluator": "speechace",
            "evaluated": 9,
            "detection_rate": 0.75,
            "precision": 0.8,
            "latency_ms": {"p50": 410.0},
            "cost": {"usd_per_month": 125, "units_15s": 42},
        }
    )
    assert report.engine == "speechace"
    assert report.latency_p50_ms == 410.0
    assert "125.00" in report.cost_label
    assert "42 unidades de 15 s" in report.cost_label


def test_the_comparison_keeps_speechace_only_with_a_ten_point_gain() -> None:
    comparison = speechace.build_comparison(_report("azure", detection=0.6), _report("speechace"))

    assert comparison.complete is True
    assert comparison.detection_delta_pp == pytest.approx(15.0)
    assert comparison.recommendation == "keep"
    assert "keep" in speechace.render_worksheet(comparison, date="01/12/2026")


def test_the_comparison_drops_speechace_without_a_ten_point_gain() -> None:
    comparison = speechace.build_comparison(
        _report("azure", detection=0.65), _report("speechace", detection=0.7)
    )
    assert comparison.detection_delta_pp == pytest.approx(5.0)
    assert comparison.recommendation == "drop"
    assert "ganha apenas" in comparison.rationale


def test_the_comparison_drops_speechace_below_the_detection_target() -> None:
    comparison = speechace.build_comparison(
        _report("azure", detection=0.4), _report("speechace", detection=0.65)
    )
    assert comparison.recommendation == "drop"
    assert "alvo" in comparison.rationale


def test_the_comparison_is_undetermined_without_a_report() -> None:
    comparison = speechace.build_comparison(None, None)
    assert comparison.complete is False
    assert comparison.recommendation == "undetermined"
    assert "H1" in comparison.rationale

    incomplete = speechace.build_comparison(
        _report("azure"), _report("speechace", evaluated=0, detection=None)
    )
    assert incomplete.recommendation == "undetermined"


def test_the_worksheet_never_fabricates_a_number() -> None:
    worksheet = speechace.render_worksheet(date="01/12/2026")

    assert "R4.4" in worksheet
    assert "pendente" in worksheet
    assert "`undetermined`" in worksheet
    assert "azure · capt_primary" in worksheet
    assert "speechace · capt_cefr (ultra)" in worksheet
    assert "US$ 125/mês fixo" in worksheet


def test_the_cli_compares_two_reports(tmp_path: Path, capsys) -> None:
    azure = tmp_path / "capt.json"
    azure.write_text(
        json.dumps(
            {
                "evaluator": "capt",
                "evaluated": 9,
                "detection_rate": 0.6,
                "precision": 0.75,
                "take_latency_ms": {"p50": 800.0},
                "cost": {"spent_usd": 0.12, "usd_per_hour": 1.3},
            }
        ),
        encoding="utf-8",
    )
    recorded = tmp_path / "speechace.json"
    recorded.write_text(
        json.dumps(
            {
                "evaluator": "speechace",
                "evaluated": 9,
                "detection_rate": 0.75,
                "precision": 0.8,
                "latency_ms": {"p50": 410.0},
                "cost": {"usd_per_month": 125, "units_15s": 42},
            }
        ),
        encoding="utf-8",
    )

    code = speechace.main(
        ["--azure-report", str(azure), "--speechace-report", str(recorded), "--json"]
    )

    assert code == 0
    data = json.loads(capsys.readouterr().out)
    assert data["complete"] is True
    assert data["detection_delta_pp"] == pytest.approx(15.0)
    assert data["recommendation"] == "keep"
    assert data["azure"]["detection_rate"] == 0.6
    assert data["speechace"]["detection_rate"] == 0.75


def test_the_cli_prints_the_worksheet_by_default(capsys) -> None:
    assert speechace.main([]) == 0
    assert "R4.4" in capsys.readouterr().out
    assert speechace.main(["--worksheet"]) == 0
    assert "Recomendação" in capsys.readouterr().out


def test_a_broken_report_file_is_a_typed_configuration_error(tmp_path: Path) -> None:
    broken = tmp_path / "broken.json"
    broken.write_text("not json", encoding="utf-8")
    with pytest.raises(SpeechaceConfigurationError, match="cannot read the report"):
        speechace.load_engine_report(broken)


# --------------------------------------------------------------------------- #
# The live golden-set run: refusal before spending
# --------------------------------------------------------------------------- #
def test_the_live_run_refuses_without_the_ultra_profile() -> None:
    with pytest.raises(SystemExit) as error:
        speechace.main(["--live"])
    assert "ultra" in str(error.value)


def test_the_live_run_refuses_without_a_key(ultra: None) -> None:
    with pytest.raises(SystemExit) as error:
        speechace.main(["--live"])
    assert "SPEECHACE_API_KEY" in str(error.value)


def test_the_live_run_refuses_without_a_unit_cap(configured: None) -> None:
    with pytest.raises(SystemExit) as error:
        speechace.main(["--live"])
    assert "--max-units" in str(error.value)


def test_the_live_run_refuses_without_recordings(configured: None) -> None:
    with pytest.raises(SystemExit) as error:
        speechace.main(["--live", "--max-units", "5"])
    assert "gravações" in str(error.value)


async def test_the_evaluation_run_refuses_units_above_the_budget() -> None:
    client = FakeSpeechaceClient()
    samples = [
        EvaluationSample(
            id="g01", reference_text=REFERENCE, audio=_wav(3000), duration_ms=3000
        ),
        EvaluationSample(
            id="g02", reference_text=REFERENCE, audio=_wav(3000), duration_ms=31_000
        ),
    ]

    with pytest.raises(SpeechaceBudgetError, match="budget"):
        await speechace.evaluate_samples(samples, client=client, max_units=3)

    assert client.calls == [], "the budget is checked before the first paid call"


async def test_the_evaluation_run_scores_every_sample() -> None:
    client = FakeSpeechaceClient([TEXT_PAYLOAD, TEXT_PAYLOAD])
    samples = [
        EvaluationSample(
            id="g01", reference_text=REFERENCE, audio=_wav(3000), duration_ms=3000
        ),
        EvaluationSample(
            id="g02", reference_text=REFERENCE, audio=_wav(12_000), duration_ms=12_000
        ),
    ]

    run = await speechace.evaluate_samples(samples, client=client, max_units=5)

    assert len(run.samples) == 2
    assert run.units_15s == 2
    assert run.findings == [
        {"sample_id": "g01", "taxonomy": "vowel_collapse", "word": "ship"},
        {"sample_id": "g02", "taxonomy": "vowel_collapse", "word": "ship"},
    ]
    assert speechace.percentiles(run.latencies) == {"p50": 350.0, "p95": 350.0}


def test_the_golden_audio_root_resolves_inside_the_repository() -> None:
    repo_root = Path(ext_config.repo_root())
    assert speechace._audio_root(None, "golden") == repo_root / "eval" / "golden"
    explicit = Path("D:/recordings")
    assert speechace._audio_root(explicit, "golden") == explicit


def test_the_live_loader_hands_back_no_samples_before_h1() -> None:
    samples, annotations, version = speechace._load_golden_samples()

    assert samples == (), "no H1 recording exists yet; the gate is SKIP, never 0%"
    assert version >= 1
    assert isinstance(annotations, list)
    for annotation in annotations:
        assert annotation["taxonomy"] in speechace.taxonomy_map.ACOUSTIC_TAXONOMIES

"""Tests for the reference TTS service and its audio cache (ROADMAP T3.4).

The runtime provider is OpenAI (``/v1/audio/speech``); Cartesia and ElevenLabs
stay for forks, so their adapters keep their wire-contract tests.  Every test is
offline: the service tests use :class:`FakeTTSAdapter` instances (which count their
calls) plus an in-memory store, and the adapter tests use
``httpx.MockTransport`` so the request body/headers are asserted without a socket.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select

import app.ext.tts.service as tts_service
from app.ext.core import config as ext_config
from app.ext.core.settings import get_settings
from app.ext.db.models import ProviderUsage
from app.ext.tts.cache import (
    LocalTTSStore,
    MemoryTTSStore,
    S3TTSStore,
    build_store,
    cache_key,
    card_audio_key,
    take_key,
    utterance_key,
    word_audio_key,
)
from app.ext.tts.formats import is_wav_pcm16_16k_mono, looks_like_mp3, wav_info
from app.ext.tts.providers import (
    CARTESIA_API_VERSION,
    CARTESIA_TTS_URL,
    ELEVENLABS_TTS_URL,
    OPENAI_MAX_INPUT_CHARS,
    OPENAI_TTS_VOICES,
    CartesiaAdapter,
    ElevenLabsAdapter,
    FakeTTSAdapter,
    OpenAIAdapter,
    ProviderTarget,
    TTSAllProvidersFailed,
    TTSConfigurationError,
    TTSEngineUnavailable,
    TTSProviderError,
    TTSProviderUnavailableError,
    Voice,
    build_adapters,
    openai_accent_instructions,
    openai_voice_catalog,
    pinned_voices,
    profile_params,
    profile_spec,
    provider_chain,
    reference_speeds,
)
from app.ext.tts.service import (
    TTSService,
    UsageRecord,
    UsageSink,
    generate_card_audio,
    memory_service,
    record_usage,
    set_service,
)

CARD_COLUMNS = (
    "target_sentence",
    "register_casual",
    "register_native",
    "register_formal",
)

OPENAI_TTS_URL = "https://openai.test/v1/audio/speech"


def _card(**overrides: Any) -> dict[str, Any]:
    """A spoken card payload: target sentence plus the three registers (§3.5)."""
    card: dict[str, Any] = {
        "id": str(uuid.uuid4()),
        "user_id": 1,
        "target_sentence": "I'd rather have stayed home.",
        "register_casual": "I'd rather stay home.",
        "register_native": "I'd rather have stayed home, honestly.",
        "register_formal": "I would have preferred to remain at home.",
    }
    card.update(overrides)
    return card


def _openai_fake(**kwargs: Any) -> FakeTTSAdapter:
    """Adapter named after the canonical provider, so the chain matches."""
    return FakeTTSAdapter(name="openai", **kwargs)


def _build_service(
    *,
    openai: FakeTTSAdapter | None = None,
    fallback: FakeTTSAdapter | None = None,
    adapters: dict[str, Any] | None = None,
    store: MemoryTTSStore | None = None,
    usage_sink: UsageSink | None = None,
) -> TTSService:
    registry: dict[str, Any] = dict(adapters or {})
    if openai is not None:
        registry["openai"] = openai
    if fallback is not None:
        registry["fallback"] = fallback
    return TTSService(
        adapters=registry,
        store=store if store is not None else MemoryTTSStore(),
        usage_sink=usage_sink,
    )


@pytest.fixture
def ttl_1234(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Configure ``EP_SIGNED_URL_TTL_S`` and rebuild the settings singleton."""
    monkeypatch.setenv("EP_SIGNED_URL_TTL_S", "1234")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


# --------------------------------------------------------------------------- #
# T3.4 acceptance: the cache avoids regenerating, with the provider call count
# --------------------------------------------------------------------------- #
async def test_cache_hit_does_not_call_the_provider_again() -> None:
    openai = _openai_fake()
    store = MemoryTTSStore()
    service = _build_service(openai=openai, store=store)
    card = _card()

    first = await service.generate_card_audio(card)
    assert first["generated"] == 12  # target + 3 registers, 3 speeds
    assert first["cache_hits"] == 0
    assert len(openai.calls) == 12
    assert len(store.puts) == 12

    second = await service.generate_card_audio(card)
    assert second["generated"] == 0
    assert second["cache_hits"] == 12
    assert len(openai.calls) == 12, "a cache hit must not reach the provider"
    assert len(store.puts) == 12, "a cache hit must not rewrite the object"
    assert second["audio"] == first["audio"]
    assert second["reference_audio_url"] == first["reference_audio_url"]
    assert second["cost_usd"] == 0.0


async def test_edited_sentence_is_regenerated_not_reused() -> None:
    openai = _openai_fake()
    service = _build_service(openai=openai)
    card = _card()
    await service.generate_card_audio(card)

    edited = dict(card, target_sentence="I would rather have stayed home tonight.")
    result = await service.generate_card_audio(edited)

    assert result["generated"] == 3, "only the edited text is re-synthesised"
    assert result["cache_hits"] == 9, "the untouched registers stay cached"
    assert len(openai.calls) == 15


# --------------------------------------------------------------------------- #
# T3.4 acceptance: fallback to the secondary provider, in config order
# --------------------------------------------------------------------------- #
async def test_secondary_provider_answers_when_the_primary_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    openai = _openai_fake()
    fallback = FakeTTSAdapter(name="fallback")
    model = str(profile_spec("tts_reference")["model"])

    def fork_chain(profile: str) -> list[ProviderTarget]:
        return [
            ProviderTarget(provider="openai", model=model),
            ProviderTarget(provider="fallback", model="fork-model"),
        ]

    monkeypatch.setattr(tts_service, "provider_chain", fork_chain)
    openai.queue_failure(TTSProviderUnavailableError("openai", "503 unavailable"))
    service = _build_service(openai=openai, fallback=fallback)

    result = await service.generate_card_audio(_card())

    assert len(openai.calls) == 1, "the dead provider is tried once, then abandoned"
    assert len(fallback.calls) == 12, "the whole card comes from the fallback voice"
    assert result["provider"] == "fallback"
    assert result["model"] == "fork-model"
    assert {call.model for call in fallback.calls} == {"fork-model"}
    assert len(result["audio"]) == 12


async def test_the_realtime_alt_is_a_typed_migration_error() -> None:
    """The canonical ``alt`` is the Realtime engine: typed error, never a call."""

    openai = _openai_fake()
    openai.queue_failure(TTSProviderUnavailableError("openai", "boom"))
    service = _build_service(openai=openai)

    chain = provider_chain("tts_reference")
    assert [target.api for target in chain] == ["speech", "realtime"]
    assert chain[1].model == "gpt-realtime-2.1-mini"
    assert chain[1].provider == "openai", "the alt inherits the primary provider"

    with pytest.raises(TTSAllProvidersFailed) as caught:
        await service.generate_card_audio(_card())

    assert len(openai.calls) == 1
    assert len(caught.value.failures) == 2
    unavailable = caught.value.failures[1]
    assert isinstance(unavailable, TTSEngineUnavailable)
    assert unavailable.api == "realtime" and unavailable.profile == "tts_reference"
    assert "2027-01-06" in str(unavailable)
    assert "gpt-realtime-2.1-mini" in str(unavailable)


async def test_all_providers_failing_raises_a_typed_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    openai = _openai_fake()
    fallback = FakeTTSAdapter(name="fallback")
    model = str(profile_spec("tts_reference")["model"])

    monkeypatch.setattr(
        tts_service,
        "provider_chain",
        lambda profile: [
            ProviderTarget(provider="openai", model=model),
            ProviderTarget(provider="fallback", model="fork-model"),
        ],
    )
    openai.queue_failure(TTSProviderUnavailableError("openai", "boom"))
    fallback.queue_failure(TTSProviderUnavailableError("fallback", "boom"))
    service = _build_service(openai=openai, fallback=fallback)

    with pytest.raises(TTSAllProvidersFailed) as caught:
        await service.generate_card_audio(_card())

    assert caught.value.profile == "tts_reference"
    assert len(caught.value.failures) == 2
    assert "tts_reference" in str(caught.value)


# --------------------------------------------------------------------------- #
# T3.4 acceptance: target + 3 registers x the three speeds of §3.6
# --------------------------------------------------------------------------- #
async def test_card_audio_covers_target_three_registers_and_three_speeds() -> None:
    openai = _openai_fake()
    service = _build_service(openai=openai)
    card = _card()
    speeds = reference_speeds("tts_reference")
    assert speeds == tuple(ext_config.profile("tts_reference")["params"]["speeds"])

    result = await service.generate_card_audio(card)
    clips = result["audio"]

    assert len(clips) == len(CARD_COLUMNS) * len(speeds) == 12
    assert {clip["speed"] for clip in clips} == set(speeds) == {0.75, 1.0, 1.15}
    assert {clip["register"] for clip in clips} == {
        "target",
        "casual",
        "native",
        "formal",
    }
    assert all(clip["format"] == "mp3" for clip in clips)
    assert all(clip["bytes"] > 0 for clip in clips)
    assert len({clip["key"] for clip in clips}) == 12
    assert all(clip["key"].startswith(f"cards/{card['id']}/") for clip in clips)
    assert {call.text for call in openai.calls} == {card[column] for column in CARD_COLUMNS}
    assert all(
        call.model == ext_config.profile("tts_reference")["model"] for call in openai.calls
    )
    reference_voice = str(ext_config.profile("tts_reference")["params"]["voice"])
    assert {call.voice for call in openai.calls} == {reference_voice}
    assert result["reference_audio_url"] == next(
        clip["url"]
        for clip in clips
        if clip["register"] == "target" and clip["speed"] == 1.0
    )


# --------------------------------------------------------------------------- #
# T3.4 acceptance: >= 4 voices/sotaques for HVPT
# --------------------------------------------------------------------------- #
async def test_hvpt_audio_has_four_voices_and_distinct_accents() -> None:
    openai = _openai_fake()
    service = _build_service(openai=openai)
    params = ext_config.profile("tts_hvpt")["params"]
    word_id = str(uuid.uuid4())

    clips = await service.generate_hvpt_audio("ship", word_id=word_id)

    assert len(clips) >= int(params["min_voices"]) == 4
    assert {clip["accent"] for clip in clips} == set(params["accents"])
    assert len({clip["voice"] for clip in clips}) == len(clips)
    assert all(clip["register"] == "word" and clip["format"] == "mp3" for clip in clips)
    assert all(clip["key"].startswith(f"words/{word_id}/") for clip in clips)
    assert len(openai.calls) == 4

    again = await service.generate_hvpt_audio("ship", word_id=word_id)
    assert len(openai.calls) == 4, "the second request is served by the cache"
    assert [clip["voice"] for clip in again] == [clip["voice"] for clip in clips]


async def test_hvpt_voices_and_accent_instructions_come_from_the_profile() -> None:
    """The four OpenAI voices carry the accent instruction of their accent."""
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        return httpx.Response(200, content=b"\xff\xfb\x90\x64")

    adapter = OpenAIAdapter(
        "test-key",
        base_url="https://openai.test/v1",
        transport=httpx.MockTransport(handler),
        voices=openai_voice_catalog(),
        accent_instructions=openai_accent_instructions(),
    )
    service = TTSService(adapters={"openai": adapter}, store=MemoryTTSStore())
    try:
        clips = await service.generate_hvpt_audio("ship", word_id=str(uuid.uuid4()))
    finally:
        await service.aclose()

    instructions = openai_accent_instructions()
    params = ext_config.profile("tts_hvpt")["params"]
    desired = {
        str(entry["accent"]): str(entry["id"]) for entry in params["voices"]
    }
    assert len(clips) == 4
    assert {clip["accent"] for clip in clips} == set(instructions)
    assert len(calls) == 4
    for body in calls:
        accent = next(
            accent for accent, voice in desired.items() if voice == body["voice"]
        )
        assert body["instructions"] == instructions[accent]
        assert body["response_format"] == "mp3"
        assert body["model"] == profile_spec("tts_hvpt")["model"]


# --------------------------------------------------------------------------- #
# T3.4 acceptance: signed URLs with EP_SIGNED_URL_TTL_S
# --------------------------------------------------------------------------- #
async def test_signed_urls_use_the_configured_ttl(ttl_1234: None) -> None:
    openai = _openai_fake()
    store = MemoryTTSStore()
    service = _build_service(openai=openai, store=store)

    await service.generate_card_audio(_card())

    assert get_settings().EP_SIGNED_URL_TTL_S == 1234
    assert len(store.signed) == 12
    assert {ttl for _, ttl in store.signed} == {1234}


async def test_s3_store_presigns_with_the_configured_ttl(
    ttl_1234: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    boto3 = pytest.importorskip("boto3")
    botocore_config = pytest.importorskip("botocore.config").Config
    # Dummy credentials from the environment: presigning is offline, no request.
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "offline-access-key")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "offline-secret-key")
    client = boto3.client(
        "s3",
        endpoint_url="http://localhost:9000",
        region_name="us-east-1",
        config=botocore_config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )
    store = S3TTSStore(bucket="english-project", client=client)
    key = card_audio_key("card-1", "native", 1.0)

    url = await store.signed_url(key)
    assert "X-Amz-Expires=1234" in url
    assert key in url

    explicit = await store.signed_url(key, ttl_s=600)
    assert "X-Amz-Expires=600" in explicit


# --------------------------------------------------------------------------- #
# T3.4 acceptance: cost in ep.provider_usage (T2.3 seam)
# --------------------------------------------------------------------------- #
async def test_cost_and_latency_are_recorded_in_provider_usage(session) -> None:
    openai = _openai_fake()

    async def sink(record) -> None:
        await record_usage(record, session=session)

    service = _build_service(openai=openai, usage_sink=sink)
    card = _card()

    await service.generate_card_audio(card)

    rows = (await session.execute(select(ProviderUsage))).scalars().all()
    assert len(rows) == 12
    assert {row.provider for row in rows} == {"openai"}
    assert {row.model for row in rows} == {ext_config.profile("tts_reference")["model"]}
    assert {row.profile for row in rows} == {"tts_reference"}
    assert {row.unit for row in rows} == {"characters"}
    expected_characters = len(reference_speeds("tts_reference")) * sum(
        len(card[column]) for column in CARD_COLUMNS
    )
    assert int(sum(row.qty for row in rows)) == expected_characters
    price = max(ext_config.profile("tts_reference")["cost_usd_per_1m_chars"])
    assert float(sum(row.cost_usd for row in rows)) == pytest.approx(
        expected_characters / 1_000_000 * price, rel=1e-6
    )
    assert all(row.latency_ms is not None and row.latency_ms >= 1 for row in rows)
    assert {row.meta["register"] for row in rows} == {"target", "casual", "native", "formal"}


async def test_cache_hit_records_no_new_provider_usage(session) -> None:
    openai = _openai_fake()

    async def sink(record) -> None:
        await record_usage(record, session=session)

    service = _build_service(openai=openai, usage_sink=sink)
    card = _card()
    await service.generate_card_audio(card)
    await service.generate_card_audio(card)

    rows = (await session.execute(select(ProviderUsage))).scalars().all()
    assert len(rows) == 12, "a cache hit is free and must not add a usage row"


def _usage_record() -> UsageRecord:
    return UsageRecord(
        provider="openai",
        model=ext_config.profile("tts_reference")["model"],
        profile="tts_reference",
        unit="characters",
        qty=10.0,
        cost_usd=0.0005,
        latency_ms=7,
        meta={"register": "target"},
    )


async def test_usage_is_written_directly_when_telemetry_is_absent(
    session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T2.3 may not exist yet: the bridge must still fill ``provider_usage``."""
    monkeypatch.setattr(tts_service, "_telemetry_recorder", lambda: None)

    await record_usage(_usage_record(), session=session)

    rows = (await session.execute(select(ProviderUsage))).scalars().all()
    assert len(rows) == 1
    assert rows[0].provider == "openai"
    assert rows[0].qty == Decimal("10.000000")
    assert rows[0].cost_usd == Decimal("0.000500000")
    assert rows[0].meta["register"] == "target"


async def test_usage_delegates_to_the_telemetry_recorder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When T2.3 is present the TTS module uses it instead of writing rows."""
    telemetry = pytest.importorskip("app.ext.telemetry.usage")
    seen: list[dict[str, Any]] = []

    async def recorder(**kwargs: Any) -> int:
        seen.append(kwargs)
        return 1

    monkeypatch.setattr(telemetry, "record_usage", recorder)

    await record_usage(_usage_record())

    assert len(seen) == 1
    assert seen[0]["provider"] == "openai"
    assert seen[0]["unit"] == "characters"
    assert seen[0]["qty"] == 10.0
    assert seen[0]["session"] is None


# --------------------------------------------------------------------------- #
# T3.4 acceptance: MP3 and WAV (PCM16, 16 kHz, mono — ADR-006)
# --------------------------------------------------------------------------- #
async def test_wav_output_is_pcm16_16k_mono() -> None:
    openai = _openai_fake()
    store = MemoryTTSStore()
    service = _build_service(openai=openai, store=store)
    card = _card()

    result = await service.generate_card_audio(card, include_wav=True)

    assert len(result["audio"]) == 12
    assert len(result["wav"]) == 12
    clip = result["wav"][0]
    assert clip["key"] == f"cards/{card['id']}/target_0.75.wav"
    assert clip["format"] == "wav"
    payload = await store.get(clip["key"])
    info = wav_info(payload)
    assert (info.channels, info.sample_rate, info.sample_width) == (1, 16000, 2)
    assert info.frames == 4000, "250 ms of 16 kHz audio, sample for sample"
    assert clip["bytes"] == len(payload)
    assert is_wav_pcm16_16k_mono(payload)

    mp3_payload = await store.get(result["audio"][0]["key"])
    assert looks_like_mp3(mp3_payload)
    assert mp3_payload.startswith(b"\xff\xfb\x90\x64"), "MP3 bytes are stored verbatim"
    assert not is_wav_pcm16_16k_mono(mp3_payload)


# --------------------------------------------------------------------------- #
# Cache identity and the §3.9 object layout
# --------------------------------------------------------------------------- #
def test_cache_key_is_content_addressed() -> None:
    base = cache_key("Hello there", "voice-1", 1.0, "sonic-3.6")
    assert len(base) == 64
    assert base == cache_key("Hello there", "voice-1", 1, "sonic-3.6")
    assert base != cache_key("Hello there", "voice-1", 0.75, "sonic-3.6")
    assert base != cache_key("Hello there", "voice-2", 1.0, "sonic-3.6")
    assert base != cache_key("Hello there", "voice-1", 1.0, "v4-turbo")
    assert base != cache_key("Hello there!", "voice-1", 1.0, "sonic-3.6")


def test_cache_key_includes_the_provider() -> None:
    """Plan BYOK §3: the identity is provider + model + voice + speed."""
    identity = cache_key("Hello there", "voice-1", 1.0, "gpt-4o-mini-tts", provider="openai")
    assert identity != cache_key("Hello there", "voice-1", 1.0, "gpt-4o-mini-tts")
    assert identity != cache_key(
        "Hello there", "voice-1", 1.0, "gpt-4o-mini-tts", provider="fallback"
    )
    assert identity == cache_key(
        "Hello there", "voice-1", 1.0, "gpt-4o-mini-tts", provider="openai"
    )


def test_object_keys_follow_the_section_3_9_layout() -> None:
    assert card_audio_key("card-1", "native", 1.0) == "cards/card-1/native_1.mp3"
    assert card_audio_key("card-1", "formal", 0.75, "pcm16") == "cards/card-1/formal_0.75.wav"
    assert take_key("card-1", "take-9") == "takes/card-1/take-9.wav"
    assert utterance_key(7, "session-1", "utt-1") == "utterances/7/session-1/utt-1.wav"
    assert word_audio_key("word-1", "voice-1", 0.75) == "words/word-1/voice-1_0.75.mp3"


async def test_local_store_round_trip_and_identity(tmp_path: Path) -> None:
    store = LocalTTSStore(tmp_path / "tts")
    key = card_audio_key("card-1", "native", 1.0)
    identity = cache_key("Hello there", "voice-1", 1.0, "sonic-3.6")
    assert await store.head(key) is None

    await store.put(key, b"\xff\xfb\x90\x64", cache_key=identity, content_type="audio/mpeg")

    stored = await store.head(key)
    assert stored is not None
    assert stored.size == 4
    assert stored.cache_key == identity
    assert await store.get(key) == b"\xff\xfb\x90\x64"
    assert (tmp_path / "tts" / key).is_file()
    # Same object key, different text: the identity must not match any more.
    edited = cache_key("Hello there!", "voice-1", 1.0, "sonic-3.6")
    assert stored.cache_key != edited


# --------------------------------------------------------------------------- #
# OpenAI: the runtime wire contract (offline)
# --------------------------------------------------------------------------- #
def _openai_adapter(handler: Any) -> OpenAIAdapter:
    return OpenAIAdapter(
        "test-key",
        base_url="https://openai.test/v1",
        transport=httpx.MockTransport(handler),
        voices=openai_voice_catalog(),
        accent_instructions=openai_accent_instructions(),
    )


async def test_openai_adapter_posts_the_documented_request() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content=b"\xff\xfb\x90\x64")

    adapter = _openai_adapter(handler)
    model = str(profile_spec("tts_hvpt")["model"])
    params = ext_config.profile("tts_hvpt")["params"]
    uk_voice = next(entry["id"] for entry in params["voices"] if entry["accent"] == "uk")
    result = await adapter.synthesize(
        "Hello there", voice=uk_voice, speed=0.75, model=model, fmt="mp3"
    )

    body = seen["body"]
    assert seen["url"] == OPENAI_TTS_URL
    assert seen["headers"]["authorization"] == "Bearer test-key"
    assert seen["headers"]["content-type"] == "application/json"
    assert seen["headers"]["accept"] == "audio/*"
    assert body["model"] == model
    assert body["input"] == "Hello there"
    assert body["voice"] == uk_voice
    assert body["response_format"] == "mp3"
    assert body["speed"] == 0.75
    assert body["instructions"] == params["accent_instructions"]["uk"]
    assert result.audio == b"\xff\xfb\x90\x64"
    assert result.format == "mp3"
    assert result.provider == "openai"
    assert result.voice == uk_voice
    assert result.speed == 0.75
    assert result.characters == len("Hello there")
    assert result.latency_ms >= 1

    # An adapter with no accent instructions sends no `instructions` field.
    neutral_adapter = OpenAIAdapter(
        "test-key",
        base_url="https://openai.test/v1",
        transport=httpx.MockTransport(handler),
    )
    await neutral_adapter.synthesize("Hi", voice="onyx", speed=1.0, model=model, fmt="mp3")
    assert "instructions" not in seen["body"]
    await neutral_adapter.aclose()
    await adapter.aclose()


async def test_openai_adapter_guards_the_input_and_the_container() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=b"\xff\xfb\x90\x64")

    adapter = _openai_adapter(handler)
    model = str(profile_spec("tts_reference")["model"])

    with pytest.raises(TTSConfigurationError, match=str(OPENAI_MAX_INPUT_CHARS)):
        await adapter.synthesize(
            "x" * (OPENAI_MAX_INPUT_CHARS + 1),
            voice="ballad",
            speed=1.0,
            model=model,
        )
    with pytest.raises(TTSConfigurationError, match="24 kHz"):
        await adapter.synthesize("Hi", voice="ballad", speed=1.0, model=model, fmt="pcm16")
    with pytest.raises(TTSConfigurationError, match="voice"):
        await adapter.synthesize("Hi", voice="not-a-voice", speed=1.0, model=model)
    assert requests == [], "a configuration error never reaches the provider"
    await adapter.aclose()


async def test_openai_adapter_maps_http_errors_to_typed_failures() -> None:
    model = str(profile_spec("tts_reference")["model"])

    def _adapter_for(status: int) -> OpenAIAdapter:
        return _openai_adapter(lambda _request: httpx.Response(status, text="upstream"))

    adapter = _adapter_for(503)
    with pytest.raises(TTSProviderUnavailableError) as transient:
        await adapter.synthesize("Hi", voice="ballad", speed=1.0, model=model)
    assert transient.value.status_code == 503
    assert transient.value.retryable is True
    await adapter.aclose()

    adapter = _adapter_for(429)
    with pytest.raises(TTSProviderUnavailableError) as limited:
        await adapter.synthesize("Hi", voice="ballad", speed=1.0, model=model)
    assert limited.value.status_code == 429
    assert limited.value.retryable is True
    await adapter.aclose()

    adapter = _adapter_for(401)
    with pytest.raises(TTSProviderError) as fatal:
        await adapter.synthesize("Hi", voice="ballad", speed=1.0, model=model)
    assert fatal.value.retryable is False
    assert "upstream" in str(fatal.value)
    await adapter.aclose()


async def test_openai_adapter_validates_the_configured_voices_and_speed() -> None:
    with pytest.raises(TTSConfigurationError, match="does not document"):
        OpenAIAdapter(
            "test-key",
            base_url="https://openai.test/v1",
            voices=[Voice(id="not-a-voice", accent="us")],
        )
    adapter = OpenAIAdapter("test-key", base_url="https://openai.test/v1")
    try:
        assert adapter.supports_speed(0.25) is True
        assert adapter.supports_speed(4.0) is True
        assert adapter.supports_speed(0.1) is False
        assert adapter.supports_speed(4.5) is False
        # The documented catalogue is the fallback when the profile pins none.
        catalog = await adapter.voices(minimum=len(OPENAI_TTS_VOICES))
        assert {voice.id for voice in catalog} == set(OPENAI_TTS_VOICES)
    finally:
        await adapter.aclose()


def test_the_canonical_voice_catalog_comes_from_the_profiles() -> None:
    catalog = openai_voice_catalog()
    reference = pinned_voices("tts_reference")
    hvpt = pinned_voices("tts_hvpt")
    ids = [voice.id for voice in catalog]

    assert reference, "tts_reference pins the card voice through params.voice"
    assert {voice.id for voice in reference} <= set(ids)
    assert {voice.id for voice in hvpt} <= set(ids)
    assert len(ids) == len(set(ids)), "a repeated voice is declared once"
    accents = {voice.accent for voice in catalog if voice.accent}
    assert accents == {"us", "uk", "au", "in"}
    assert openai_accent_instructions() == profile_params("tts_hvpt")["accent_instructions"]


# --------------------------------------------------------------------------- #
# Cartesia and ElevenLabs: kept for forks, wire contract unchanged
# --------------------------------------------------------------------------- #
async def test_cartesia_adapter_posts_the_documented_request() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content=b"\xff\xfb\x90\x64")

    adapter = CartesiaAdapter("test-key", transport=httpx.MockTransport(handler))
    model = "sonic-3.6"
    result = await adapter.synthesize(
        "Hello there", voice="voice-1", speed=0.75, model=model, fmt="mp3"
    )

    body = seen["body"]
    assert seen["url"] == CARTESIA_TTS_URL
    assert seen["headers"]["x-api-key"] == "test-key"
    assert seen["headers"]["cartesia-version"] == CARTESIA_API_VERSION
    assert body["model_id"] == model
    assert body["transcript"] == "Hello there"
    assert body["voice"] == {"mode": "id", "id": "voice-1"}
    assert body["speed"] == 0.75
    assert body["output_format"]["container"] == "mp3"
    assert result.audio == b"\xff\xfb\x90\x64"
    assert result.format == "mp3"
    assert result.characters == len("Hello there")
    assert result.latency_ms >= 1

    await adapter.synthesize("Hello there", voice="voice-1", speed=1.0, model=model, fmt="pcm16")
    assert seen["body"]["output_format"] == {
        "container": "raw",
        "encoding": "pcm_s16le",
        "sample_rate": 16000,
    }
    await adapter.aclose()


async def test_elevenlabs_adapter_requests_pcm16_for_wav_output() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content=b"\x00\x00" * 16)

    adapter = ElevenLabsAdapter("el-key", transport=httpx.MockTransport(handler))
    model = "eleven_v4_turbo"
    await adapter.synthesize("ship", voice="voice-9", speed=1.15, model=model, fmt="pcm16")

    assert seen["url"].startswith(f"{ELEVENLABS_TTS_URL}/voice-9")
    assert "output_format=pcm_16000" in seen["url"]
    assert seen["headers"]["xi-api-key"] == "el-key"
    assert seen["body"] == {
        "text": "ship",
        "model_id": model,
        "voice_settings": {"speed": 1.15},
    }
    await adapter.aclose()


async def test_cartesia_http_errors_are_typed() -> None:
    model = "sonic-3.6"

    def unavailable(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="upstream down")

    adapter = CartesiaAdapter("test-key", transport=httpx.MockTransport(unavailable))
    with pytest.raises(TTSProviderUnavailableError) as transient:
        await adapter.synthesize("Hi", voice="v", speed=1.0, model=model)
    assert transient.value.status_code == 503
    assert transient.value.retryable is True

    def rejected(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="bad key")

    adapter = CartesiaAdapter("test-key", transport=httpx.MockTransport(rejected))
    with pytest.raises(TTSProviderError) as fatal:
        await adapter.synthesize("Hi", voice="v", speed=1.0, model=model)
    assert fatal.value.retryable is False
    assert "bad key" in str(fatal.value)


# --------------------------------------------------------------------------- #
# Facade and configuration seams
# --------------------------------------------------------------------------- #
async def test_module_facade_uses_the_installed_service() -> None:
    openai = _openai_fake()
    service = _build_service(openai=openai)
    set_service(service)
    try:
        result = await generate_card_audio(_card())
    finally:
        set_service(None)
    assert result["generated"] == 12
    assert len(result["audio"]) == 12


async def test_memory_service_serves_the_tts_profiles_without_a_key() -> None:
    service = memory_service()
    try:
        card = await service.generate_card_audio(_card())
        clips = await service.generate_hvpt_audio("ship", word_id=str(uuid.uuid4()))
    finally:
        await service.aclose()
    assert card["provider"] == "openai"
    assert len(clips) == 4


def test_no_provider_key_means_no_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CARTESIA_API_KEY", "")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    get_settings.cache_clear()
    try:
        assert build_adapters() == {}
    finally:
        get_settings.cache_clear()


def test_the_openai_key_is_the_runtime_tts_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-tts-test")
    monkeypatch.setenv("CARTESIA_API_KEY", "")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "")
    get_settings.cache_clear()
    try:
        adapters = build_adapters()
    finally:
        get_settings.cache_clear()
    assert set(adapters) == {"openai"}
    assert adapters["openai"].name == "openai"
    assert isinstance(adapters["openai"], OpenAIAdapter)


def test_store_mode_picks_the_local_filesystem_backend(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("EP_TTS_STORE", "local")
    monkeypatch.setenv("EP_REPO_ROOT", str(tmp_path))
    get_settings.cache_clear()
    try:
        store = build_store()
    finally:
        get_settings.cache_clear()
    assert isinstance(store, LocalTTSStore)
    assert store.root == tmp_path / ".local" / "tts"
    assert store.root.is_dir()


def test_store_mode_defaults_to_memory_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EP_TTS_STORE", raising=False)
    get_settings.cache_clear()
    try:
        assert isinstance(build_store(), MemoryTTSStore)
    finally:
        get_settings.cache_clear()

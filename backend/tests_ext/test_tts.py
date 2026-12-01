"""Tests for the reference TTS service and its audio cache (ROADMAP T3.4).

Every test is offline: providers are :class:`FakeTTSAdapter` instances (which
count their calls) and the store is in memory, on ``tmp_path`` or a boto3 client
that only signs URLs.  The paid paths are exercised through
``httpx.MockTransport``, which asserts the wire contract without a socket.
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
    CartesiaAdapter,
    ElevenLabsAdapter,
    FakeTTSAdapter,
    TTSAllProvidersFailed,
    TTSProviderError,
    TTSProviderUnavailableError,
    build_adapters,
    provider_chain,
    reference_speeds,
)
from app.ext.tts.service import (
    TTSService,
    UsageRecord,
    UsageSink,
    generate_card_audio,
    record_usage,
    set_service,
)

CARD_COLUMNS = (
    "target_sentence",
    "register_casual",
    "register_native",
    "register_formal",
)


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


def _fake_pair() -> tuple[FakeTTSAdapter, FakeTTSAdapter]:
    """Adapters named after the two real providers, so the chain matches."""
    return FakeTTSAdapter(name="cartesia"), FakeTTSAdapter(name="elevenlabs")


def _build_service(
    *,
    cartesia: FakeTTSAdapter | None = None,
    elevenlabs: FakeTTSAdapter | None = None,
    store: MemoryTTSStore | None = None,
    usage_sink: UsageSink | None = None,
) -> TTSService:
    adapters: dict[str, Any] = {}
    if cartesia is not None:
        adapters["cartesia"] = cartesia
    if elevenlabs is not None:
        adapters["elevenlabs"] = elevenlabs
    return TTSService(
        adapters=adapters,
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
    cartesia, _ = _fake_pair()
    store = MemoryTTSStore()
    service = _build_service(cartesia=cartesia, store=store)
    card = _card()

    first = await service.generate_card_audio(card)
    assert first["generated"] == 12  # target + 3 registers, 3 speeds
    assert first["cache_hits"] == 0
    assert len(cartesia.calls) == 12
    assert len(store.puts) == 12

    second = await service.generate_card_audio(card)
    assert second["generated"] == 0
    assert second["cache_hits"] == 12
    assert len(cartesia.calls) == 12, "a cache hit must not reach the provider"
    assert len(store.puts) == 12, "a cache hit must not rewrite the object"
    assert second["audio"] == first["audio"]
    assert second["reference_audio_url"] == first["reference_audio_url"]
    assert second["cost_usd"] == 0.0


async def test_edited_sentence_is_regenerated_not_reused() -> None:
    cartesia, _ = _fake_pair()
    service = _build_service(cartesia=cartesia)
    card = _card()
    await service.generate_card_audio(card)

    edited = dict(card, target_sentence="I would rather have stayed home tonight.")
    result = await service.generate_card_audio(edited)

    assert result["generated"] == 3, "only the edited text is re-synthesised"
    assert result["cache_hits"] == 9, "the untouched registers stay cached"
    assert len(cartesia.calls) == 15


# --------------------------------------------------------------------------- #
# T3.4 acceptance: fallback to the secondary provider, in config order
# --------------------------------------------------------------------------- #
async def test_secondary_provider_answers_when_the_primary_fails() -> None:
    cartesia, elevenlabs = _fake_pair()
    cartesia.queue_failure(TTSProviderUnavailableError("cartesia", "503 unavailable"))
    service = _build_service(cartesia=cartesia, elevenlabs=elevenlabs)

    result = await service.generate_card_audio(_card())

    chain = provider_chain("tts_reference")
    assert [target.provider for target in chain] == ["cartesia", "elevenlabs"]
    assert len(cartesia.calls) == 1, "the dead provider is tried once, then abandoned"
    assert len(elevenlabs.calls) == 12, "the whole card comes from the fallback voice"
    assert result["provider"] == "elevenlabs"
    assert result["model"] == chain[1].model
    assert {call.model for call in elevenlabs.calls} == {chain[1].model}
    assert len(result["audio"]) == 12


async def test_all_providers_failing_raises_a_typed_error() -> None:
    cartesia, elevenlabs = _fake_pair()
    cartesia.queue_failure(TTSProviderUnavailableError("cartesia", "boom"))
    elevenlabs.queue_failure(TTSProviderUnavailableError("elevenlabs", "boom"))
    service = _build_service(cartesia=cartesia, elevenlabs=elevenlabs)

    with pytest.raises(TTSAllProvidersFailed) as caught:
        await service.generate_card_audio(_card())

    assert caught.value.profile == "tts_reference"
    assert len(caught.value.failures) == 2
    assert "tts_reference" in str(caught.value)


# --------------------------------------------------------------------------- #
# T3.4 acceptance: target + 3 registers x the three speeds of §3.6
# --------------------------------------------------------------------------- #
async def test_card_audio_covers_target_three_registers_and_three_speeds() -> None:
    cartesia, _ = _fake_pair()
    service = _build_service(cartesia=cartesia)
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
    assert {call.text for call in cartesia.calls} == {card[column] for column in CARD_COLUMNS}
    assert all(call.model == ext_config.profile("tts_reference")["model"] for call in cartesia.calls)
    assert result["reference_audio_url"] == next(
        clip["url"]
        for clip in clips
        if clip["register"] == "target" and clip["speed"] == 1.0
    )


# --------------------------------------------------------------------------- #
# T3.4 acceptance: >= 4 voices/sotaques for HVPT
# --------------------------------------------------------------------------- #
async def test_hvpt_audio_has_four_voices_and_distinct_accents() -> None:
    _, elevenlabs = _fake_pair()
    service = _build_service(elevenlabs=elevenlabs)
    params = ext_config.profile("tts_hvpt")["params"]
    word_id = str(uuid.uuid4())

    clips = await service.generate_hvpt_audio("ship", word_id=word_id)

    assert len(clips) >= int(params["min_voices"]) == 4
    assert {clip["accent"] for clip in clips} == set(params["accents"])
    assert len({clip["voice"] for clip in clips}) == len(clips)
    assert all(clip["register"] == "word" and clip["format"] == "mp3" for clip in clips)
    assert all(clip["key"].startswith(f"words/{word_id}/") for clip in clips)
    assert len(elevenlabs.calls) == 4

    again = await service.generate_hvpt_audio("ship", word_id=word_id)
    assert len(elevenlabs.calls) == 4, "the second request is served by the cache"
    assert [clip["voice"] for clip in again] == [clip["voice"] for clip in clips]


# --------------------------------------------------------------------------- #
# T3.4 acceptance: signed URLs with EP_SIGNED_URL_TTL_S
# --------------------------------------------------------------------------- #
async def test_signed_urls_use_the_configured_ttl(ttl_1234: None) -> None:
    cartesia, _ = _fake_pair()
    store = MemoryTTSStore()
    service = _build_service(cartesia=cartesia, store=store)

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
    cartesia, _ = _fake_pair()

    async def sink(record) -> None:
        await record_usage(record, session=session)

    service = _build_service(cartesia=cartesia, usage_sink=sink)
    card = _card()

    await service.generate_card_audio(card)

    rows = (await session.execute(select(ProviderUsage))).scalars().all()
    assert len(rows) == 12
    assert {row.provider for row in rows} == {"cartesia"}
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
    cartesia, _ = _fake_pair()

    async def sink(record) -> None:
        await record_usage(record, session=session)

    service = _build_service(cartesia=cartesia, usage_sink=sink)
    card = _card()
    await service.generate_card_audio(card)
    await service.generate_card_audio(card)

    rows = (await session.execute(select(ProviderUsage))).scalars().all()
    assert len(rows) == 12, "a cache hit is free and must not add a usage row"


def _usage_record() -> UsageRecord:
    return UsageRecord(
        provider="cartesia",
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
    assert rows[0].provider == "cartesia"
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
    assert seen[0]["provider"] == "cartesia"
    assert seen[0]["unit"] == "characters"
    assert seen[0]["qty"] == 10.0
    assert seen[0]["session"] is None


# --------------------------------------------------------------------------- #
# T3.4 acceptance: MP3 and WAV (PCM16, 16 kHz, mono — ADR-006)
# --------------------------------------------------------------------------- #
async def test_wav_output_is_pcm16_16k_mono() -> None:
    cartesia, _ = _fake_pair()
    store = MemoryTTSStore()
    service = _build_service(cartesia=cartesia, store=store)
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
# Real endpoints: the wire contract is asserted with an offline transport
# --------------------------------------------------------------------------- #
async def test_cartesia_adapter_posts_the_documented_request() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content=b"\xff\xfb\x90\x64")

    adapter = CartesiaAdapter("test-key", transport=httpx.MockTransport(handler))
    model = ext_config.profile("tts_reference")["model"]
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
    model = ext_config.profile("tts_hvpt")["model"]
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


async def test_provider_http_errors_are_typed() -> None:
    model = ext_config.profile("tts_reference")["model"]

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
    cartesia, _ = _fake_pair()
    service = _build_service(cartesia=cartesia)
    set_service(service)
    try:
        result = await generate_card_audio(_card())
    finally:
        set_service(None)
    assert result["generated"] == 12
    assert len(result["audio"]) == 12


def test_no_provider_key_means_no_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CARTESIA_API_KEY", "")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "")
    get_settings.cache_clear()
    try:
        assert build_adapters() == {}
    finally:
        get_settings.cache_clear()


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

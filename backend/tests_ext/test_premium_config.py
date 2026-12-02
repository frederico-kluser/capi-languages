"""The premium OpenAI + OpenRouter configuration (plan BYOK §3, ROADMAP §3.6).

This module is the contract test of the configuration switch: the generated
catalogue may only route to OpenAI and OpenRouter, the CAPT engines are switched
off by configuration (``provider: none``), the budget flags mirror that reality,
and the router reads the effective BYOK key instead of the environment settings.

The *fork* behaviour of the kept Azure/Speechace code is covered by
``test_capt.py``/``test_speechace.py`` with an injected fork profile; here the
canonical, disabled state is asserted.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest
import yaml

from app.ext.capt import azure, speechace
from app.ext.capt.azure import CaptConfig, CaptConfigurationError
from app.ext.capt.speechace import SpeechaceConfig, SpeechaceDisabledError
from app.ext.core import config as ext_config
from app.ext.core.settings import get_settings
from app.ext.events import Envelope
from app.ext.insights import acoustic
from app.ext.providers import keys as provider_keys
from app.ext.telemetry import budget
from app.ext.words import pronounce
from app.ext.workers.__main__ import GROUPS

REPO_ROOT = Path(__file__).resolve().parents[2]
ROUTER_PACKAGE = REPO_ROOT / "packages" / "llm_router"
if str(ROUTER_PACKAGE) not in sys.path:
    # The package is a sibling of backend/ and is not installed in every venv.
    sys.path.insert(0, str(ROUTER_PACKAGE))
PROVIDERS_PATH = REPO_ROOT / "config" / "providers.yaml"
FLAGS_PATH = REPO_ROOT / "config" / "flags.yaml"

#: Providers of the runtime (plan BYOK §0.1).
RUNTIME_PROVIDERS = {"openai", "openrouter"}

#: Profiles the code reads (grep-verified consumers); none may disappear.
CONSUMED_PROFILES = {
    "voice_fast",
    "voice_nuance",
    "voice_openai",
    "diagnostic_frontier",
    "realtime",
    "embeddings",
    "stt_stream",
    "stt_verbatim",
    "tts_reference",
    "tts_hvpt",
    "capt_primary",
    "capt_cefr",
    "capt_local",
    "lexicon",
}


def _catalog() -> dict:
    return yaml.safe_load(PROVIDERS_PATH.read_text(encoding="utf-8"))


def _flags() -> dict:
    return yaml.safe_load(FLAGS_PATH.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- #
# Catalogue: OpenAI + OpenRouter only
# --------------------------------------------------------------------------- #
def test_the_catalogue_keeps_every_profile_the_code_reads() -> None:
    profiles = _catalog()["profiles"]
    assert CONSUMED_PROFILES <= set(profiles)


def test_only_the_capt_profiles_are_disabled_and_none_is_non_runtime() -> None:
    profiles = _catalog()["profiles"]
    for name, spec in profiles.items():
        provider = str(spec.get("provider", "")).lower()
        if name.startswith("capt_"):
            assert provider == "none", name
            assert spec.get("enabled") is False, name
        elif name == "lexicon":
            # The local CMUdict/wordfreq lexicon is not an AI provider.
            assert provider == "local", name
        else:
            assert provider in RUNTIME_PROVIDERS, (name, provider)


def test_the_text_profiles_follow_the_premium_choice() -> None:
    profiles = _catalog()["profiles"]
    assert profiles["voice_fast"]["provider"] == "openrouter"
    assert profiles["voice_fast"]["model"] == "anthropic/claude-haiku-5.5"
    assert profiles["voice_fast"]["alt"] == ["anthropic/claude-sonnet-5.5"]
    assert profiles["voice_fast"]["params"]["session_sticky"] is True
    assert profiles["voice_nuance"]["model"] == "anthropic/claude-sonnet-5.5"
    assert profiles["voice_nuance"]["alt"] == ["anthropic/claude-fable-5.2"]
    assert profiles["voice_nuance"]["cost_usd_per_1m"] == {
        "in": 2.0,
        "out": 10.0,
        "cache_read": 0.1,
    }
    assert profiles["voice_openai"] == {
        "provider": "openai",
        "model": "gpt-6.2-sol",
        "cost_usd_per_1m": {"in": 2.0, "out": 10.0, "cache_read": 0.1},
    }
    assert profiles["diagnostic_frontier"]["provider"] == "openrouter"
    assert profiles["diagnostic_frontier"]["alt"] == [
        "openai/gpt-6.2-astra",
        "anthropic/claude-opus-5.5",
    ]
    assert profiles["diagnostic_frontier"]["params"]["response_format"] == "json_schema"


def test_the_embeddings_profile_pins_the_pgvector_width() -> None:
    embeddings = _catalog()["profiles"]["embeddings"]
    assert embeddings == {
        "provider": "openai",
        "model": "text-embedding-3-large",
        "params": {"dimensions": 1536},
        "cost_usd_per_1m": {"in": 0.13},
    }


def test_the_realtime_profile_is_live_first_and_keeps_the_legacy_vad() -> None:
    """Agent C reads ``api``/``alt``/``voices``; the old tests read the VAD."""
    realtime = _catalog()["profiles"]["realtime"]
    assert realtime["provider"] == "openai"
    assert realtime["model"] == "gpt-live-1.1"
    assert realtime["api"] == "live"
    assert realtime["alt"] == [{"model": "gpt-realtime-2.1", "api": "realtime"}]
    assert realtime["params"]["turn_detection"] == {
        "type": "semantic_vad",
        "eagerness": "auto",
    }
    assert realtime["params"]["voices"] == {"tutor": "halo", "alt": "vesper"}
    assert realtime["cost_usd_per_min_audio"] == {"in": 0.05, "out": 0.02}
    assert realtime["flag"] == "elite"


def test_the_tts_profiles_are_speech_with_a_realtime_migration_alt() -> None:
    reference = _catalog()["profiles"]["tts_reference"]
    assert reference["provider"] == "openai"
    assert reference["model"] == "gpt-4o-mini-tts"
    assert reference["api"] == "speech"
    assert reference["params"]["speeds"] == [0.75, 1.0, 1.15]
    assert reference["alt"] == [{"model": "gpt-realtime-2.1-mini", "api": "realtime"}]
    hvpt = _catalog()["profiles"]["tts_hvpt"]
    assert hvpt["api"] == "speech"
    assert hvpt["params"]["min_voices"] == 4
    assert hvpt["params"]["accents"] == ["us", "uk", "au", "in"]
    assert set(hvpt["params"]["accent_instructions"]) == {"us", "uk", "au", "in"}
    assert {entry["accent"] for entry in hvpt["params"]["voices"]} == {
        "us",
        "uk",
        "au",
        "in",
    }


def test_the_verbatim_profile_carries_the_fidelity_prompt_and_timing_window() -> None:
    verbatim = _catalog()["profiles"]["stt_verbatim"]
    assert verbatim["provider"] == "openai"
    assert verbatim["model"] == "gpt-transcribe"
    params = verbatim["params"]
    assert params["prompt_preset"] == "verbatim_fidelity"
    assert "verbatim" in params["prompt"].lower()
    assert "disfluencies" in params["prompt"].lower()
    assert params["timing_model"] == "whisper-1"
    assert params["timing_until"] == "2027-02-26"
    assert params["response_format"] == "json"
    assert verbatim["cost_usd_per_min"] == 0.0045


def test_the_deprecated_models_used_by_this_release_left_the_forbidden_list() -> None:
    forbidden = set(_catalog()["forbidden_models"])
    assert "gpt-4o-mini-tts" not in forbidden
    assert "whisper-1" not in forbidden
    assert {"tts-1", "tts-1-hd", "gpt-4o-transcribe"} <= forbidden


# --------------------------------------------------------------------------- #
# Budget flags: no non-OpenAI provider switch survives
# --------------------------------------------------------------------------- #
def test_the_flags_name_the_runtime_providers_and_require_byok() -> None:
    flags = _flags()
    assert flags["providers"] == ["openai", "openrouter"]
    assert flags["byok_required"] is True
    assert flags["active_profile"] == "elite"
    assert flags["monthly_cap_usd"] == 100
    assert flags["alert_threshold"] == 0.8


def test_the_budget_profiles_carry_no_azure_switch() -> None:
    flags = _flags()
    assert set(flags["profiles"]) == {"lite", "elite", "ultra"}
    for name, profile in flags["profiles"].items():
        assert "azure_tier" not in profile, name
        assert profile["capt_primary"] is False, name
        assert profile["capt_cefr"] is False, name
        assert profile["capt_local"] is False, name
    assert flags["profiles"]["lite"]["voice_profile"] == "voice_fast"
    assert flags["profiles"]["elite"]["voice_profile"] == "voice_nuance"
    assert flags["profiles"]["ultra"]["voice_profile"] == "voice_openai"
    assert flags["profiles"]["elite"]["realtime"] is True
    assert flags["profiles"]["lite"]["realtime"] is False


# --------------------------------------------------------------------------- #
# CAPT disabled: typed, honest and never a fake note
# --------------------------------------------------------------------------- #
def test_the_capt_profiles_are_disabled_for_the_code() -> None:
    assert ext_config.profile_enabled(ext_config.profile("capt_primary")) is False
    assert ext_config.profile_enabled(ext_config.profile("capt_cefr")) is False
    assert ext_config.profile_enabled(ext_config.profile("capt_local")) is False
    assert azure.capt_profile_enabled() is False


def test_the_azure_config_refuses_a_disabled_profile() -> None:
    with pytest.raises(CaptConfigurationError, match="disabled"):
        CaptConfig.from_settings()
    with pytest.raises(CaptConfigurationError, match="disabled"):
        azure.build_client(settings=azure.ExtSettings(AZURE_SPEECH_KEY="unused"))
    # The core profiles keep their configuration: only CAPT is off.
    assert ext_config.profile("realtime")["provider"] == "openai"


def test_the_speechace_gate_is_off_everywhere() -> None:
    for profile in ("lite", "elite", "ultra", None):
        assert speechace.speechace_enabled(profile) is False
    with pytest.raises(SpeechaceDisabledError):
        speechace.ensure_speechace_enabled("ultra")
    with pytest.raises(speechace.SpeechaceConfigurationError, match="disabled"):
        SpeechaceConfig.from_settings()
    assert budget.provider_enabled("capt_cefr", "ultra") is False


def test_the_capt_worker_degrades_without_publishing_or_crashing() -> None:
    """No provider, no crash: the event is acknowledged as ``not_configured``."""
    envelope = Envelope(
        id="1-1",
        event="utterance.verbatim_ready",
        key="utt-1",
        payload={"utterance_id": "2b7f6f21-8a5f-4f2e-9d3c-1a2b3c4d5e6f", "session_id": "s"},
        stream="ep:utterance.verbatim_ready",
    )
    from app.ext.capt import worker as capt_worker

    outcome = __import__("asyncio").run(capt_worker.handle(envelope))
    assert outcome.reason == "not_configured"
    assert outcome.updated is False
    assert outcome.published is False
    assert outcome.usage_ids == ()
    assert GROUPS["capt"] == (
        ("utterance.verbatim_ready",),
        "app.ext.capt.worker:handle",
    )


def test_the_pronunciation_features_report_not_measured() -> None:
    # The insights v2 validator has no acoustic engine to anchor a finding.
    assert acoustic.enabled_engines() == ()
    # The optional word-game pronunciation step is off in the canonical config.
    assert pronounce.load_config().enabled is False
    # The session audit does not wait for evidence that cannot exist.
    from app.ext.audit import tracker

    assert tracker.capt_is_expected() is False


# --------------------------------------------------------------------------- #
# Router: the effective BYOK key replaces the environment settings
# --------------------------------------------------------------------------- #
@pytest.fixture
def router_env(monkeypatch: pytest.MonkeyPatch):
    """Neutral router environment: no test mode, no provider keys in the env."""
    for name in ("OPENAI_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("EP_TEST_MODE", "false")
    get_settings.cache_clear()
    provider_keys.invalidate_keys_cache()
    yield monkeypatch
    get_settings.cache_clear()
    provider_keys.invalidate_keys_cache()


def test_build_router_reads_the_effective_byok_key(router_env: pytest.MonkeyPatch) -> None:
    from llm_router.router import Router, build_router

    router_env.setattr(
        provider_keys,
        "effective_key_sync",
        lambda provider, settings=None: {
            "openai": "sk-openai-byok",
            "openrouter": "sk-or-byok",
        }[provider],
    )
    router = build_router()
    assert isinstance(router, Router)
    assert router.profiles()["voice_fast"] == "openrouter"
    assert router.profiles()["voice_openai"] == "openai"
    assert router.profiles()["embeddings"] == "openai"
    assert set(router._adapters) == {"openai", "openrouter"}


def test_build_router_degrades_to_the_environment_when_byok_fails(
    router_env: pytest.MonkeyPatch,
) -> None:
    from llm_router.router import Router, build_router

    def broken(provider: str, settings=None) -> str:
        raise RuntimeError("database down")

    router_env.setattr(provider_keys, "effective_key_sync", broken)
    router_env.setenv("OPENAI_API_KEY", "sk-openai-env")
    get_settings.cache_clear()
    router = build_router()
    assert isinstance(router, Router)
    assert set(router._adapters) == {"openai"}


def test_build_router_without_any_key_is_the_fake_router(
    router_env: pytest.MonkeyPatch,
) -> None:
    from llm_router.fake import FakeRouter
    from llm_router.router import build_router

    router_env.setattr(provider_keys, "effective_key_sync", lambda provider, settings=None: "")
    assert isinstance(build_router(), FakeRouter)


async def test_the_openai_adapter_uses_the_effective_key_in_the_header(
    router_env: pytest.MonkeyPatch,
) -> None:
    from llm_router.openai_adapter import OpenAIAdapter

    router_env.setattr(
        provider_keys, "effective_key_sync", lambda provider, settings=None: "sk-openai-byok"
    )
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["authorization"] = request.headers["authorization"]
        return httpx.Response(
            200,
            json={
                "object": "list",
                "data": [{"index": 0, "embedding": [0.1]}],
                "usage": {"prompt_tokens": 1},
            },
        )

    adapter = OpenAIAdapter.from_effective_key(
        base_url="https://openai.test/v1",
        client=httpx.AsyncClient(
            base_url="https://openai.test/v1",
            transport=httpx.MockTransport(handler),
        ),
    )
    try:
        await adapter.embed(["hello"])
    finally:
        await adapter.aclose()
    assert seen["authorization"] == "Bearer sk-openai-byok"


async def test_the_embeddings_request_carries_the_dimensions() -> None:
    from llm_router.openai_adapter import OpenAIAdapter

    spec = _catalog()["profiles"]["embeddings"]
    body: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        body.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "object": "list",
                "data": [{"index": 0, "embedding": [0.1]}],
                "usage": {"prompt_tokens": 1},
            },
        )

    adapter = OpenAIAdapter(
        api_key="sk-test",
        base_url="https://openai.test/v1",
        client=httpx.AsyncClient(
            base_url="https://openai.test/v1",
            transport=httpx.MockTransport(handler),
        ),
        catalog=_catalog(),
    )
    try:
        await adapter.embed(["hello"])
    finally:
        await adapter.aclose()
    assert body["model"] == spec["model"] == "text-embedding-3-large"
    assert body["dimensions"] == spec["params"]["dimensions"] == 1536

"""Environment contract of the worker (ROADMAP T3.3, §3.9)."""

from __future__ import annotations

from pathlib import Path

import pytest

from voice_engine.config import DEFAULT_SAMPLE_RATE, Settings, repo_root


def test_defaults_are_offline_safe() -> None:
    settings = Settings.from_env({})
    assert settings.backend_url == "http://backend:8000"
    assert settings.sample_rate == DEFAULT_SAMPLE_RATE == 16_000
    assert settings.num_channels == 1
    assert settings.has_llm is False
    assert settings.has_livekit is False
    assert settings.has_backend is True
    # The end-of-turn contract of the acceptance criteria.
    assert settings.hesitation_ms == 2000.0
    assert settings.endpoint_min_silence_ms < settings.hesitation_ms < settings.hard_endpoint_ms


def test_environment_overrides_every_knob() -> None:
    settings = Settings.from_env(
        {
            "EP_BACKEND_INTERNAL_URL": "https://backend.internal:8443/",
            "EP_SERVICE_TOKEN": "token-123",  # noqa: S105  # noqa: S105 - fake credential
            "EP_HTTP_TIMEOUT_S": "3.5",
            "LIVEKIT_URL": "wss://ep.livekit.cloud",
            "LIVEKIT_API_KEY": "key",
            "LIVEKIT_API_SECRET": "secret",
            "LIVEKIT_AGENT_NAME": "ep-voice-engine",
            "DEEPGRAM_API_KEY": "dg",
            "CARTESIA_API_KEY": "ct",
            "OPENROUTER_API_KEY": "or",
            "EP_VAD_THRESHOLD": "0.7",
            "EP_ENDPOINT_MIN_SILENCE_MS": "250",
            "EP_HESITATION_MS": "1800",
            "EP_HARD_ENDPOINT_MS": "2600",
            "EP_MAX_TURNS": "3",
        }
    )
    assert settings.backend_url == "https://backend.internal:8443/"
    assert settings.service_token == "token-123"  # noqa: S105
    assert settings.http_timeout_s == 3.5
    assert settings.has_livekit is True
    assert settings.has_llm is True
    assert settings.vad_threshold == 0.7
    assert settings.hesitation_ms == 1800.0
    assert settings.hard_endpoint_ms == 2600.0
    assert settings.max_turns == 3
    settings.validate()


def test_invalid_numbers_fall_back_to_defaults() -> None:
    settings = Settings.from_env({"EP_HESITATION_MS": "not-a-number", "EP_MAX_TURNS": ""})
    assert settings.hesitation_ms == 2000.0
    assert settings.max_turns == 0


def test_validate_rejects_a_hard_endpoint_inside_the_hesitation_window() -> None:
    with pytest.raises(ValueError, match="EP_HARD_ENDPOINT_MS"):
        Settings.from_env({"EP_HESITATION_MS": "2000", "EP_HARD_ENDPOINT_MS": "2000"}).validate()
    with pytest.raises(ValueError, match="EP_ENDPOINT_MIN_SILENCE_MS"):
        Settings.from_env(
            {"EP_ENDPOINT_MIN_SILENCE_MS": "3000", "EP_HARD_ENDPOINT_MS": "3000"}
        ).validate()


def test_providers_path_resolution(tmp_path: Path) -> None:
    empty = Settings.from_env({"EP_PROVIDERS_CONFIG": str(tmp_path / "missing.yaml")})
    assert empty.providers_path() is None

    target = tmp_path / "providers.yaml"
    target.write_text("profiles: {}\n", encoding="utf-8")
    configured = Settings.from_env({"EP_PROVIDERS_CONFIG": str(target)})
    assert configured.providers_path() == target


def test_this_checkout_exposes_the_canonical_config() -> None:
    root = repo_root()
    assert root is not None and (root / "ROADMAP.md").is_file()
    settings = Settings.from_env({"EP_PROVIDERS_CONFIG": str(root / "config" / "providers.yaml")})
    assert settings.providers_path() is not None

"""Tests of the environment contract and the weights report (ROADMAP T6.4)."""

from __future__ import annotations

import pytest

from capt_local.config import (
    DEFAULT_MAX_AUDIO_BYTES,
    DEFAULT_MISPRONUNCIATION_BELOW,
    DEFAULT_MODEL_ID,
    DEFAULT_SAMPLE_RATE,
    WEIGHTS,
    Settings,
    weights_summary,
)
from capt_local.model import Wav2Vec2Engine


def test_the_defaults_match_the_documented_values() -> None:
    settings = Settings()
    assert settings.model_id == DEFAULT_MODEL_ID == "facebook/wav2vec2-lv-60-espeak-cv-ft"
    assert settings.sample_rate == DEFAULT_SAMPLE_RATE == 16_000
    assert settings.max_audio_bytes == DEFAULT_MAX_AUDIO_BYTES
    assert settings.mispronunciation_below == DEFAULT_MISPRONUNCIATION_BELOW == 60.0
    assert settings.device == "cpu"
    assert settings.service_token == ""


def test_the_environment_overrides_every_field() -> None:
    settings = Settings.from_env(
        {
            "EP_CAPT_LOCAL_MODEL": "local/test-model",
            "EP_CAPT_LOCAL_DEVICE": "cuda",
            "EP_CAPT_LOCAL_LANGUAGE": "en-gb",
            "EP_CAPT_LOCAL_SERVICE_TOKEN": "secret",
            "EP_CAPT_LOCAL_SAMPLE_RATE": "8000",
            "EP_CAPT_LOCAL_MAX_AUDIO_BYTES": "1024",
            "EP_CAPT_LOCAL_MODEL_CACHE_DIR": "C:/cache",
            "EP_CAPT_LOCAL_MISPRONUNCIATION_BELOW": "50",
            "EP_CAPT_LOCAL_HOST": "0.0.0.0",
            "EP_CAPT_LOCAL_PORT": "9000",
        }
    )
    assert settings.model_id == "local/test-model"
    assert settings.device == "cuda"
    assert settings.language == "en-gb"
    assert settings.service_token == "secret"
    assert settings.sample_rate == 8000
    assert settings.max_audio_bytes == 1024
    assert settings.model_cache_dir == "C:/cache"
    assert settings.mispronunciation_below == 50.0
    assert settings.host == "0.0.0.0"
    assert settings.port == 9000


def test_an_invalid_number_falls_back_to_the_default() -> None:
    settings = Settings.from_env({"EP_CAPT_LOCAL_SAMPLE_RATE": "not-a-number"})
    assert settings.sample_rate == DEFAULT_SAMPLE_RATE


def test_the_weights_the_real_audio_path_needs_are_declared() -> None:
    summary = weights_summary()
    names = [item["name"] for item in summary]
    assert DEFAULT_MODEL_ID in names
    assert "espeak-ng" in names
    licenses = {item["name"]: item["license"] for item in summary}
    assert licenses[DEFAULT_MODEL_ID] == "Apache-2.0"
    assert str(licenses["espeak-ng"]).startswith("GPL-3.0")
    assert all(item["required"] is True for item in summary)
    assert all(item["size"] for item in summary)
    assert len(WEIGHTS) == len(summary)


def test_the_engine_reports_its_availability_without_importing_torch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import capt_local.model as model

    ready, reason = Wav2Vec2Engine.available()
    assert isinstance(ready, bool)
    assert (reason is None) is ready

    monkeypatch.setattr(model, "_missing_dependencies", lambda: ["torch"])
    ready, reason = Wav2Vec2Engine.available()
    assert ready is False
    assert reason and "torch" in reason

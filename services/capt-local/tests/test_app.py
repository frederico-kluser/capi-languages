"""Tests of the HTTP surface of the offline CAPT service (ROADMAP T6.4)."""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest
from fastapi import FastAPI

from capt_local.app import Readiness, create_app
from capt_local.config import Settings
from capt_local.errors import (
    AssessmentError,
    AudioFormatError,
    G2PUnavailableError,
    ModelUnavailableError,
)
from tests.fakes import FailingAssessor, FakeAssessor, canonical_evidence, tone_wav


def build_app(
    assessor: object | None = None,
    *,
    settings: Settings | None = None,
    readiness: Callable[[object | None], Readiness] | None = None,
) -> FastAPI:
    return create_app(assessor, settings=settings, readiness=readiness)  # type: ignore[arg-type]


def client_for(application: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application), base_url="http://test"
    )


async def test_the_health_reports_the_weights_the_real_path_needs() -> None:
    async with client_for(build_app(FakeAssessor())) as http:
        response = await http.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "capt-local"
    assert body["ready"] is True
    assert body["reason"] is None
    assert body["sample_rate"] == 16_000
    names = [weight["name"] for weight in body["weights"]]
    assert "facebook/wav2vec2-lv-60-espeak-cv-ft" in names
    assert "espeak-ng" in names


async def test_health_reports_why_the_real_path_is_not_ready() -> None:
    application = build_app(
        None,
        readiness=lambda _assessor: Readiness(False, "missing optional wheels: torch"),
    )
    async with client_for(application) as http:
        response = await http.get("/health")
    body = response.json()
    assert body["ready"] is False
    assert body["reason"] and "torch" in body["reason"]


async def test_the_assessment_returns_the_canonical_evidence() -> None:
    assessor = FakeAssessor()
    wav = tone_wav(500)
    async with client_for(build_app(assessor)) as http:
        response = await http.post(
            "/assess",
            files={"audio": ("take.wav", wav, "audio/wav")},
            data={"expected_text": "ship", "utterance_id": "abc"},
        )
    assert response.status_code == 200
    assert response.json()["engine"] == "local"
    assert response.headers["x-capt-local-engine"] == "capt-local"
    assert response.headers["x-capt-local-model"]
    assert assessor.calls == [
        {
            "bytes": len(wav),
            "expected_text": "ship",
            "utterance_id": "abc",
            "mode": "scripted",
        }
    ]


async def test_the_mode_is_forwarded() -> None:
    assessor = FakeAssessor()
    async with client_for(build_app(assessor)) as http:
        response = await http.post(
            "/assess",
            files={"audio": ("take.wav", tone_wav(200), "audio/wav")},
            data={"expected_text": "ship", "mode": "spontaneous"},
        )
    assert response.status_code == 200
    assert assessor.calls[0]["mode"] == "spontaneous"


async def test_every_route_is_mounted() -> None:
    paths = set(build_app(FakeAssessor()).openapi()["paths"])
    assert paths == {"/health", "/assess"}


@pytest.mark.parametrize(
    ("audio", "text", "detail"),
    [
        (None, "ship", "audio is required"),
        (b"", "ship", "audio is empty"),
        (b"audio-bytes", None, "expected_text is required"),
    ],
)
async def test_the_request_contract_rejects_bad_bodies(
    audio: bytes | None, text: str | None, detail: str
) -> None:
    files = {"audio": ("take.wav", audio, "audio/wav")} if audio is not None else None
    data: dict[str, str] = {}
    if text is not None:
        data["expected_text"] = text
    async with client_for(build_app(FakeAssessor())) as http:
        response = await http.post("/assess", files=files, data=data)
    assert response.status_code == 422
    assert detail in response.json()["detail"]


async def test_an_upload_over_the_limit_is_a_413() -> None:
    settings = Settings(max_audio_bytes=16)
    async with client_for(build_app(FakeAssessor(), settings=settings)) as http:
        response = await http.post(
            "/assess",
            files={"audio": ("take.wav", tone_wav(200), "audio/wav")},
            data={"expected_text": "ship"},
        )
    assert response.status_code == 413
    assert "must be at most" in response.json()["detail"]


@pytest.mark.parametrize(
    "error",
    [
        ModelUnavailableError("offline CAPT needs the weights"),
        G2PUnavailableError("espeak-ng is not on PATH"),
    ],
)
async def test_a_missing_optional_dependency_is_a_503(error: Exception) -> None:
    async with client_for(build_app(FailingAssessor(error))) as http:
        response = await http.post(
            "/assess",
            files={"audio": ("take.wav", tone_wav(200), "audio/wav")},
            data={"expected_text": "ship"},
        )
    assert response.status_code == 503
    assert "offline CAPT unavailable" in response.json()["detail"]


@pytest.mark.parametrize(
    "error",
    [AudioFormatError("audio must be mono"), AssessmentError("no phonemes")],
)
async def test_a_bad_audio_or_assessment_is_a_422(error: Exception) -> None:
    async with client_for(build_app(FailingAssessor(error))) as http:
        response = await http.post(
            "/assess",
            files={"audio": ("take.wav", tone_wav(200), "audio/wav")},
            data={"expected_text": "ship"},
        )
    assert response.status_code == 422


async def test_the_service_token_guards_the_assessment_when_configured() -> None:
    settings = Settings(service_token="dev-token")  # noqa: S106 - test fixture
    async with client_for(build_app(FakeAssessor(), settings=settings)) as http:
        rejected = await http.post(
            "/assess",
            files={"audio": ("take.wav", tone_wav(200), "audio/wav")},
            data={"expected_text": "ship"},
        )
        accepted = await http.post(
            "/assess",
            files={"audio": ("take.wav", tone_wav(200), "audio/wav")},
            data={"expected_text": "ship"},
            headers={"X-Service-Token": "dev-token"},
        )
    assert rejected.status_code == 401
    assert accepted.status_code == 200


async def test_the_default_app_imports_without_the_optional_wheels() -> None:
    """``capt_local.app`` builds its default app without importing torch/espeak."""
    module = __import__("capt_local.app", fromlist=["app"])
    assert module.app is not None


def test_the_fixture_is_canonical_evidence() -> None:
    evidence = canonical_evidence()
    assert evidence["engine"] == "local"
    assert evidence["deviations"] == []

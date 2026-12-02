"""The ``/internal`` client: wire contract and typed failures (ROADMAP T3.3, §3.7)."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from tests.fakes import make_context
from voice_engine.backend_client import BackendClient
from voice_engine.errors import (
    BackendAuthError,
    BackendError,
    SessionEnded,
    SessionNotFound,
)
from voice_engine.telemetry import TurnSpans, stt_usage, tts_usage

BASE_URL = "http://backend:8000"
TOKEN = "service-token"  # noqa: S105 - fake


def _client(
    handler: Callable[[httpx.Request], httpx.Response],
    calls: list[httpx.Request] | None = None,
) -> BackendClient:
    def wrapped(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request)
        return handler(request)

    return BackendClient(
        base_url=BASE_URL,
        service_token=TOKEN,
        timeout_s=1.0,
        transport=httpx.MockTransport(wrapped),
    )


def _context_payload() -> dict:
    context = make_context()
    return {
        "session_id": context.session_id,
        "user_id": context.user_id,
        "kind": context.kind,
        "engine": context.engine,
        "mode": context.mode,
        "persona": context.persona,
        "scenario": context.scenario,
        "prefix": context.prefix,
        "prefix_sha256": context.prefix_sha256,
        "tail": context.tail,
        "profile": {
            "mode": "A",
            "llm": {
                "profile": context.profile.llm.profile,
                "provider": context.profile.llm.provider,
                "model": context.profile.llm.model,
            },
            "stt": {
                "profile": context.profile.stt.profile,
                "provider": context.profile.stt.provider,
                "model": context.profile.stt.model,
            },
            "tts": {
                "profile": context.profile.tts.profile,
                "provider": context.profile.tts.provider,
                "model": context.profile.tts.model,
            },
        },
        "flags": {
            "active_profile": "lite",
            "voice_profile": "voice_fast",
            "session_audit_timeout_s": 90,
            "audio_retention_days": 90,
        },
    }


async def test_context_is_fetched_with_the_service_token() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_context_payload())

    client = _client(handler, calls)
    try:
        context = await client.get_context("abc")
    finally:
        await client.aclose()

    assert context.session_id == make_context().session_id
    assert context.profile.llm.profile == "voice_fast"
    assert context.verify_prefix() == context.prefix_sha256
    assert len(calls) == 1
    request = calls[0]
    assert str(request.url) == f"{BASE_URL}/internal/sessions/abc/context"
    assert request.headers["x-service-token"] == TOKEN
    assert request.method == "GET"


async def test_turns_usage_and_end_are_posted_with_the_documented_bodies() -> None:
    calls: list[httpx.Request] = []
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content) if request.content else {})
        return httpx.Response(200, json={"recorded": 1})

    client = _client(handler, calls)
    audio = stt_usage(
        profile="stt_stream", provider="deepgram", model="flux-general-en", audio_ms=1500.0
    )
    characters = tts_usage(
        profile="tts_reference", provider="cartesia", model="sonic-3.6", characters=42
    )
    assert audio is not None and characters is not None
    try:
        await client.post_turns(
            "abc",
            [
                {"turn_index": 0, "speaker": "learner", "text": "hello"},
                {"turn_index": 0, "speaker": "tutor", "text": "hi"},
            ],
        )
        await client.post_usage(
            session_id="abc",
            mode="A",
            records=[audio, characters],
            spans=TurnSpans(stt=120.0, eot=80.0, llm_ttft=300.0, tts_ttfb=90.0),
            turn_index=0,
        )
        await client.end_session("abc")
    finally:
        await client.aclose()

    assert [request.method for request in calls] == ["POST", "POST", "POST"]
    assert str(calls[0].url).endswith("/internal/sessions/abc/turns")
    assert str(calls[1].url).endswith("/internal/usage")
    assert str(calls[2].url).endswith("/internal/sessions/abc/end")

    turns_body = bodies[0]
    assert [turn["speaker"] for turn in turns_body["turns"]] == ["learner", "tutor"]

    usage_body = bodies[1]
    assert usage_body["session_id"] == "abc"
    assert usage_body["mode"] == "A"
    assert usage_body["turn_index"] == 0
    assert usage_body["spans"] == {"stt": 120.0, "eot": 80.0, "llm_ttft": 300.0, "tts_ttfb": 90.0}
    assert {record["unit"] for record in usage_body["records"]} == {
        "audio_seconds",
        "characters",
    }
    assert all("cost_usd" not in record for record in usage_body["records"])


@pytest.mark.parametrize(
    ("status_code", "error"),
    [
        (401, BackendAuthError),
        (404, SessionNotFound),
        (409, SessionEnded),
        (500, BackendError),
        (422, BackendError),
    ],
)
async def test_http_errors_are_typed(status_code: int, error: type[Exception]) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json={"detail": "nope"})

    client = _client(handler)
    try:
        with pytest.raises(error):
            await client.get_context("abc")
    finally:
        await client.aclose()


async def test_network_failures_are_typed() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("dns")

    client = _client(handler)
    try:
        with pytest.raises(BackendError, match="failed"):
            await client.get_context("abc")
    finally:
        await client.aclose()


async def test_a_client_without_base_url_is_refused() -> None:
    with pytest.raises(BackendError, match="EP_BACKEND_INTERNAL_URL"):
        BackendClient(base_url="", service_token=TOKEN)


async def test_the_turn_verbatim_is_read_with_the_learner_speaker() -> None:
    """T5.3 reads the T4.2 evidence back through the same authenticated client."""
    calls: list[httpx.Request] = []
    payload = {
        "utterance_id": "aaaaaaaa-0000-0000-0000-000000000001",
        "turn_index": 2,
        "transcript_verbatim": "um I was thinking",
        "duration_ms": 238_000,
        "words": [{"text": "um", "start": 120.0, "end": 260.0}],
        "metrics": {"wpm": 101.2},
        "verbatim_pending": False,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    client = _client(handler, calls)
    try:
        answer = await client.get_utterance_verbatim("abc", 2)
    finally:
        await client.aclose()

    assert answer["transcript_verbatim"] == "um I was thinking"
    assert len(calls) == 1
    request = calls[0]
    assert request.method == "GET"
    assert request.url.path == "/internal/sessions/abc/utterances/2"
    assert request.url.params["speaker"] == "learner"
    assert request.headers["x-service-token"] == TOKEN

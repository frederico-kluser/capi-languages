"""Tests for the voice-session API and the internal voice-engine contract (T3.3).

Everything is offline: the LiveKit dispatch goes through an
``httpx.MockTransport`` installed on ``app.state.livekit_transport``, the token
is verified locally with the same HMAC the SDK uses, the database is SQLite and
the events live on the in-memory bus.  No provider is contacted and no key is
needed beyond the fake ``LIVEKIT_*`` pair set by the fixtures.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from sqlalchemy import select

#: ``app.ext.tutor.prompting`` (the canonical A.2 renderer, T3.1/T2.4) imports
#: ``llm_router`` at module level; the package lives in the monorepo and is not
#: installed in every venv, exactly as in ``test_tutor.py``.
_REPO_ROOT = Path(__file__).resolve().parents[2]
_ROUTER_PACKAGE = _REPO_ROOT / "packages" / "llm_router"
if str(_ROUTER_PACKAGE) not in sys.path:
    sys.path.insert(0, str(_ROUTER_PACKAGE))

from app.ext.api import INTERNAL_PREFIX, PUBLIC_PREFIX, build_router
from app.ext.api import internal as internal_api
from app.ext.api import sessions as sessions_api
from app.ext.api.deps import CurrentUser, current_user
from app.ext.core import config as ext_config
from app.ext.core.clock import frozen_time
from app.ext.core.settings import get_settings
from app.ext.db.models import ProviderUsage, Utterance, VoiceSession
from app.ext.telemetry import spans as spans_module

FROZEN = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
USER_ID = 7
OTHER_USER_ID = 9
SERVICE_TOKEN = "dev-service-token"
API_KEY = "APItest"
API_SECRET = "s3cret-test"  # noqa: S105 - fake secret used only by the suite
LIVEKIT_URL = "wss://ep-test.livekit.cloud"
AGENT_NAME = "ep-voice-engine"
TTL_S = 900


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #
@pytest.fixture
def livekit_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Minimal, fake ``LIVEKIT_*`` configuration (never a real credential)."""
    monkeypatch.setenv("LIVEKIT_URL", LIVEKIT_URL)
    monkeypatch.setenv("LIVEKIT_API_KEY", API_KEY)
    monkeypatch.setenv("LIVEKIT_API_SECRET", API_SECRET)
    monkeypatch.setenv("LIVEKIT_AGENT_NAME", AGENT_NAME)
    monkeypatch.setenv("LIVEKIT_TOKEN_TTL_S", str(TTL_S))
    monkeypatch.setenv("EP_LEARNER_GOAL", "C1 for work meetings")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def patched_scope(session, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point both routers at the test session (no global engine, no file)."""

    @asynccontextmanager
    async def scope() -> AsyncIterator[Any]:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        await session.commit()

    monkeypatch.setattr(sessions_api, "session_scope", scope)
    monkeypatch.setattr(internal_api, "session_scope", scope)


def _app(transport: httpx.AsyncBaseTransport | None = None, *, user_id: int = USER_ID) -> FastAPI:
    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("sessions",)))
    application.include_router(build_router(INTERNAL_PREFIX, ("internal",)))
    application.dependency_overrides[current_user] = lambda: CurrentUser(id=user_id)
    application.state.livekit_transport = transport
    return application


def _client(application: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url="http://test")


def _service_headers() -> dict[str, str]:
    return {"X-Service-Token": SERVICE_TOKEN}


def _dispatch_ok(calls: list[httpx.Request] | None = None) -> httpx.MockTransport:
    """Fake LiveKit dispatch that records the request and answers like Twirp."""

    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request)
        return httpx.Response(200, json={"id": "AD_1", "room": "ep", "agentName": AGENT_NAME})

    return httpx.MockTransport(handler)


async def _new_session(
    session,
    *,
    user_id: int = USER_ID,
    kind: str = "conversation",
    engine: str = "cascade",
    persona: str | None = "sceptical_director",
    scenario: str | None = "prag_refuse_01",
) -> VoiceSession:
    row = VoiceSession(
        user_id=user_id,
        kind=kind,
        engine=engine,
        persona=persona,
        scenario=scenario,
        started_at=FROZEN,
    )
    session.add(row)
    # Commit: a request that answers 4xx rolls its own scope back, and the row
    # has to survive that (the test session is shared with the router).
    await session.commit()
    return row


# --------------------------------------------------------------------------- #
# Token: the LiveKit AccessToken spec, signed locally (no SDK, no network)
# --------------------------------------------------------------------------- #
def _decode_segment(segment: str) -> dict[str, Any]:
    raw = base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
    return json.loads(raw)


def test_access_token_matches_the_livekit_spec() -> None:
    token = sessions_api.mint_access_token(
        api_key=API_KEY,
        api_secret=API_SECRET,
        identity="user-7",
        room="ep-abc",
        name="Learner 7",
        ttl_s=600,
        now=FROZEN,
    )
    header_segment, claims_segment, signature = token.split(".")
    assert _decode_segment(header_segment) == {"alg": "HS256", "typ": "JWT"}

    claims = _decode_segment(claims_segment)
    assert claims["iss"] == API_KEY
    assert claims["sub"] == "user-7"
    assert claims["jti"] == "user-7"
    assert claims["name"] == "Learner 7"
    assert claims["kind"] == "standard"
    assert claims["exp"] == int(FROZEN.timestamp()) + 600
    assert claims["nbf"] == int(FROZEN.timestamp())
    video = claims["video"]
    assert video["room"] == "ep-abc"
    assert video["roomJoin"] is True
    assert video["canPublish"] is True
    assert video["canSubscribe"] is True
    assert video["canPublishData"] is True
    assert video["canPublishSources"] == ["microphone"]
    assert video["hidden"] is False

    # The third segment is exactly HMAC-SHA256(header.claims, secret): the SDK
    # verifies with this, so a token that passes proves the wire format.
    expected = hmac.new(
        API_SECRET.encode(), f"{header_segment}.{claims_segment}".encode(), hashlib.sha256
    ).digest()
    assert hmac.compare_digest(expected, base64.urlsafe_b64decode(signature + "=="))
    assert sessions_api.verify_access_token(token, API_SECRET) == claims


def test_verified_token_rejects_the_wrong_secret_and_tampering() -> None:
    token = sessions_api.mint_access_token(
        api_key=API_KEY, api_secret=API_SECRET, identity="user-7", room="ep-abc", now=FROZEN
    )
    with pytest.raises(sessions_api.LiveKitTokenError, match="signature"):
        sessions_api.verify_access_token(token, "another-secret")

    header, claims, signature = token.split(".")
    forged = dict(_decode_segment(claims), sub="user-99")
    forged_segment = sessions_api._b64url(json.dumps(forged).encode())
    with pytest.raises(sessions_api.LiveKitTokenError, match="signature"):
        sessions_api.verify_access_token(f"{header}.{forged_segment}.{signature}", API_SECRET)

    with pytest.raises(sessions_api.LiveKitTokenError, match="three"):
        sessions_api.verify_access_token("not-a-token", API_SECRET)


def test_server_token_carries_room_admin_and_no_identity() -> None:
    token = sessions_api.mint_access_token(
        api_key=API_KEY,
        api_secret=API_SECRET,
        room="ep-abc",
        grants={"roomAdmin": True},
        ttl_s=60,
        now=FROZEN,
    )
    claims = sessions_api.verify_access_token(token, API_SECRET)
    assert "sub" not in claims and "jti" not in claims and "kind" not in claims
    assert claims["video"] == {"roomAdmin": True, "room": "ep-abc"}
    assert claims["exp"] == int(FROZEN.timestamp()) + 60


def test_token_needs_the_api_key_and_secret() -> None:
    with pytest.raises(sessions_api.LiveKitTokenError, match="LIVEKIT_API_KEY"):
        sessions_api.mint_access_token(api_key="", api_secret=API_SECRET, identity="u", room="r")


def test_livekit_http_url_translates_the_websocket_url() -> None:
    assert sessions_api.livekit_http_url("wss://x.livekit.cloud") == "https://x.livekit.cloud"
    assert sessions_api.livekit_http_url("ws://localhost:7880/") == "http://localhost:7880"
    assert sessions_api.livekit_http_url("https://y.example") == "https://y.example"
    with pytest.raises(sessions_api.LiveKitDispatchError, match="LIVEKIT_URL"):
        sessions_api.livekit_http_url("grpc://nope")


def test_room_and_identity_are_derived_from_the_session() -> None:
    session_id = uuid.UUID("11111111-2222-3333-4444-555555555555")
    assert sessions_api.room_name(session_id) == f"ep-{session_id}"
    assert sessions_api.participant_identity(USER_ID) == "user-7"


# --------------------------------------------------------------------------- #
# POST /api/ext/sessions — session row, token, dispatch
# --------------------------------------------------------------------------- #
async def test_create_session_returns_a_room_token_and_dispatches_the_worker(
    livekit_env: None, patched_scope: None, session
) -> None:
    calls: list[httpx.Request] = []
    application = _app(_dispatch_ok(calls))

    with frozen_time(FROZEN):
        async with _client(application) as client:
            response = await client.post(
                "/api/ext/sessions",
                json={
                    "kind": "roleplay",
                    "engine": "cascade",
                    "persona": "sceptical_director",
                    "scenario": "prag_refuse_01",
                },
            )

    assert response.status_code == 201, response.text
    payload = response.json()
    session_id = uuid.UUID(payload["session_id"])
    assert payload["room"] == f"ep-{session_id}"
    assert payload["identity"] == "user-7"
    assert payload["livekit_url"] == LIVEKIT_URL
    assert payload["kind"] == "roleplay"
    assert payload["persona"] == "sceptical_director"
    assert payload["dispatched"] is True
    assert payload["dispatch_id"] == "AD_1"
    assert datetime.fromisoformat(payload["expires_at"]) == FROZEN + timedelta(seconds=TTL_S)

    claims = sessions_api.verify_access_token(payload["token"], API_SECRET)
    assert claims["iss"] == API_KEY
    assert claims["sub"] == "user-7"
    assert claims["video"]["room"] == f"ep-{session_id}"
    assert claims["video"]["roomJoin"] is True
    assert claims["exp"] - claims["nbf"] == TTL_S

    row = await session.get(VoiceSession, session_id)
    assert row is not None
    assert (row.user_id, row.kind, row.engine) == (USER_ID, "roleplay", "cascade")
    assert (row.persona, row.scenario) == ("sceptical_director", "prag_refuse_01")
    assert row.ended_at is None
    assert row.started_at.replace(tzinfo=UTC) == FROZEN

    # The dispatch is a Twirp POST with the room, the agent name and the
    # session id in the job metadata, authorised by a room-admin server token.
    assert len(calls) == 1
    request = calls[0]
    assert str(request.url) == (
        f"https://ep-test.livekit.cloud{sessions_api.DISPATCH_PATH}"
    )
    assert request.method == "POST"
    server_token = request.headers["authorization"].removeprefix("Bearer ")
    server_claims = sessions_api.verify_access_token(server_token, API_SECRET)
    assert server_claims["video"] == {"roomAdmin": True, "room": f"ep-{session_id}"}
    body = json.loads(request.content)
    assert body["room"] == f"ep-{session_id}"
    assert body["agent_name"] == AGENT_NAME
    assert json.loads(body["metadata"]) == {
        "session_id": str(session_id),
        "engine": "cascade",
        "kind": "roleplay",
    }


async def test_create_session_without_livekit_is_a_503_and_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, patched_scope: None, session
) -> None:
    for name in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("EP_ACTIVE_PROFILE", "elite")
    get_settings.cache_clear()
    try:
        async with _client(_app()) as client:
            response = await client.post("/api/ext/sessions", json={})
    finally:
        get_settings.cache_clear()

    assert response.status_code == 503
    assert "LIVEKIT_URL" in response.json()["detail"]
    assert (await session.execute(select(VoiceSession))).scalars().all() == []


async def test_create_session_rejects_unknown_persona_and_scenario(
    livekit_env: None, patched_scope: None
) -> None:
    async with _client(_app(_dispatch_ok())) as client:
        bad_persona = await client.post(
            "/api/ext/sessions", json={"persona": "not_a_persona"}
        )
        bad_scenario = await client.post(
            "/api/ext/sessions", json={"scenario": "prag_does_not_exist"}
        )
        bad_kind = await client.post("/api/ext/sessions", json={"kind": "podcast"})
    assert bad_persona.status_code == 422
    assert "content/personas.yaml" in bad_persona.json()["detail"]
    assert bad_scenario.status_code == 422
    assert "pragmatics.yaml" in bad_scenario.json()["detail"]
    assert bad_kind.status_code == 422


async def test_create_session_accepts_every_known_persona(
    livekit_env: None, patched_scope: None
) -> None:
    personas = ext_config.read_yaml("content/personas.yaml")["personas"]
    assert len(personas) >= 6
    async with _client(_app(_dispatch_ok())) as client:
        for persona in personas[:3]:
            response = await client.post(
                "/api/ext/sessions", json={"persona": persona["id"]}
            )
            assert response.status_code == 201, response.text
            assert response.json()["persona"] == persona["id"]


async def test_dispatch_failure_is_a_502_and_leaves_no_session(
    livekit_env: None, patched_scope: None, session
) -> None:
    def refuse(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"code": "unavailable", "msg": "no capacity"})

    async with _client(_app(httpx.MockTransport(refuse))) as client:
        response = await client.post("/api/ext/sessions", json={})

    assert response.status_code == 502
    assert "503" in response.json()["detail"]
    assert "no capacity" in response.json()["detail"]
    assert (await session.execute(select(VoiceSession))).scalars().all() == []


async def test_dispatch_failure_by_network_is_also_502(
    livekit_env: None, patched_scope: None
) -> None:
    def boom(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("dns")

    async with _client(_app(httpx.MockTransport(boom))) as client:
        response = await client.post("/api/ext/sessions", json={})
    assert response.status_code == 502
    assert "could not reach LiveKit" in response.json()["detail"]


async def test_explicit_dispatch_can_be_disabled(
    livekit_env: None, patched_scope: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LIVEKIT_AGENT_NAME", "")
    get_settings.cache_clear()
    try:

        def unexpected(_request: httpx.Request) -> httpx.Response:  # pragma: no cover
            raise AssertionError("no dispatch should be attempted")

        async with _client(_app(httpx.MockTransport(unexpected))) as client:
            response = await client.post("/api/ext/sessions", json={})
    finally:
        get_settings.cache_clear()

    assert response.status_code == 201
    payload = response.json()
    assert payload["dispatched"] is False
    assert payload["dispatch_id"] is None
    assert "dispatch rule" in payload["dispatch_note"]


# --------------------------------------------------------------------------- #
# POST /api/ext/sessions/{id}/end — lifecycle and session.ended
# --------------------------------------------------------------------------- #
async def test_end_session_stamps_ended_at_and_emits_session_ended(
    patched_scope: None, session, bus
) -> None:
    row = await _new_session(session)
    queue = bus.subscribe("session.ended")

    async with _client(_app()) as client:
        first = await client.post(f"/api/ext/sessions/{row.id}/end")
        second = await client.post(f"/api/ext/sessions/{row.id}/end")

    assert first.status_code == 200
    payload = first.json()
    assert payload["already_ended"] is False
    assert payload["turns"] == 0
    ended_at = datetime.fromisoformat(payload["ended_at"])
    assert second.status_code == 200
    assert second.json()["already_ended"] is True
    assert datetime.fromisoformat(second.json()["ended_at"]) == ended_at

    await session.refresh(row)
    assert row.ended_at is not None

    envelope = queue.get_nowait()
    assert envelope.event == "session.ended"
    assert envelope.key == str(row.id)
    assert envelope.payload == {"session_id": str(row.id), "kind": row.kind}
    assert queue.empty(), "the bus deduplicates the retried end"


async def test_end_session_of_another_user_is_not_found(patched_scope: None, session) -> None:
    row = await _new_session(session, user_id=OTHER_USER_ID)
    async with _client(_app(user_id=USER_ID)) as client:
        response = await client.post(f"/api/ext/sessions/{row.id}/end")
    assert response.status_code == 404
    await session.refresh(row)
    assert row.ended_at is None


async def test_end_unknown_session_is_404(patched_scope: None) -> None:
    async with _client(_app()) as client:
        response = await client.post(f"/api/ext/sessions/{uuid.uuid4()}/end")
    assert response.status_code == 404


# --------------------------------------------------------------------------- #
# GET /internal/sessions/{id}/context — prefix (stable) + tail (dynamic)
# --------------------------------------------------------------------------- #
async def test_context_returns_prefix_tail_profile_and_flags(
    livekit_env: None, patched_scope: None, session
) -> None:
    row = await _new_session(
        session, kind="roleplay", persona="busy_client", scenario="prag_refuse_01"
    )
    with frozen_time(FROZEN):
        async with _client(_app()) as client:
            response = await client.get(
                f"/internal/sessions/{row.id}/context", headers=_service_headers()
            )

    assert response.status_code == 200, response.text
    payload = response.json()
    prefix_file = ext_config.read_prompt("tutor_core.txt")
    assert payload["prefix"] == prefix_file
    assert payload["prefix_sha256"] == hashlib.sha256(prefix_file.encode()).hexdigest()
    assert payload["mode"] == "A"
    assert payload["kind"] == "roleplay"
    assert payload["persona"] == "busy_client"
    assert payload["scenario"] == "prag_refuse_01"

    tail = payload["tail"]
    assert "{{" not in tail and "}}" not in tail
    # Rendered by the canonical engine of app.ext.tutor.prompting (T3.1/T2.4):
    # date_utc is a full UTC instant and the engine token is the engine name.
    assert f"date_utc: {FROZEN.isoformat().replace('+00:00', 'Z')}" in tail
    assert "engine: cascade" in tail
    assert "persona: busy_client" in tail
    assert "scenario: prag_refuse_01" in tail
    assert "learner_goal: C1 for work meetings" in tail
    assert "session_type: roleplay" in tail
    assert "attempt: 1" in tail and "clues_given: 0" in tail
    assert "[HIDDEN_TARGETS]" in tail and "- none" in tail
    assert tail.rstrip().endswith("none")
    assert "[ACOUSTIC_EVIDENCE]" in tail
    # Persona and scenario travel in the tail, never in the prefix.
    assert "[PERSONA]" in tail and "name: Busy client" in tail
    assert "[SCENARIO]" in tail and "id: prag_refuse_01" in tail

    profile = payload["profile"]
    providers = ext_config.providers()["profiles"]
    assert profile["mode"] == "A"
    assert profile["llm"] == {
        "profile": "voice_nuance",
        "provider": providers["voice_nuance"]["provider"],
        "model": providers["voice_nuance"]["model"],
    }
    assert profile["stt"]["model"] == providers["stt_stream"]["model"]
    assert profile["tts"]["model"] == providers["tts_reference"]["model"]

    flags = payload["flags"]
    assert flags["active_profile"] == "elite"
    assert flags["voice_profile"] == "voice_nuance"
    assert flags["realtime"] is True
    assert flags["capt_primary"] is False, "CAPT is disabled by §3.6 (provider: none)"
    assert flags["session_audit_timeout_s"] == 90
    assert flags["audio_retention_days"] == 90


async def test_prefix_hash_does_not_change_between_sessions_or_kinds(
    livekit_env: None, patched_scope: None, session
) -> None:
    first = await _new_session(session, persona="sceptical_director", kind="conversation")
    second = await _new_session(
        session, persona="procurement_lead", scenario="prag_negotiate_01", kind="roleplay"
    )
    async with _client(_app()) as client:
        a = (
            await client.get(
                f"/internal/sessions/{first.id}/context", headers=_service_headers()
            )
        ).json()
        b = (
            await client.get(
                f"/internal/sessions/{second.id}/context", headers=_service_headers()
            )
        ).json()

    assert a["prefix_sha256"] == b["prefix_sha256"]
    assert a["prefix"] == b["prefix"]
    assert a["tail"] != b["tail"], "the tail is what varies per session"
    assert "persona: sceptical_director" not in b["tail"]
    # The prefix never carries session data: it is the canonical file byte for
    # byte, and the session blocks only exist in the tail (Appendix A.2).
    assert a["prefix"] == ext_config.read_prompt("tutor_core.txt")
    assert "sceptical_director" not in a["prefix"]
    assert a["tail"].index("[SESSION_CONTEXT]") < a["tail"].index("[ACOUSTIC_EVIDENCE]")


async def test_context_of_a_realtime_session_selects_mode_b(
    livekit_env: None, patched_scope: None, session
) -> None:
    row = await _new_session(session, engine="realtime")
    async with _client(_app()) as client:
        response = await client.get(
            f"/internal/sessions/{row.id}/context", headers=_service_headers()
        )
    payload = response.json()
    providers = ext_config.providers()["profiles"]
    assert payload["mode"] == "B"
    assert payload["profile"]["mode"] == "B"
    assert payload["profile"]["llm"]["profile"] == "realtime"
    assert payload["profile"]["llm"]["model"] == providers["realtime"]["model"]
    assert payload["profile"]["stt"] is None
    assert payload["profile"]["tts"] is None
    assert "engine: realtime" in payload["tail"]


async def test_context_of_an_unknown_session_is_404(patched_scope: None) -> None:
    async with _client(_app()) as client:
        response = await client.get(
            f"/internal/sessions/{uuid.uuid4()}/context", headers=_service_headers()
        )
    assert response.status_code == 404


async def test_context_renders_hidden_targets_and_acoustic_evidence(
    livekit_env: None, patched_scope: None, session
) -> None:
    row = await _new_session(session)
    hidden = [
        internal_api.HiddenTarget(
            target_sentence="I'm not going to be able to hit Friday.",
            taxonomy="pragmatic_hedging",
            pattern_key="over_indirect_refusal",
        ),
        internal_api.HiddenTarget(target_sentence="Would Wednesday work for you?"),
    ]
    built = internal_api.build_session_context(
        row,
        hidden_targets=hidden,
        acoustic_evidence='{"word": "ship", "score": 58}',
        now=FROZEN,
    )
    assert "- I'm not going to be able to hit Friday. (pattern: pragmatic_hedging/" in built.tail
    # A target without a coordinate renders as none/none: inventing one would
    # point the insight at the wrong ep.error_nodes row (T4.5 sends a real pair).
    assert "- Would Wednesday work for you? (pattern: none/none)" in built.tail
    assert '{"word": "ship", "score": 58}' in built.tail
    assert built.hidden_targets == hidden
    assert built.acoustic_evidence == '{"word": "ship", "score": 58}'


def test_tail_rendering_fails_loudly_on_an_unknown_placeholder() -> None:
    template = ext_config.read_prompt("tutor_tail.txt") + "\n[dynamic]\n{{new_block}}\n"
    with pytest.raises(internal_api.ContextAssemblyError, match="unrenderable placeholder"):
        internal_api.render_tail(template=template)

    # An unknown session kind is refused before any template work.
    with pytest.raises(Exception, match="unknown session type"):
        internal_api.render_tail(kind="podcast")


def test_tail_rendering_keeps_the_file_ending() -> None:
    template = ext_config.read_prompt("tutor_tail.txt")
    assert template.endswith("\n")
    rendered = internal_api.render_tail(
        template=template,
        kind="conversation",
        engine="cascade",
        persona_id="sceptical_director",
        scenario_id="prag_refuse_01",
        goal="C1 for work meetings",
        now=FROZEN,
    )
    assert rendered.endswith("\n")
    assert rendered.count("[HIDDEN_TARGETS]") == 1
    assert "{{" not in rendered
    assert "session_type: conversation" in rendered


def test_tail_renders_the_pending_t2_4_token_names() -> None:
    """Both spellings of A.2 render, so a partial merge never breaks the worker."""
    proposed = (
        "[SESSION_CONTEXT]\n"
        "persona: {{persona}} | scenario: {{scenario}}\n"
        "session_type: {{session_type}} | attempt: {{attempt}} | clues_given: {{clues_given}}\n"
        "\n[HIDDEN_TARGETS]\n"
        "- {{target_sentence_or_structure}} (pattern: {{taxonomy}}/{{pattern_key}})\n"
        "- ...\n"
        "\n[ACOUSTIC_EVIDENCE]\n"
        "{{acoustic_evidence_json_or_none}}\n"
    )
    rendered = internal_api.render_tail(
        template=proposed,
        kind="roleplay",
        engine="cascade",
        persona_id="sceptical_director",
        scenario_id="prag_refuse_01",
        goal="C1",
        now=FROZEN,
        hidden_targets=[internal_api.HiddenTarget(target_sentence="Ship it on Friday.")],
        acoustic_evidence="none",
    )
    assert "{{" not in rendered
    assert "session_type: roleplay" in rendered
    assert "attempt: 1 | clues_given: 0" in rendered
    assert "- Ship it on Friday. (pattern: none/none)" in rendered
    assert "- ..." not in rendered
    assert rendered.rstrip().endswith("none")


# --------------------------------------------------------------------------- #
# POST /internal/sessions/{id}/turns — display + telemetry, never evidence
# --------------------------------------------------------------------------- #
async def test_turns_are_persisted_as_stream_transcript_only(
    patched_scope: None, session
) -> None:
    row = await _new_session(session)
    spans_module.reset_span_ring()
    body = {
        "turns": [
            {
                "turn_index": 0,
                "speaker": "learner",
                "text": "is very important to align",
                "duration_ms": 2100,
                "timings": {
                    "stt": 120.0,
                    "eot": 45.0,
                    "llm_ttft": 340.0,
                    "tts_ttfb": 110.0,
                },
            },
            {
                "turn_index": 0,
                "speaker": "tutor",
                "text": "Which part is important?",
                "duration_ms": 1800,
            },
        ]
    }
    async with _client(_app()) as client:
        response = await client.post(
            f"/internal/sessions/{row.id}/turns", json=body, headers=_service_headers()
        )

    assert response.status_code == 200, response.text
    created = response.json()["turns"]
    assert [item["speaker"] for item in created] == ["learner", "tutor"]
    assert all(item["created"] for item in created)

    rows = (
        (await session.execute(select(Utterance).order_by(Utterance.speaker)))
        .scalars()
        .all()
    )
    assert len(rows) == 2
    learner = next(item for item in rows if item.speaker == "learner")
    assert learner.transcript_stream == "is very important to align"
    assert learner.transcript_verbatim is None, "the dialogue STT is never evidence"
    assert learner.words_json is None and learner.azure_capt_json is None
    assert learner.duration_ms == 2100
    assert learner.user_id == USER_ID
    assert learner.created_at is not None

    # The timings became T2.3 spans of mode A, ready for the §R4.1 p50/p95.
    recorded = spans_module.get_span_ring().spans()
    assert {span.kind for span in recorded} == {"stt", "eot", "llm_ttft", "tts_ttfb"}
    assert {span.mode for span in recorded} == {"A"}
    assert {span.turn_index for span in recorded} == {0}
    assert {span.session_id for span in recorded} == {str(row.id)}


async def test_turns_are_idempotent_per_turn_index_and_speaker(
    patched_scope: None, session
) -> None:
    row = await _new_session(session)
    body = {"turns": [{"turn_index": 3, "speaker": "learner", "text": "hello"}]}
    async with _client(_app()) as client:
        first = await client.post(
            f"/internal/sessions/{row.id}/turns", json=body, headers=_service_headers()
        )
        second = await client.post(
            f"/internal/sessions/{row.id}/turns",
            json={"turns": [{"turn_index": 3, "speaker": "learner", "text": "hello again"}]},
            headers=_service_headers(),
        )

    assert first.json()["turns"][0]["created"] is True
    assert second.json()["turns"][0]["created"] is False
    assert second.json()["turns"][0]["utterance_id"] == first.json()["turns"][0]["utterance_id"]
    rows = (await session.execute(select(Utterance))).scalars().all()
    assert len(rows) == 1
    assert rows[0].transcript_stream == "hello", "a retry never rewrites the first text"


async def test_turns_after_the_end_are_rejected(patched_scope: None, session, bus) -> None:
    row = await _new_session(session)
    async with _client(_app()) as client:
        await client.post(f"/api/ext/sessions/{row.id}/end")
        response = await client.post(
            f"/internal/sessions/{row.id}/turns",
            json={"turns": [{"turn_index": 0, "speaker": "learner", "text": "late"}]},
            headers=_service_headers(),
        )
    assert response.status_code == 409
    assert "already ended" in response.json()["detail"]


async def test_turns_validation_and_unknown_session(patched_scope: None) -> None:
    async with _client(_app()) as client:
        missing = await client.post(
            f"/internal/sessions/{uuid.uuid4()}/turns",
            json={"turns": [{"turn_index": 0, "speaker": "learner", "text": "x"}]},
            headers=_service_headers(),
        )
        empty = await client.post(
            f"/internal/sessions/{uuid.uuid4()}/turns",
            json={"turns": []},
            headers=_service_headers(),
        )
        bad_speaker = await client.post(
            f"/internal/sessions/{uuid.uuid4()}/turns",
            json={"turns": [{"turn_index": 0, "speaker": "robot", "text": "x"}]},
            headers=_service_headers(),
        )
        too_many = await client.post(
            f"/internal/sessions/{uuid.uuid4()}/turns",
            json={"turns": [{"turn_index": i, "speaker": "learner"} for i in range(9)]},
            headers=_service_headers(),
        )
    assert missing.status_code == 404
    assert empty.status_code == 422
    assert bad_speaker.status_code == 422
    assert too_many.status_code == 422


async def test_internal_end_is_idempotent_and_emits_the_event(
    patched_scope: None, session, bus
) -> None:
    row = await _new_session(session)
    await session.commit()
    queue = bus.subscribe("session.ended")
    async with _client(_app()) as client:
        first = await client.post(
            f"/internal/sessions/{row.id}/end", headers=_service_headers()
        )
        second = await client.post(
            f"/internal/sessions/{row.id}/end", headers=_service_headers()
        )
    assert first.status_code == 200
    assert first.json()["already_ended"] is False
    assert second.json()["already_ended"] is True
    assert queue.get_nowait().payload["session_id"] == str(row.id)
    assert queue.empty()


# --------------------------------------------------------------------------- #
# POST /internal/usage — worker telemetry through T2.3
# --------------------------------------------------------------------------- #
async def test_usage_prices_the_records_from_providers_yaml(
    patched_scope: None, session
) -> None:
    voice = await _new_session(session)
    spans_module.reset_span_ring()
    body = {
        "session_id": str(voice.id),
        "mode": "A",
        "turn_index": 4,
        "records": [
            {
                "provider": "deepgram",
                "model": ext_config.profile("stt_stream")["model"],
                "profile": "stt_stream",
                "unit": "audio_seconds",
                "qty": 12.5,
                "latency_ms": 90,
                "meta": {"stream": True},
            },
            {
                "provider": "cartesia",
                "model": ext_config.profile("tts_reference")["model"],
                "profile": "tts_reference",
                "unit": "characters",
                "qty": 120,
            },
        ],
        "spans": {"stt": 120.0, "llm_ttft": 340.0, "tts_ttfb": 110.0},
    }
    async with _client(_app()) as client:
        response = await client.post(
            "/internal/usage", json=body, headers=_service_headers()
        )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["recorded"] == 2
    assert payload["span_count"] == 3
    assert payload["cost_usd"] > 0

    rows = (await session.execute(select(ProviderUsage))).scalars().all()
    assert len(rows) == 2
    by_unit = {row.unit: row for row in rows}
    assert set(by_unit) == {"audio_seconds", "characters"}
    assert float(by_unit["audio_seconds"].cost_usd) == pytest.approx(
        12.5 / 60 * ext_config.profile("stt_stream")["cost_usd_per_min"], abs=1e-6
    )
    assert float(by_unit["characters"].cost_usd) == pytest.approx(
        120 / 1_000_000 * max(ext_config.profile("tts_reference")["cost_usd_per_1m_chars"]),
        abs=1e-6,
    )
    assert {item.session_id for item in rows} == {voice.id}
    assert by_unit["audio_seconds"].latency_ms == 90
    assert by_unit["audio_seconds"].meta == {"stream": True}

    recorded = spans_module.get_span_ring().spans()
    assert {span.kind for span in recorded} == {"stt", "llm_ttft", "tts_ttfb"}
    assert {span.turn_index for span in recorded} == {4}


async def test_usage_accepts_an_explicit_cost(patched_scope: None, session) -> None:
    async with _client(_app()) as client:
        response = await client.post(
            "/internal/usage",
            json={
                "records": [
                    {
                        "provider": "openrouter",
                        "model": "some/model",
                        "unit": "tokens_in",
                        "qty": 1000,
                        "cost_usd": 0.00025,
                    }
                ]
            },
            headers=_service_headers(),
        )
    assert response.status_code == 200
    assert response.json()["cost_usd"] == pytest.approx(0.00025)
    rows = (await session.execute(select(ProviderUsage))).scalars().all()
    assert float(rows[0].cost_usd) == pytest.approx(0.00025)


async def test_usage_rejects_what_t2_3_rejects(patched_scope: None) -> None:
    async with _client(_app()) as client:
        unknown_span = await client.post(
            "/internal/usage",
            json={"spans": {"stt": 1.0, "nope": 2.0}},
            headers=_service_headers(),
        )
        negative_span = await client.post(
            "/internal/usage", json={"spans": {"stt": -1.0}}, headers=_service_headers()
        )
        unknown_unit = await client.post(
            "/internal/usage",
            json={
                "records": [
                    {
                        "provider": "deepgram",
                        "model": "flux-general-en",
                        "unit": "minutes",
                        "qty": 1,
                        "cost_usd": 0.01,
                    }
                ]
            },
            headers=_service_headers(),
        )
        no_profile_no_cost = await client.post(
            "/internal/usage",
            json={
                "records": [
                    {
                        "provider": "deepgram",
                        "model": "flux-general-en",
                        "unit": "audio_seconds",
                        "qty": 1,
                    }
                ]
            },
            headers=_service_headers(),
        )
        content_in_meta = await client.post(
            "/internal/usage",
            json={
                "records": [
                    {
                        "provider": "deepgram",
                        "model": "flux-general-en",
                        "unit": "audio_seconds",
                        "qty": 1,
                        "cost_usd": 0.01,
                        "meta": {"transcript": "hello"},
                    }
                ]
            },
            headers=_service_headers(),
        )
        unknown_session = await client.post(
            "/internal/usage",
            json={"session_id": str(uuid.uuid4())},
            headers=_service_headers(),
        )

    assert unknown_span.status_code == 422
    assert "unknown span kinds" in unknown_span.json()["detail"]
    assert negative_span.status_code == 422
    assert unknown_unit.status_code == 422
    assert "unknown unit" in unknown_unit.json()["detail"]
    assert no_profile_no_cost.status_code == 422
    assert "cost_usd is required" in no_profile_no_cost.json()["detail"]
    assert content_in_meta.status_code == 422
    assert "audio or transcript" in content_in_meta.json()["detail"]
    assert unknown_session.status_code == 404


# --------------------------------------------------------------------------- #
# Service-token guard on every internal route (ROADMAP §3.7)
# --------------------------------------------------------------------------- #
async def test_every_internal_route_requires_the_service_token(
    patched_scope: None, session
) -> None:
    row = await _new_session(session)
    calls = [
        ("GET", f"/internal/sessions/{row.id}/context", None),
        (
            "POST",
            f"/internal/sessions/{row.id}/turns",
            {"turns": [{"turn_index": 0, "speaker": "learner", "text": "x"}]},
        ),
        ("POST", f"/internal/sessions/{row.id}/end", None),
        ("POST", "/internal/usage", {"records": []}),
    ]
    async with _client(_app()) as client:
        for method, path, body in calls:
            unauthenticated = await client.request(method, path, json=body)
            assert unauthenticated.status_code == 401, path
            assert unauthenticated.json()["detail"] == "invalid service token"
            wrong = await client.request(
                method, path, json=body, headers={"X-Service-Token": "nope"}
            )
            assert wrong.status_code == 401, path
            authorised = await client.request(
                method, path, json=body, headers=_service_headers()
            )
            assert authorised.status_code != 401, path


async def test_internal_health_needs_the_token_too(patched_scope: None) -> None:
    async with _client(_app()) as client:
        guarded = await client.get("/internal/health")
        ok = await client.get("/internal/health", headers=_service_headers())
    assert guarded.status_code == 401
    assert ok.status_code == 200
    assert ok.json() == {"status": "ok"}


# --------------------------------------------------------------------------- #
# Configuration seams
# --------------------------------------------------------------------------- #
def test_token_ttl_and_agent_name_read_the_environment() -> None:
    assert sessions_api.livekit_token_ttl_s() == 3600
    assert sessions_api.agent_name() == "ep-voice-engine"


def test_known_content_ids_come_from_the_yaml_files() -> None:
    personas = sessions_api.known_personas()
    scenarios = sessions_api.known_scenarios()
    assert "sceptical_director" in personas
    assert "prag_refuse_01" in scenarios
    assert len(scenarios) >= 20
    sessions_api.validate_selection("sceptical_director", "prag_refuse_01")
    sessions_api.validate_selection(None, None)
    with pytest.raises(HTTPException, match="unknown persona"):
        sessions_api.validate_selection("ghost", None)


# --------------------------------------------------------------------------- #
# Mode B (Realtime, T4.1): the Realtime transcript is display-only
# --------------------------------------------------------------------------- #
async def test_mode_b_turns_are_dialogue_text_and_never_verbatim(
    patched_scope: None, session
) -> None:
    """The worker's Mode B transcript must not become the evidence of T4.2.

    ``POST /internal/sessions/{id}/turns`` is the only way a voice worker writes
    a turn, and it writes ``transcript_stream`` only: the Realtime transcript is
    display.  The verbatim pass (``transcript_verbatim``, ``words_json``) and the
    CAPT payload belong to the parallel audit trail, never to the conversation
    transcript (ROADMAP T4.1 acceptance, K2 §2.3).
    """
    row = await _new_session(session, engine="realtime")
    spans_module.reset_span_ring()
    body = {
        "turns": [
            {
                "turn_index": 0,
                "speaker": "learner",
                "text": "I want to discuss the deadline",
                "duration_ms": 840,
                "barge_in": False,
                "timings": {"eot": 240.0, "llm_ttft": 310.0},
            },
            {
                "turn_index": 0,
                "speaker": "tutor",
                "text": "Which number matters most?",
                "duration_ms": 1600,
            },
        ]
    }
    async with _client(_app()) as client:
        response = await client.post(
            f"/internal/sessions/{row.id}/turns", json=body, headers=_service_headers()
        )

    assert response.status_code == 200, response.text
    rows = (
        (await session.execute(select(Utterance).order_by(Utterance.speaker)))
        .scalars()
        .all()
    )
    assert len(rows) == 2
    learner = next(item for item in rows if item.speaker == "learner")
    assert learner.transcript_stream == "I want to discuss the deadline"
    # "A transcrição do Realtime serve só para exibição; não é evidência" (T4.1).
    assert learner.transcript_verbatim is None
    assert learner.words_json is None and learner.azure_capt_json is None

    # The two spans Mode B really measures are recorded under mode B.
    recorded = spans_module.get_span_ring().spans()
    assert {span.kind for span in recorded} == {"eot", "llm_ttft"}
    assert {span.mode for span in recorded} == {"B"}
    assert {span.turn_index for span in recorded} == {0}

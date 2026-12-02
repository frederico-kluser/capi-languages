"""Offline tests of ``/api/ext/providers`` and of the JWT seam (plan §1, issue #16).

The whole flow runs through the real FastAPI routers with:

* the SQLite ``ep`` schema of the suite (the ``session_scope`` is redirected to
  the test session, the pattern every API test of the extension uses);
* ``httpx.MockTransport`` installed as ``app.state.byok_transport`` — no provider
  is contacted and no real key exists anywhere in the file;
* the upstream JWT dependency overridden (the real verification path is covered
  by the seam unit tests at the end).
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.api import INTERNAL_PREFIX, PUBLIC_PREFIX, build_router
from app.ext.api import deps as ext_deps
from app.ext.api import internal as internal_api
from app.ext.api import providers as providers_api
from app.ext.api.deps import CurrentUser, current_user
from app.ext.core.settings import get_settings
from app.ext.providers import crypto, keys, store, validation

USER_ID = 7
SERVICE_TOKEN = "dev-service-token"
KEY = "sk-test-0123456789abcdef"  # noqa: S105 - fake test key
ENV_KEY = "sk-env-0123456789abcdef"  # noqa: S105 - fake test key
MASTER = "ep-byok-test-master-key-0123456789"  # noqa: S105 - fake test key
OTHER_MASTER = "another-master-key-0123456789abcdef"  # noqa: S105 - fake test key
LAST4 = "cdef"


# --------------------------------------------------------------------------- #
# Fixtures and fake providers
# --------------------------------------------------------------------------- #
@pytest.fixture(autouse=True)
def clean_state(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Deterministic env, empty caches and an empty rate-limit window per test."""
    providers_api.reset_rate_limit()
    keys.invalidate_keys_cache()
    monkeypatch.setenv("EP_BYOK_SECRET", MASTER)
    monkeypatch.setenv("EP_SERVICE_TOKEN", SERVICE_TOKEN)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    get_settings.cache_clear()
    yield
    providers_api.reset_rate_limit()
    keys.invalidate_keys_cache()
    get_settings.cache_clear()


@pytest.fixture
def patched_scope(session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point both routers at the shared test session (single transaction)."""

    @asynccontextmanager
    async def scope() -> AsyncIterator[AsyncSession]:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise

    monkeypatch.setattr(providers_api, "session_scope", scope)
    monkeypatch.setattr(internal_api, "session_scope", scope)


def provider_handler(
    status: int = 200,
    *,
    payload: object | None = None,
    error: Exception | None = None,
    calls: list[httpx.Request] | None = None,
) -> httpx.MockTransport:
    """One transport for both providers, answering by request host."""

    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request)
        if error is not None:
            raise error
        if payload is not None:
            return httpx.Response(status, json=payload)
        if "openrouter" in request.url.host:
            return httpx.Response(
                status,
                json={"data": {"is_management_key": False, "limit_remaining": 10.0}},
            )
        return httpx.Response(status, json={"object": "list", "data": [{"id": "m"}]})

    return httpx.MockTransport(handler)


def build_app(
    *,
    transport: httpx.MockTransport | None = None,
    authenticated: bool = True,
    user_id: int = USER_ID,
) -> FastAPI:
    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("providers",)))
    application.include_router(build_router(INTERNAL_PREFIX, ("internal",)))
    if authenticated:
        application.dependency_overrides[current_user] = lambda: CurrentUser(id=user_id)
    if transport is not None:
        application.state.byok_transport = transport
    return application


def client(application: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application), base_url="http://test"
    )


def service_headers() -> dict[str, str]:
    return {"X-Service-Token": SERVICE_TOKEN}


async def seed_key(session: AsyncSession, provider: str, secret: str = KEY) -> None:
    """Store a valid key through the service (its envelope comes from the fixture)."""
    await store.upsert(
        session,
        provider,
        ciphertext=crypto.encrypt_secret(provider, secret),
        last4=crypto.last4(secret),
        validated_at=datetime.now(UTC),
    )
    await session.commit()
    keys.invalidate_keys_cache()


# --------------------------------------------------------------------------- #
# GET /providers
# --------------------------------------------------------------------------- #
async def test_get_providers_starts_empty(patched_scope: None) -> None:
    async with client(build_app()) as http:
        response = await http.get("/api/ext/providers")

    assert response.status_code == 200
    payload = response.json()
    assert payload["ready"] is False
    assert [item["id"] for item in payload["providers"]] == ["openai", "openrouter"]
    assert all(item["configured"] is False for item in payload["providers"])
    assert all(item["source"] is None and item["last4"] is None for item in payload["providers"])


async def test_get_providers_reports_the_environment_source(
    patched_scope: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", ENV_KEY)
    get_settings.cache_clear()
    async with client(build_app()) as http:
        payload = (await http.get("/api/ext/providers")).json()

    openai = payload["providers"][0]
    assert openai["configured"] is True
    assert openai["source"] == "env"
    assert openai["last4"] == LAST4
    assert openai["validated_at"] is None
    assert payload["ready"] is False, "both providers are required by the gate"


async def test_get_providers_reports_an_unreadable_credential(
    session: AsyncSession, patched_scope: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed_key(session, "openai")
    monkeypatch.setenv("EP_BYOK_SECRET", OTHER_MASTER)
    get_settings.cache_clear()
    keys.invalidate_keys_cache()

    async with client(build_app()) as http:
        payload = (await http.get("/api/ext/providers")).json()

    openai = payload["providers"][0]
    assert openai["configured"] is False
    assert openai["error"] == keys.UNREADABLE_ERROR
    assert KEY not in json.dumps(payload)


# --------------------------------------------------------------------------- #
# POST /providers/{provider}/validate
# --------------------------------------------------------------------------- #
async def test_validate_ok_returns_the_typed_result(
    patched_scope: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[httpx.Request] = []
    async with client(build_app(transport=provider_handler(calls=calls))) as http:
        response = await http.post(
            "/api/ext/providers/openai/validate", json={"api_key": KEY}
        )

    assert response.status_code == 200
    body = response.json()
    assert body == {
        "provider": "openai",
        "ok": True,
        "code": "ok",
        "message": "Chave validada com sucesso.",
        "last4": LAST4,
    }
    assert calls[0].headers["Authorization"] == f"Bearer {KEY}"
    assert KEY not in response.text


async def test_validate_invalid_key_is_200_with_a_typed_code(patched_scope: None) -> None:
    async with client(
        build_app(transport=provider_handler(401, payload={"error": {"code": "x"}}))
    ) as http:
        response = await http.post(
            "/api/ext/providers/openai/validate", json={"api_key": KEY}
        )

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert body["code"] == validation.INVALID
    assert body["last4"] == LAST4
    assert KEY not in response.text


async def test_validate_timeout_is_typed(patched_scope: None) -> None:
    async with client(
        build_app(transport=provider_handler(error=httpx.ReadTimeout("slow")))
    ) as http:
        response = await http.post(
            "/api/ext/providers/openai/validate", json={"api_key": KEY}
        )

    assert response.status_code == 200
    assert response.json()["code"] == validation.TIMEOUT


async def test_validate_requires_a_well_formed_body(patched_scope: None) -> None:
    async with client(build_app()) as http:
        empty = await http.post("/api/ext/providers/openai/validate", json={"api_key": ""})
        missing = await http.post("/api/ext/providers/openai/validate", json={})
        unknown_provider = await http.post(
            "/api/ext/providers/anthropic/validate", json={"api_key": KEY}
        )

    assert empty.status_code == 422
    assert missing.status_code == 422
    assert unknown_provider.status_code == 422


# --------------------------------------------------------------------------- #
# PUT /providers/{provider}
# --------------------------------------------------------------------------- #
async def test_put_validates_encrypts_and_returns_the_status(
    session: AsyncSession, patched_scope: None
) -> None:
    async with client(build_app(transport=provider_handler())) as http:
        response = await http.put("/api/ext/providers/openai", json={"api_key": KEY})

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == "openai"
    assert body["configured"] is True
    assert body["source"] == "db"
    assert body["last4"] == LAST4
    assert body["validated_at"] is not None
    assert KEY not in response.text

    row = await store.get(session, "openai")
    assert row is not None
    assert KEY not in row.ciphertext
    assert crypto.decrypt_secret("openai", row.ciphertext) == KEY
    assert row.last4 == LAST4
    assert await keys.effective_key("openai", session=session) == KEY


async def test_put_invalid_key_is_422_and_stores_nothing(
    session: AsyncSession, patched_scope: None
) -> None:
    async with client(
        build_app(transport=provider_handler(401, payload={"error": {"code": "x"}}))
    ) as http:
        response = await http.put("/api/ext/providers/openai", json={"api_key": KEY})

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == validation.INVALID
    assert detail["ok"] is False
    assert KEY not in response.text
    assert await store.get(session, "openai") is None


async def test_put_management_key_is_422(
    session: AsyncSession, patched_scope: None
) -> None:
    management = {"data": {"is_management_key": True, "limit_remaining": None}}
    async with client(
        build_app(transport=provider_handler(200, payload=management))
    ) as http:
        response = await http.put("/api/ext/providers/openrouter", json={"api_key": KEY})

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == validation.MANAGEMENT_KEY
    assert await store.get(session, "openrouter") is None


async def test_put_unreachable_provider_is_503(
    session: AsyncSession, patched_scope: None
) -> None:
    async with client(
        build_app(transport=provider_handler(error=httpx.ConnectError("refused")))
    ) as http:
        response = await http.put("/api/ext/providers/openai", json={"api_key": KEY})

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == validation.UNREACHABLE
    assert await store.get(session, "openai") is None


async def test_put_without_a_master_key_is_503_and_stores_nothing(
    session: AsyncSession,
    patched_scope: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("EP_BYOK_SECRET", raising=False)
    monkeypatch.delenv("SECRET_KEY", raising=False)
    get_settings.cache_clear()

    async with client(build_app(transport=provider_handler())) as http:
        response = await http.put("/api/ext/providers/openai", json={"api_key": KEY})

    assert response.status_code == 503
    assert response.json()["detail"] == providers_api.STORAGE_UNAVAILABLE_DETAIL
    assert await store.get(session, "openai") is None
    assert KEY not in response.text


# --------------------------------------------------------------------------- #
# DELETE /providers/{provider}
# --------------------------------------------------------------------------- #
async def test_delete_removes_the_row_and_is_idempotent(
    session: AsyncSession, patched_scope: None
) -> None:
    await seed_key(session, "openai")
    async with client(build_app()) as http:
        first = await http.delete("/api/ext/providers/openai")
        second = await http.delete("/api/ext/providers/openai")

    assert first.status_code == 204
    assert second.status_code == 204
    assert await store.get(session, "openai") is None


async def test_delete_restores_the_environment_fallback(
    session: AsyncSession, patched_scope: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", ENV_KEY)
    get_settings.cache_clear()
    await seed_key(session, "openai")
    assert await keys.effective_key("openai", session=session) == KEY

    async with client(build_app()) as http:
        response = await http.delete("/api/ext/providers/openai")

    assert response.status_code == 204
    assert await keys.effective_key("openai", session=session) == ENV_KEY


# --------------------------------------------------------------------------- #
# Rate limit
# --------------------------------------------------------------------------- #
async def test_the_sixth_validation_attempt_is_rate_limited(patched_scope: None) -> None:
    async with client(build_app(transport=provider_handler())) as http:
        statuses = [
            (
                await http.post(
                    "/api/ext/providers/openai/validate", json={"api_key": KEY}
                )
            ).status_code
            for _ in range(providers_api.VALIDATION_RATE_LIMIT_MAX)
        ]
        blocked = await http.post(
            "/api/ext/providers/openai/validate", json={"api_key": KEY}
        )
        save_blocked = await http.put(
            "/api/ext/providers/openai", json={"api_key": KEY}
        )

    assert statuses == [200] * providers_api.VALIDATION_RATE_LIMIT_MAX
    assert blocked.status_code == 429
    assert save_blocked.status_code == 429, "PUT shares the same window"


async def test_the_rate_limit_is_per_user(patched_scope: None) -> None:
    async with client(build_app(transport=provider_handler())) as http:
        for _ in range(providers_api.VALIDATION_RATE_LIMIT_MAX):
            await http.post(
                "/api/ext/providers/openai/validate", json={"api_key": KEY}
            )
        async with client(
            build_app(transport=provider_handler(), user_id=USER_ID + 1)
        ) as http_other:
            response = await http_other.post(
                "/api/ext/providers/openai/validate", json={"api_key": KEY}
            )

    assert response.status_code == 200


# --------------------------------------------------------------------------- #
# Authentication: the upstream JWT seam
# --------------------------------------------------------------------------- #
async def test_routes_reject_missing_and_unverifiable_tokens() -> None:
    application = build_app(authenticated=False)
    async with client(application) as http:
        anonymous = await http.get("/api/ext/providers")
        with_headers = await http.post(
            "/api/ext/providers/openai/validate",
            json={"api_key": KEY},
            headers={"Authorization": "Bearer not-a-real-jwt"},
        )

    assert anonymous.status_code == 401
    assert anonymous.json()["detail"] == ext_deps.MISSING_TOKEN_DETAIL
    assert with_headers.status_code == 401
    assert with_headers.json()["detail"] == ext_deps.INVALID_TOKEN_DETAIL


async def test_the_invalid_token_never_leaks_into_the_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    application = build_app(authenticated=False)
    with caplog.at_level(logging.DEBUG):
        async with client(application) as http:
            await http.get(
                "/api/ext/providers", headers={"Authorization": "Bearer secret.jwt.value"}
            )

    assert "secret.jwt.value" not in caplog.text


# --------------------------------------------------------------------------- #
# GET /internal/providers/keys
# --------------------------------------------------------------------------- #
async def test_internal_keys_route_requires_the_service_token(patched_scope: None) -> None:
    async with client(build_app()) as http:
        anonymous = await http.get("/internal/providers/keys")
        authorized = await http.get(
            "/internal/providers/keys", headers=service_headers()
        )

    assert anonymous.status_code == 401
    assert authorized.status_code == 200
    assert authorized.json() == {"keys": {}}


async def test_internal_keys_route_serves_the_effective_keys(
    session: AsyncSession, patched_scope: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", ENV_KEY)
    get_settings.cache_clear()
    await seed_key(session, "openai")

    async with client(build_app()) as http:
        response = await http.get("/internal/providers/keys", headers=service_headers())

    assert response.status_code == 200
    assert response.json() == {"keys": {"openai": KEY, "openrouter": ENV_KEY}}


# --------------------------------------------------------------------------- #
# The seam itself: unit tests of ``app.ext.api.deps.current_user``
# --------------------------------------------------------------------------- #
def active_user(user_id: int) -> SimpleNamespace:
    return SimpleNamespace(id=user_id, is_active=True)


async def test_current_user_without_a_bearer_header_is_401() -> None:
    for header in ("", "token", "Basic abc", "Bearer   "):
        with pytest.raises(HTTPException) as raised:
            await ext_deps.current_user(header)
        assert raised.value.status_code == 401
        assert raised.value.detail == ext_deps.MISSING_TOKEN_DETAIL


async def test_current_user_returns_the_verified_upstream_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ext_deps, "_decode_token", lambda token: {"sub": "42"})
    seen: list[int] = []

    async def load(user_id: int) -> SimpleNamespace:
        seen.append(user_id)
        return active_user(user_id)

    monkeypatch.setattr(ext_deps, "_load_active_user", load)

    user = await ext_deps.current_user("Bearer aaa.bbb.ccc")
    assert user == CurrentUser(id=42, token_subject="42")
    assert seen == [42]


async def test_current_user_rejects_an_invalid_token(monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(_token: str) -> dict[str, Any]:
        raise ValueError("Signature verification failed")

    monkeypatch.setattr(ext_deps, "_decode_token", explode)
    with pytest.raises(HTTPException) as raised:
        await ext_deps.current_user("Bearer aaa.bbb.ccc")

    assert raised.value.status_code == 401
    assert raised.value.detail == ext_deps.INVALID_TOKEN_DETAIL


@pytest.mark.parametrize(
    "payload",
    [
        {},  # no subject
        {"sub": "not-a-number"},
        {"sub": None},
    ],
)
async def test_current_user_rejects_a_malformed_subject(
    monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any]
) -> None:
    monkeypatch.setattr(ext_deps, "_decode_token", lambda token: payload)
    with pytest.raises(HTTPException) as raised:
        await ext_deps.current_user("Bearer aaa.bbb.ccc")
    assert raised.value.status_code == 401


@pytest.mark.parametrize("user", [None, SimpleNamespace(id=1, is_active=False)])
async def test_current_user_rejects_a_missing_or_inactive_user(
    monkeypatch: pytest.MonkeyPatch, user: object
) -> None:
    monkeypatch.setattr(ext_deps, "_decode_token", lambda token: {"sub": "1"})

    async def load(_user_id: int) -> object:
        return user

    monkeypatch.setattr(ext_deps, "_load_active_user", load)
    with pytest.raises(HTTPException) as raised:
        await ext_deps.current_user("Bearer aaa.bbb.ccc")
    assert raised.value.status_code == 401


async def test_current_user_reports_an_unavailable_auth_stack(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ext_deps, "_decode_token", lambda token: {"sub": "1"})

    async def broken(_user_id: int) -> object:
        raise RuntimeError("database down")

    monkeypatch.setattr(ext_deps, "_load_active_user", broken)
    with pytest.raises(HTTPException) as raised:
        await ext_deps.current_user("Bearer aaa.bbb.ccc")
    assert raised.value.status_code == 503
    assert raised.value.detail == ext_deps.AUTH_UNAVAILABLE_DETAIL


async def test_the_real_decoder_seam_answers_401_for_a_garbage_token() -> None:
    """The default seam (upstream `app.core.security`) cannot verify *this* token.

    In the extension test image the upstream auth stack is not installed, and in
    the deployed image PyJWT rejects the garbage — both are a 401.
    """
    with pytest.raises(HTTPException) as raised:
        await ext_deps.current_user("Bearer aaa.bbb.ccc")
    assert raised.value.status_code == 401
    assert raised.value.detail == ext_deps.INVALID_TOKEN_DETAIL


# --------------------------------------------------------------------------- #
# Wiring and leak-freedom of the whole flow
# --------------------------------------------------------------------------- #
def test_providers_is_a_public_module() -> None:
    from app.ext.api import PUBLIC_MODULES

    assert "providers" in PUBLIC_MODULES


async def test_the_clear_key_never_reaches_the_logs_or_a_response(
    patched_scope: None, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        async with client(build_app(transport=provider_handler())) as http:
            put = await http.put("/api/ext/providers/openai", json={"api_key": KEY})
            get = await http.get("/api/ext/providers")

    assert put.status_code == 200 and get.status_code == 200
    assert KEY not in put.text and KEY not in get.text
    assert KEY not in caplog.text
    assert "Bearer" not in caplog.text

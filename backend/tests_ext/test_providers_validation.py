"""Offline tests of the online key validation (plan §2, research Q9).

Every HTTP answer is a ``httpx.MockTransport`` handler, so the mapping from
status/body to :class:`~app.ext.providers.validation.ValidationResult` is
exercised without a network or a provider key:

* OpenAI: ``GET {OPENAI_BASE_URL}/models``;
* OpenRouter: ``GET {OPENROUTER_BASE_URL}/key``.

The suite also asserts that neither the key nor the raw provider body can reach
a message, a log line or the metadata that will be persisted.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping

import httpx
import pytest

from app.ext.core.settings import get_settings
from app.ext.providers import validation

KEY = "sk-test-0123456789abcdef"  # noqa: S105 - fake test key
PROVIDER_BODY_SECRET = "sk-leaked-body-secret"  # noqa: S105 - fake test key


@pytest.fixture(autouse=True)
def clean_settings() -> None:
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def transport(
    status: int,
    body: object | None = None,
    *,
    headers: Mapping[str, str] | None = None,
    error: Exception | None = None,
    calls: list[httpx.Request] | None = None,
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request)
        if error is not None:
            raise error
        return httpx.Response(status, json=body, headers=headers)

    return httpx.MockTransport(handler)


async def validate(
    provider: str,
    key: str = KEY,
    *,
    handler: httpx.MockTransport | Callable[[httpx.Request], httpx.Response],
    settings: object | None = None,
) -> validation.ValidationResult:
    async with httpx.AsyncClient(transport=handler) as client:
        return await validation.validate_key(
            provider, key, client=client, settings=settings  # type: ignore[arg-type]
        )


def json_error(code: str | None = None, kind: str | None = None) -> dict[str, object]:
    return {
        "error": {
            "message": f"raw provider text with {PROVIDER_BODY_SECRET}",
            "type": kind,
            "code": code,
        }
    }


# --------------------------------------------------------------------------- #
# OpenAI: GET /models
# --------------------------------------------------------------------------- #
async def test_openai_200_is_ok_and_counts_the_models() -> None:
    calls: list[httpx.Request] = []
    result = await validate(
        "openai",
        handler=transport(
            200,
            {"object": "list", "data": [{"id": "gpt-a"}, {"id": "gpt-b"}]},
            calls=calls,
        ),
    )

    assert result.ok is True
    assert result.code == validation.OK
    assert result.http_status == 200
    assert result.last4 == "cdef"
    assert result.metadata == {"model_count": 2}
    request = calls[0]
    assert str(request.url) == "https://api.openai.com/v1/models"
    assert request.headers["Authorization"] == f"Bearer {KEY}"
    assert KEY not in str(result)


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, validation.INVALID),
        (403, validation.FORBIDDEN),
        (500, validation.UNREACHABLE),
        (502, validation.UNREACHABLE),
        (503, validation.UNREACHABLE),
        (404, validation.UNKNOWN),
    ],
)
async def test_openai_status_mapping(status: int, code: str) -> None:
    result = await validate("openai", handler=transport(status, json_error("x", "y")))

    assert result.code == code
    assert result.message_pt == validation.MESSAGES_PT[code]
    assert result.http_status == validation.http_status_for(code)


async def test_openai_429_insufficient_quota_is_quota() -> None:
    result = await validate(
        "openai",
        handler=transport(
            429,
            json_error("insufficient_quota", "insufficient_quota"),
            headers={"Retry-After": "30"},
        ),
    )

    assert result.code == validation.QUOTA
    assert result.metadata == {"retry_after": "30"}


async def test_openai_429_rate_limit_is_transient() -> None:
    result = await validate(
        "openai", handler=transport(429, json_error("rate_limit_exceeded", "requests"))
    )

    assert result.code == validation.RATE_LIMITED
    assert result.http_status == 503


async def test_a_timeout_is_typed_as_timeout() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    result = await validate("openai", handler=httpx.MockTransport(handler))

    assert result.code == validation.TIMEOUT
    assert result.http_status == 503


async def test_a_connection_error_is_unreachable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    result = await validate("openai", handler=httpx.MockTransport(handler))

    assert result.code == validation.UNREACHABLE
    assert result.http_status == 503


async def test_an_empty_key_never_reaches_the_network() -> None:
    calls: list[httpx.Request] = []
    result = await validate(
        "openai", key="   ", handler=transport(200, {}, calls=calls)
    )

    assert result.ok is False
    assert result.code == validation.INVALID
    assert calls == []
    assert result.last4 == ""


async def test_the_base_url_is_only_configurable_through_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "https://openai-gateway.test/v1/")
    get_settings.cache_clear()
    calls: list[httpx.Request] = []
    result = await validate("openai", handler=transport(200, {"data": []}, calls=calls))

    assert result.ok is True
    assert str(calls[0].url) == "https://openai-gateway.test/v1/models"


# --------------------------------------------------------------------------- #
# OpenRouter: GET /key
# --------------------------------------------------------------------------- #
async def test_openrouter_200_returns_the_sanitised_metadata() -> None:
    calls: list[httpx.Request] = []
    result = await validate(
        "openrouter",
        handler=transport(
            200,
            {
                "data": {
                    "is_management_key": False,
                    "is_provisioning_key": False,
                    "limit": 100,
                    "limit_remaining": 74.5,
                    "limit_reset": "monthly",
                    "usage": 25.5,
                    "expires_at": "2027-12-31T23:59:59Z",
                    "is_free_tier": False,
                    "label": "sk-or-v1-au7...890",
                    "creator_user_id": "user_should_not_be_stored",
                }
            },
            calls=calls,
        ),
    )

    assert result.ok is True
    assert result.code == validation.OK
    assert result.metadata == {
        "limit": 100,
        "limit_remaining": 74.5,
        "limit_reset": "monthly",
        "usage": 25.5,
        "expires_at": "2027-12-31T23:59:59Z",
        "is_free_tier": False,
    }
    assert "creator_user_id" not in result.metadata
    assert str(calls[0].url) == "https://openrouter.ai/api/v1/key"
    assert calls[0].headers["Authorization"] == f"Bearer {KEY}"


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, validation.INVALID),
        (402, validation.QUOTA),
        (403, validation.FORBIDDEN),
        (429, validation.RATE_LIMITED),
        (500, validation.UNREACHABLE),
        (404, validation.UNKNOWN),
    ],
)
async def test_openrouter_status_mapping(status: int, code: str) -> None:
    result = await validate("openrouter", handler=transport(status, json_error("x", "y")))

    assert result.code == code
    assert result.http_status == validation.http_status_for(code)


@pytest.mark.parametrize(
    "data",
    [
        {"is_management_key": True, "limit_remaining": None},
        {"is_provisioning_key": True},
    ],
)
async def test_openrouter_management_and_provisioning_keys_are_rejected(
    data: dict[str, object],
) -> None:
    result = await validate("openrouter", handler=transport(200, {"data": data}))

    assert result.code == validation.MANAGEMENT_KEY
    assert result.http_status == 422
    assert result.last4 == "cdef"


# --------------------------------------------------------------------------- #
# No leak of the key or of the provider body
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("provider", ["openai", "openrouter"])
async def test_the_provider_body_is_never_echoed(provider: str) -> None:
    result = await validate(
        provider, handler=transport(401, json_error("invalid_api_key", "authentication"))
    )

    rendered = json.dumps(result.as_payload()) + repr(result) + json.dumps(
        dict(result.metadata)
    )
    assert PROVIDER_BODY_SECRET not in rendered
    assert KEY not in rendered


@pytest.mark.parametrize("provider", ["openai", "openrouter"])
async def test_the_validation_never_logs_the_key(
    provider: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        await validate(provider, handler=transport(200, {"data": []}))
        await validate(provider, handler=transport(401, json_error("x", "y")))

    assert KEY not in caplog.text
    assert "Bearer" not in caplog.text


async def test_an_unparsable_body_still_maps_the_status() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text=f"not json {KEY}")

    result = await validate("openai", handler=httpx.MockTransport(handler))
    assert result.code == validation.INVALID
    assert KEY not in repr(result)


def test_every_code_has_a_generic_message_and_a_status() -> None:
    assert set(validation.VALIDATION_CODES) == set(validation.MESSAGES_PT)
    assert set(validation.VALIDATION_CODES) == set(validation.FAILURE_HTTP_STATUS)
    assert all(message.endswith(".") for message in validation.MESSAGES_PT.values())

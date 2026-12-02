"""Online validation of one BYOK key against the provider (plan §2, research Q9).

* **OpenAI:** ``GET {OPENAI_BASE_URL}/models`` with a Bearer header — a metadata
  endpoint that costs no tokens (a 200 does not prove the account has balance).
* **OpenRouter:** ``GET {OPENROUTER_BASE_URL}/key`` — the only endpoint that
  validates an inference key and returns its limit/usage/expiry (``/models`` is
  public and validates nothing).

The two hosts are fixed (``*.BASE_URL`` settings, pointing at the official APIs
by default): a user-supplied ``base_url`` would be an SSRF/exfiltration hole
(research Q5, S20).  The returned :class:`ValidationResult` carries a typed code,
a generic Portuguese message and *sanitised* metadata — never the response body
and never the key.  The HTTP client is injectable so the whole mapping is
exercised offline with ``httpx.MockTransport``.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.ext.core.settings import ExtSettings, get_settings
from app.ext.providers import crypto
from app.ext.providers.constants import (
    OPENAI_MODELS_PATH,
    OPENROUTER_KEY_PATH,
    require_provider,
)

logger = logging.getLogger(__name__)

OK = "ok"
INVALID = "invalid"
FORBIDDEN = "forbidden"
QUOTA = "quota"
RATE_LIMITED = "rate_limited"
UNREACHABLE = "unreachable"
TIMEOUT = "timeout"
MANAGEMENT_KEY = "management_key"
UNKNOWN = "unknown"

#: Every code ``POST /validate`` and ``PUT /providers/{id}`` can answer.
VALIDATION_CODES: tuple[str, ...] = (
    OK,
    INVALID,
    FORBIDDEN,
    QUOTA,
    RATE_LIMITED,
    UNREACHABLE,
    TIMEOUT,
    MANAGEMENT_KEY,
    UNKNOWN,
)

#: Generic PT-BR messages (research Q9: never echo the provider body).
MESSAGES_PT: dict[str, str] = {
    OK: "Chave validada com sucesso.",
    INVALID: "O provedor recusou a chave como inválida.",
    FORBIDDEN: "A chave não tem permissão para usar a API do provedor.",
    QUOTA: "A conta do provedor está sem saldo ou limite disponível.",
    RATE_LIMITED: "O provedor está limitando as requisições; tente novamente em instantes.",
    UNREACHABLE: "Não foi possível contactar o provedor; tente novamente.",
    TIMEOUT: "O provedor não respondeu a tempo; tente novamente.",
    MANAGEMENT_KEY: "Essa é uma chave de gestão/provisionamento; use uma chave de inferência.",
    UNKNOWN: "Não foi possível validar a chave agora; tente novamente.",
}

#: HTTP status the ``PUT /providers/{id}`` route answers for each failure (plan §1:
#: 422 for a rejected key, 503 for an indeterminate provider state).
FAILURE_HTTP_STATUS: dict[str, int] = {
    OK: 200,
    INVALID: 422,
    MANAGEMENT_KEY: 422,
    FORBIDDEN: 422,
    QUOTA: 503,
    RATE_LIMITED: 503,
    UNREACHABLE: 503,
    TIMEOUT: 503,
    UNKNOWN: 503,
}

#: OpenRouter ``data`` fields copied into ``ep.provider_credentials.metadata_json``.
#: Every other key of the response is discarded (nothing raw is persisted).
OPENROUTER_METADATA_FIELDS = (
    "limit",
    "limit_remaining",
    "limit_reset",
    "usage",
    "expires_at",
    "is_free_tier",
)
#: A metadata string is cosmetic: bound it so a hostile body cannot bloat the row.
METADATA_STRING_MAX = 64


@dataclass(frozen=True)
class ValidationResult:
    """Outcome of one online validation (never contains the key)."""

    provider: str
    code: str
    last4: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.code == OK

    @property
    def message_pt(self) -> str:
        return MESSAGES_PT.get(self.code, MESSAGES_PT[UNKNOWN])

    @property
    def http_status(self) -> int:
        """Status the API uses when this result blocks a ``PUT``."""
        return FAILURE_HTTP_STATUS.get(self.code, 503)

    def as_payload(self) -> dict[str, Any]:
        """Wire shape of ``POST /providers/{id}/validate`` (plan §1)."""
        return {
            "provider": self.provider,
            "ok": self.ok,
            "code": self.code,
            "message": self.message_pt,
            "last4": self.last4,
        }


def http_status_for(code: str) -> int:
    """HTTP status of one validation code (503 for anything unrecognised)."""
    return FAILURE_HTTP_STATUS.get(code, 503)


def _result(
    provider: str,
    code: str,
    *,
    key: str = "",
    metadata: Mapping[str, Any] | None = None,
) -> ValidationResult:
    logger.info("BYOK validation of %s: %s", provider, code)
    return ValidationResult(
        provider=provider,
        code=code,
        last4=crypto.last4(key),
        metadata=dict(metadata or {}),
    )


def _json_object(response: httpx.Response) -> Mapping[str, Any] | None:
    """The JSON object of *response*, or ``None`` (the body is never propagated)."""
    try:
        payload = response.json()
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _error_markers(response: httpx.Response) -> str:
    """Lower-cased ``type``/``code`` of the provider error envelope.

    Only used to tell a quota problem from a temporary rate limit — the text is
    never echoed in the result, the log or the API response.
    """
    body = _json_object(response)
    if body is None:
        return ""
    error = body.get("error")
    if not isinstance(error, dict):
        return ""
    parts = [
        str(error.get("type") or ""),
        str(error.get("code") or ""),
        str(error.get("status") or ""),
    ]
    return " ".join(parts).lower()


def _retry_after(response: httpx.Response) -> dict[str, Any]:
    header = response.headers.get("Retry-After", "").strip()
    return {"retry_after": header[:METADATA_STRING_MAX]} if header else {}


def _metadata_scalar(value: Any) -> Any:
    if isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value[:METADATA_STRING_MAX]
    return None


def _openrouter_metadata(data: Mapping[str, Any]) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    for name in OPENROUTER_METADATA_FIELDS:
        scalar = _metadata_scalar(data.get(name))
        if scalar is not None:
            metadata[name] = scalar
    return metadata


def _is_management(data: Mapping[str, Any]) -> bool:
    """True for an OpenRouter management/provisioning key (not usable for inference)."""
    return bool(data.get("is_management_key") or data.get("is_provisioning_key"))


def _interpret_openai(response: httpx.Response, key: str) -> ValidationResult:
    status = response.status_code
    if status == 200:
        body = _json_object(response)
        metadata = {"model_count": len(body.get("data") or [])} if body else {}
        return _result("openai", OK, key=key, metadata=metadata)
    if status == 401:
        return _result("openai", INVALID, key=key)
    if status == 403:
        return _result("openai", FORBIDDEN, key=key)
    if status == 429:
        markers = _error_markers(response)
        quota = "insufficient_quota" in markers or "quota" in markers or "billing" in markers
        code = QUOTA if quota else RATE_LIMITED
        return _result("openai", code, key=key, metadata=_retry_after(response))
    if status >= 500:
        return _result("openai", UNREACHABLE, key=key)
    return _result("openai", UNKNOWN, key=key)


def _interpret_openrouter(response: httpx.Response, key: str) -> ValidationResult:
    status = response.status_code
    if status == 200:
        body = _json_object(response) or {}
        data = body.get("data")
        if isinstance(data, dict) and _is_management(data):
            return _result("openrouter", MANAGEMENT_KEY, key=key)
        metadata = _openrouter_metadata(data) if isinstance(data, dict) else {}
        return _result("openrouter", OK, key=key, metadata=metadata)
    if status == 401:
        return _result("openrouter", INVALID, key=key)
    if status == 402:
        return _result("openrouter", QUOTA, key=key)
    if status == 403:
        return _result("openrouter", FORBIDDEN, key=key)
    if status == 429:
        code = RATE_LIMITED
        markers = _error_markers(response)
        if "payment" in markers or "credits" in markers or "quota" in markers:
            code = QUOTA
        return _result("openrouter", code, key=key, metadata=_retry_after(response))
    if status >= 500:
        return _result("openrouter", UNREACHABLE, key=key)
    return _result("openrouter", UNKNOWN, key=key)


def _endpoint(provider: str, settings: ExtSettings) -> str:
    if provider == "openai":
        base = (settings.OPENAI_BASE_URL or "https://api.openai.com/v1").rstrip("/")
        return f"{base}/{OPENAI_MODELS_PATH}"
    base = (settings.OPENROUTER_BASE_URL or "https://openrouter.ai/api/v1").rstrip("/")
    return f"{base}/{OPENROUTER_KEY_PATH}"


async def validate_key(
    provider: str,
    key: str,
    *,
    client: httpx.AsyncClient | None = None,
    settings: ExtSettings | None = None,
) -> ValidationResult:
    """Validate *key* online and map the answer to a typed result.

    A missing key never reaches the network (``invalid``); an injected *client*
    lets tests drive every status with ``httpx.MockTransport``.  The key is only
    ever placed in the outgoing ``Authorization`` header.
    """
    provider_id = require_provider(provider)
    cfg = settings or get_settings()
    secret = (key or "").strip()
    if not secret:
        return _result(provider_id, INVALID)
    timeout = float(cfg.EP_BYOK_VALIDATE_TIMEOUT_S)
    headers = {"Authorization": f"Bearer {secret}", "Accept": "application/json"}
    url = _endpoint(provider_id, cfg)
    close_client = client is None
    http = client or httpx.AsyncClient(timeout=timeout)
    try:
        response = await http.get(url, headers=headers, timeout=timeout)
    except httpx.TimeoutException:
        return _result(provider_id, TIMEOUT, key=secret)
    except httpx.HTTPError:
        return _result(provider_id, UNREACHABLE, key=secret)
    finally:
        if close_client:
            await http.aclose()

    if provider_id == "openai":
        return _interpret_openai(response, secret)
    return _interpret_openrouter(response, secret)


__all__ = [
    "FAILURE_HTTP_STATUS",
    "FORBIDDEN",
    "INVALID",
    "MANAGEMENT_KEY",
    "MESSAGES_PT",
    "OK",
    "QUOTA",
    "RATE_LIMITED",
    "TIMEOUT",
    "UNKNOWN",
    "UNREACHABLE",
    "VALIDATION_CODES",
    "ValidationResult",
    "http_status_for",
    "validate_key",
]

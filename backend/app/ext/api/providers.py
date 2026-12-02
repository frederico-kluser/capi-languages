"""``/api/ext/providers`` — the BYOK screen API (plan §1, issue #16).

The learner configures the two provider keys on the site itself; the backend
validates each one online, stores it encrypted and never returns it again:

* ``GET  /providers``                     — readiness (``ready`` = both configured);
* ``POST /providers/{provider}/validate`` — validation only, nothing stored;
* ``PUT  /providers/{provider}``          — validate + store; ``422`` for a
  rejected key, ``503`` when the provider state is indeterminate;
* ``DELETE /providers/{provider}``        — 204; the environment fallback applies.

The validation/PUT pair is rate limited to 5 attempts per 15 minutes per user
(in-process counter; the single-tenant deployment runs one backend replica).  A
key never appears in a response, a log line or an error detail: only ``last4``.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from app.ext.api.deps import CurrentUser, current_user
from app.ext.db.session import session_scope
from app.ext.providers import crypto, keys, service, validation
from app.ext.providers.constants import ProviderId

logger = logging.getLogger(__name__)

router = APIRouter(tags=["ext:providers"])

#: Plan §1: 5 validation/save attempts per user per 15 minutes.
VALIDATION_RATE_LIMIT_MAX = 5
VALIDATION_RATE_LIMIT_WINDOW_S = 15 * 60
#: Message of the 429 (PT, same voice as the rest of the extension).
RATE_LIMIT_DETAIL = "Muitas tentativas de validação; aguarde 15 minutos e tente de novo."
#: The secure storage itself is unavailable (no master key): retry after the fix.
STORAGE_UNAVAILABLE_DETAIL = (
    "O armazenamento seguro de chaves não está configurado neste servidor; "
    "configure EP_BYOK_SECRET (ou SECRET_KEY) e tente de novo."
)

_attempts: dict[int, deque[float]] = {}


def _monotonic() -> float:
    """Clock seam of the rate limiter (tests freeze it)."""
    return time.monotonic()


def reset_rate_limit() -> None:
    """Forget every attempt window (tests and, in the future, a restart hook)."""
    _attempts.clear()


def enforce_rate_limit(user_id: int) -> None:
    """Raise ``429`` once the user spent the 5 attempts of the current window."""
    now = _monotonic()
    window_start = now - VALIDATION_RATE_LIMIT_WINDOW_S
    attempts = _attempts.setdefault(user_id, deque())
    while attempts and attempts[0] <= window_start:
        attempts.popleft()
    if len(attempts) >= VALIDATION_RATE_LIMIT_MAX:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=RATE_LIMIT_DETAIL
        )
    attempts.append(now)


# --------------------------------------------------------------------------- #
# DTOs (plan §1; the key is an input only — no response ever echoes it)
# --------------------------------------------------------------------------- #
class ProviderItem(BaseModel):
    """One provider card of the BYOK screen."""

    id: str
    label: str
    configured: bool
    source: str | None = None
    last4: str | None = None
    validated_at: datetime | None = None
    error: str | None = None


class ProvidersResponse(BaseModel):
    """Answer of ``GET /providers`` (``ready`` = both providers configured)."""

    ready: bool
    providers: list[ProviderItem]


class ApiKeyIn(BaseModel):
    """The candidate key typed on the site (write-only argument)."""

    api_key: str = Field(min_length=1, max_length=512)


class ValidateResponse(BaseModel):
    """Answer of ``POST /providers/{provider}/validate`` (plan §1)."""

    provider: str
    ok: bool
    code: str
    message: str
    last4: str


def _item(row: keys.ProviderStatus) -> ProviderItem:
    return ProviderItem(
        id=row.id,
        label=row.label,
        configured=row.configured,
        source=row.source,
        last4=row.last4,
        validated_at=row.validated_at,
        error=row.error,
    )


def _detail(result: validation.ValidationResult) -> dict[str, Any]:
    """Safe error body of a rejected ``PUT`` (code + generic PT message only)."""
    return {
        "provider": result.provider,
        "ok": False,
        "code": result.code,
        "message": result.message_pt,
        "last4": result.last4,
    }


@asynccontextmanager
async def _validation_client(request: Request) -> AsyncIterator[httpx.AsyncClient | None]:
    """The HTTP client of one validation call.

    ``app.state.byok_transport`` is the offline seam of the suite (the same
    pattern as ``app.state.livekit_transport`` in the sessions router): when it
    is absent the client is ``None`` and :mod:`app.ext.providers.validation`
    opens its own.  The key only ever travels in the ``Authorization`` header.
    """
    transport = getattr(request.app.state, "byok_transport", None)
    if transport is None:
        yield None
        return
    client = httpx.AsyncClient(transport=transport)
    try:
        yield client
    finally:
        await client.aclose()


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
@router.get("/providers", response_model=ProvidersResponse)
async def list_providers(user: CurrentUser = Depends(current_user)) -> ProvidersResponse:
    """State of both providers: configured, source, ``last4`` and validation time."""
    async with session_scope() as session:
        state = await service.providers_status(session)
    return ProvidersResponse(
        ready=state.ready, providers=[_item(row) for row in state.providers]
    )


@router.post("/providers/{provider}/validate", response_model=ValidateResponse)
async def validate_provider(
    request: Request,
    provider: ProviderId,
    payload: ApiKeyIn,
    user: CurrentUser = Depends(current_user),
) -> ValidateResponse:
    """Validate a candidate key online without storing anything (rate limited)."""
    enforce_rate_limit(user.id)
    async with _validation_client(request) as client:
        result = await service.validate_key(provider, payload.api_key, client=client)
    return ValidateResponse(**result.as_payload())


@router.put("/providers/{provider}", response_model=ProviderItem)
async def put_provider(
    request: Request,
    provider: ProviderId,
    payload: ApiKeyIn,
    user: CurrentUser = Depends(current_user),
) -> ProviderItem:
    """Validate and store the key encrypted; the clear-text key never comes back."""
    enforce_rate_limit(user.id)
    async with _validation_client(request) as client:
        try:
            async with session_scope() as session:
                row = await service.save_key(
                    session, provider, payload.api_key, client=client
                )
        except service.ProviderKeyRejected as rejected:
            raise HTTPException(
                status_code=rejected.result.http_status,
                detail=_detail(rejected.result),
            ) from rejected
        except crypto.CredentialConfigError as error:
            logger.error("BYOK storage is not configured: %s", error)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=STORAGE_UNAVAILABLE_DETAIL,
            ) from error
    return _item(row)


@router.delete("/providers/{provider}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_provider(
    provider: ProviderId,
    user: CurrentUser = Depends(current_user),
) -> Response:
    """Remove the stored key (idempotent); the environment fallback applies again."""
    async with session_scope() as session:
        await service.remove_key(session, provider)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


__all__ = [
    "ApiKeyIn",
    "ProviderItem",
    "ProvidersResponse",
    "RATE_LIMIT_DETAIL",
    "STORAGE_UNAVAILABLE_DETAIL",
    "VALIDATION_RATE_LIMIT_MAX",
    "VALIDATION_RATE_LIMIT_WINDOW_S",
    "ValidateResponse",
    "delete_provider",
    "enforce_rate_limit",
    "list_providers",
    "put_provider",
    "reset_rate_limit",
    "router",
    "validate_provider",
]

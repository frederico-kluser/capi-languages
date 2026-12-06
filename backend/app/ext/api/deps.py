"""Shared dependencies for the extension routers."""

from __future__ import annotations

import hmac
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from importlib import import_module
from typing import Any

from fastapi import Header, HTTPException, status

from app.ext.core.settings import get_settings

logger = logging.getLogger(__name__)

MISSING_TOKEN_DETAIL = "missing bearer token"  # noqa: S105 - error detail, not a credential
INVALID_TOKEN_DETAIL = "invalid or unverifiable bearer token"  # noqa: S105 - error detail
AUTH_UNAVAILABLE_DETAIL = "authentication is unavailable"

#: Headers of an authentication failure (RFC 9110 challenges a bearer client).
BEARER_CHALLENGE = {"WWW-Authenticate": "Bearer"}


async def require_service_token(
    x_service_token: str = Header(default="", alias="X-Service-Token"),
) -> None:
    """Guard ``/internal/*``: only the voice-engine may call it (ROADMAP §3.7)."""
    expected = get_settings().EP_SERVICE_TOKEN
    if not expected or not hmac.compare_digest(x_service_token, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid service token"
        )


@dataclass(frozen=True)
class CurrentUser:
    """Authenticated learner (resolved from the upstream JWT in T3.3)."""

    #: ``users.id`` — the upstream PK is ``Integer`` autoincrement (§R2, ADR-014).
    id: int
    token_subject: str = ""


def _bearer_token(authorization: str) -> str | None:
    """The token of an ``Authorization: Bearer <jwt>`` header, or ``None``."""
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


def _decode_token(token: str) -> Mapping[str, Any]:
    """Verify the upstream JWT with the Capi Languages code (lazy import seam).

    The import is lazy on purpose (ROADMAP §3.1): importing this module — and
    therefore every extension router — must not depend on the upstream auth
    stack, which the extension test image does not install.  In the deployed
    image the import resolves and the token is verified with the same
    ``SECRET_KEY``/HS256 pair the upstream uses (15-minute access tokens).  The
    module is imported by name so the extension type-check does not pull the
    upstream backend into its analysis.
    """
    security = import_module("app.core.security")
    return security.decode_access_token(token)


async def _load_active_user(user_id: int) -> Any:
    """Resolve ``users.id`` through the upstream session (inactive users are rejected).

    Imported by name for the same reason as :func:`_decode_token`; the deployed
    backend image carries the upstream models and database session.  Returning
    the ORM object is intentionally kept out of the extension's type surface.
    """
    database = import_module("app.core.database")
    user_model = import_module("app.models.user").User
    async with database.AsyncSessionLocal() as session:
        return await session.get(user_model, user_id)


async def current_user(authorization: str = Header(default="")) -> CurrentUser:
    """Resolve the upstream JWT into a :class:`CurrentUser` (T3.3 / issue #16).

    * no/malformed ``Authorization`` header → **401**;
    * a token that does not verify (expired, wrong signature, malformed subject,
      or an environment that cannot load the upstream verifier) → **401**; the
      reason is logged as a class name only, never the token;
    * a verified token whose ``sub`` is not an existing active upstream user →
      **401**;
    * the upstream auth/database stack itself being unavailable → **503**.

    Tests keep overriding this dependency (`app.dependency_overrides`); the real
    path is exercised by monkeypatching the two seams above.
    """
    token = _bearer_token(authorization)
    if token is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=MISSING_TOKEN_DETAIL,
            headers=BEARER_CHALLENGE,
        )
    try:
        payload = _decode_token(token)
        subject = str(payload["sub"])
        user_id = int(subject)
    except HTTPException:
        raise
    except Exception as error:  # noqa: BLE001 - every verifier failure is a 401
        logger.warning("upstream JWT verification failed (%s)", type(error).__name__)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=INVALID_TOKEN_DETAIL,
            headers=BEARER_CHALLENGE,
        ) from None
    try:
        user = await _load_active_user(user_id)
    except Exception as error:  # noqa: BLE001 - the auth stack itself is unavailable
        logger.error("upstream user lookup failed (%s)", type(error).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=AUTH_UNAVAILABLE_DETAIL,
        ) from None
    if user is None or not bool(getattr(user, "is_active", True)):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=INVALID_TOKEN_DETAIL,
            headers=BEARER_CHALLENGE,
        )
    return CurrentUser(id=int(user.id), token_subject=subject)


__all__ = [
    "AUTH_UNAVAILABLE_DETAIL",
    "BEARER_CHALLENGE",
    "CurrentUser",
    "INVALID_TOKEN_DETAIL",
    "MISSING_TOKEN_DETAIL",
    "current_user",
    "require_service_token",
]

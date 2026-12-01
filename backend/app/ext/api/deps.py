"""Shared dependencies for the extension routers."""

from __future__ import annotations

import hmac
from dataclasses import dataclass

from fastapi import Header, HTTPException, status

from app.ext.core.settings import get_settings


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


async def current_user(authorization: str = Header(default="")) -> CurrentUser:
    """Resolve the upstream JWT into a :class:`CurrentUser` (seam for T3.3)."""
    if not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="missing bearer token"
        )
    # TODO(T3.3): validate with app.core.security and return the real user id.
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail="JWT integration lands with T3.3",
    )

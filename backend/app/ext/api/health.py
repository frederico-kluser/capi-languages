"""``/api/ext/health`` — liveness probe that also reports the active profile."""

from __future__ import annotations

from fastapi import APIRouter

from app.ext.core import config as ext_config
from app.ext.core.settings import get_settings

router = APIRouter(tags=["ext:health"])


@router.get("/health")
async def health() -> dict[str, str]:
    """Return the extension status and the budget profile in force."""
    settings = get_settings()
    return {
        "status": "ok" if settings.EP_ENABLED else "disabled",
        "profile": ext_config.active_profile(),
        "version": "0.1.0",
    }

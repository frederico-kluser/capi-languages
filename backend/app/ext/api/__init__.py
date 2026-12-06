"""Public and internal HTTP surface of the extension (ROADMAP §3.7).

This module is a **seam** (ROADMAP §6.3): every task appends at most one entry
to :data:`PUBLIC_MODULES` / :data:`INTERNAL_MODULES`, so merges never conflict.
The whole extension is mounted into the upstream app with a single call.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

from fastapi import APIRouter

if TYPE_CHECKING:  # pragma: no cover
    from fastapi import FastAPI

PUBLIC_PREFIX = "/api/ext"
INTERNAL_PREFIX = "/internal"

#: ``/api/ext/*`` routers, authenticated with the upstream JWT.
PUBLIC_MODULES: tuple[str, ...] = (
    "health",  # foundation: liveness + active profile
    "sessions",  # T3.3
    "stream",  # T4.2
    "reviews",  # T4.3 · T6.2
    "takes",  # T6.1
    "words",  # T3.6
    "word_game",  # T4.6
    "plan",  # T7.1
    "progress",  # T8.2
    "usage",  # T2.3
    "dossier",  # T7.5
    "human",  # T7.5
    "anki",  # T7.3
    "drills",  # T6.4
    "episode",  # T7.4
    "privacy",  # T9.2 · retention policy and erase-my-audios
    "providers",  # BYOK: encrypted provider keys, validated online (plan §1)
)

#: ``/internal/*`` routers, authenticated with ``EP_SERVICE_TOKEN``.
INTERNAL_MODULES: tuple[str, ...] = ("internal",)


def _load(module_name: str) -> APIRouter:
    module = importlib.import_module(f"app.ext.api.{module_name}")
    router = getattr(module, "router", None)
    if not isinstance(router, APIRouter):
        raise TypeError(f"app.ext.api.{module_name} must expose an APIRouter named 'router'")
    return router


def build_router(prefix: str, modules: tuple[str, ...]) -> APIRouter:
    """Aggregate every module router under one prefix."""
    aggregate = APIRouter(prefix=prefix)
    for module_name in modules:
        aggregate.include_router(_load(module_name))
    return aggregate


def mount_ext(app: FastAPI) -> None:
    """Mount the extension routers into the upstream application."""
    from app.ext.core.settings import get_settings
    from app.ext.events.bridge import install_stream_bridge

    if not get_settings().EP_ENABLED:
        return
    app.include_router(build_router(PUBLIC_PREFIX, PUBLIC_MODULES))
    app.include_router(build_router(INTERNAL_PREFIX, INTERNAL_MODULES))
    # ADR-027: with Redis Streams the SSE endpoint needs a cross-process bridge;
    # the in-memory transport keeps today's single-process fan-out untouched.
    install_stream_bridge(app)

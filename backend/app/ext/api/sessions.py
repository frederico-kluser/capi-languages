"""``/api/ext/sessions*`` — create/end a voice session (T3.3)."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["ext:sessions"])

# TODO(T3.3): POST /sessions, POST /sessions/{id}/end, GET /sessions/{id}/insights.

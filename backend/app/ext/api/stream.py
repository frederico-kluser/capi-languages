"""``/api/ext/sessions/{id}/stream`` — Server-Sent Events (T4.2)."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["ext:stream"])

# TODO(T4.2): GET /sessions/{id}/stream streaming verbatim_ready, capt_ready, insights_ready.

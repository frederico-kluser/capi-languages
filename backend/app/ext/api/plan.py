"""``/api/ext/plan*`` — daily plan and activity completion (T7.1)."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["ext:plan"])

# TODO(T7.1): GET /plan/today, POST /activities/{id}/complete.

"""``/api/ext/progress`` — evolution dashboard data (T8.2)."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["ext:progress"])

# TODO(T8.2): GET /progress with weekly series and confidence trend.

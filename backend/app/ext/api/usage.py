"""``/api/ext/usage`` — cost and latency report (T2.3)."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["ext:usage"])

# TODO(T2.3): GET /usage → cost per day/provider and BRL per active speaking hour.

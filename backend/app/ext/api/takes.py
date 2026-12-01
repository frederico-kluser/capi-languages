"""``/api/ext/takes`` — synchronous CAPT re-evaluation of a take (T6.1)."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["ext:takes"])

# TODO(T6.1): POST /takes → acoustic_evidence in < 2 s p50.

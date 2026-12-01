"""``/api/ext/human-sessions`` — past-session form and recording upload (T7.5)."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["ext:human"])

# TODO(T7.5): POST /human-sessions (form or diarised upload, consent required).

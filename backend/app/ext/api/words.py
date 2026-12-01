"""``/api/ext/words*`` — vocabulary bank CRUD (T3.6)."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["ext:words"])

# TODO(T3.6): POST /words, GET /words, PATCH /words/{id}, GET /words/ranking.

"""``/api/ext/reviews*`` — oral review queue (T4.3, rubric in T6.2)."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["ext:reviews"])

# TODO(T4.3): GET /reviews/due, POST /reviews/{card_id} (multipart audio).
# TODO(T4.4): PATCH /cards/{id} (accept / edit / discard a proposed card).

"""``/api/ext/anki`` — bidirectional Anki bridge (T7.3)."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["ext:anki"])

# TODO(T7.3): POST /anki/sync (export cards, import mined sentences and reviews).

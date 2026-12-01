"""``/api/ext/dossier`` — human tutor dossier export (T7.5)."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["ext:dossier"])

# TODO(T7.5): POST /dossier → Markdown/PDF with the 5 fossilised errors and 3 clips.

"""``/api/ext/word-game/*`` — the listening game (T4.6, pronunciation in T6.5)."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["ext:word-game"])

# TODO(T4.6): session start, /next, /answers, /sessions/{id}/end.
# TODO(T6.5): POST /word-game/pronounce behind word_game.pronunciation.enabled.

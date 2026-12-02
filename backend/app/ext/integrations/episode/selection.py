"""What the daily episode is made of: due cards, notes and one chunk (T7.4).

The episode is generated **only** from facts the system already holds (§7.2,
rules 9–10 of the preamble):

* the up-to-``due_cards`` **spoken cards due by the end of the learner's local
  day** (``ep.spoken_cards``, read-only — T7.4 never schedules or mutates them);
* the latest **"notas do dia"** written by the learner (the field of
  :mod:`app.ext.integrations.episode.notes`), looked back a few days because the
  morning job runs before the learner writes the notes of the new day;
* one **pragmatic chunk** from the canonical ``content/scenarios/pragmatics.yaml``
  (read-only content), chosen deterministically by day so two runs of the same
  day see the same chunk.

Nothing here calls a provider.  A day with no cards, no notes and no usable chunk
is *empty*, and :mod:`app.ext.integrations.episode.service` skips cleanly instead
of asking the LLM to invent content.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core.clock import utcnow
from app.ext.core.config import repo_root
from app.ext.db.models import Activity, SpokenCard, VoiceSession
from app.ext.integrations.episode.calendar import day_end
from app.ext.integrations.episode.config import EpisodeConfig
from app.ext.integrations.episode.contracts import CardRef, ChunkRef, NoteRef, ScriptContext
from app.ext.integrations.episode.notes import DayNotes, NotesStore, default_store
from app.ext.srs.queue import due_cards

logger = logging.getLogger(__name__)

#: Canonical pragmatic content (read-only: ROADMAP §3.2, T0.4).
PRAGMATICS_PATH = "content/scenarios/pragmatics.yaml"

#: How far back the candidate-user query looks for an active learner.
CANDIDATE_SESSION_DAYS = 30


async def select_due_cards(
    session: AsyncSession,
    user_id: int,
    day: date,
    *,
    limit: int,
    utc_offset_h: float | None = None,
) -> list[SpokenCard]:
    """The ``limit`` cards due by the end of the learner-local ``day``."""
    resolved = day_end(day) if utc_offset_h is None else day_end(day, offset_hours=utc_offset_h)
    return await due_cards(session, int(user_id), limit=limit, now=resolved)


async def load_notes(
    notes_store: NotesStore,
    user_id: int,
    day: date,
    *,
    lookback_days: int,
) -> DayNotes | None:
    """The notes of ``day``, or the most recent earlier notes within the lookback."""
    for offset in range(max(0, lookback_days) + 1):
        candidate = day - timedelta(days=offset)
        notes = await notes_store.load(int(user_id), candidate)
        if notes is not None and notes.text.strip():
            return notes
    return None


def load_chunk(day: date, *, path: Path | None = None) -> ChunkRef | None:
    """One pragmatic chunk of the week, deterministic per learner-day.

    The file is canonical and read-only; a missing or malformed entry degrades to
    ``None`` (the episode is then built from cards and notes only) instead of
    failing the morning job.
    """
    source = path or (repo_root() / PRAGMATICS_PATH)
    if not source.is_file():
        logger.warning("pragmatic content %s is missing; the episode runs without a chunk", source)
        return None
    try:
        data = yaml.safe_load(source.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        logger.warning("pragmatic content %s is unreadable: %s", source, error)
        return None
    scenarios = data.get("scenarios") if isinstance(data, Mapping) else None
    if not isinstance(scenarios, list) or not scenarios:
        return None
    start = day.toordinal() % len(scenarios)
    for step in range(len(scenarios)):
        scenario = scenarios[(start + step) % len(scenarios)]
        chunk = _chunk_from_scenario(scenario)
        if chunk is not None:
            return chunk
    return None


def _chunk_from_scenario(scenario: object) -> ChunkRef | None:
    if not isinstance(scenario, Mapping):
        return None
    chunks = scenario.get("chunks")
    if not isinstance(chunks, list):
        return None
    for raw in chunks:
        if not isinstance(raw, Mapping):
            continue
        text = str(raw.get("text") or "").strip()
        if not text:
            continue
        return ChunkRef(
            text=text,
            function_pt=str(raw.get("function_pt") or "").strip(),
            register=str(raw.get("register") or "").strip(),
            scenario_id=str(scenario.get("id") or "").strip(),
            speech_act=str(scenario.get("speech_act") or "").strip(),
            scenario_title_pt=str(scenario.get("title") or "").strip(),
        )
    return None


async def build_context(
    session: AsyncSession,
    user_id: int,
    day: date,
    config: EpisodeConfig,
    *,
    notes_store: NotesStore | None = None,
    chunk_loader: Callable[[date], ChunkRef | None] | None = None,
) -> ScriptContext:
    """Read the three ingredients of the episode for one learner/day."""
    cards = await select_due_cards(
        session,
        user_id,
        day,
        limit=config.due_cards,
        utc_offset_h=config.utc_offset_h,
    )
    store = notes_store if notes_store is not None else default_store()
    notes = await load_notes(
        store, user_id, day, lookback_days=config.notes_lookback_days
    )
    loader = chunk_loader or load_chunk
    chunk = loader(day)
    note_refs: tuple[NoteRef, ...] = ()
    notes_day: str | None = None
    if notes is not None:
        notes_day = notes.day.isoformat()
        note_refs = _split_notes(notes)
    return ScriptContext(
        user_id=int(user_id),
        day=day.isoformat(),
        target_seconds=config.target_seconds,
        pause_ms=config.pause_ms,
        cards=tuple(
            CardRef(
                card_id=str(card.id),
                prompt_cue=card.prompt_cue,
                target_sentence=card.target_sentence,
                register_native=card.register_native,
            )
            for card in cards
        ),
        notes=note_refs,
        chunk=chunk,
        notes_day=notes_day,
    )


def _split_notes(notes: DayNotes, *, maximum: int = 10) -> tuple[NoteRef, ...]:
    """Split a notes blob into sentences/line-items the model may quote.

    One quote per non-empty line, capped at ``maximum``; a single long line is
    kept whole (it is the learner's own text) and the schema caps the quote.
    """
    pieces = [piece.strip() for piece in notes.text.replace("\r", "").split("\n")]
    refs = [
        NoteRef(index=index, text=piece, day=notes.day.isoformat())
        for index, piece in enumerate(piece for piece in pieces if piece)
        if index < maximum
    ]
    return tuple(refs)


async def candidate_users(
    session: AsyncSession,
    day: date,
    *,
    utc_offset_h: float | None = None,
    now: datetime | None = None,
) -> list[int]:
    """Learners the morning job should try to serve (extension-owned tables only).

    There is no extension-owned "users" table, so the candidates are the learners
    who have something to weave (a due card, a pending activity) or who used the
    app recently — a learner with only notes has no row to enumerate, and is
    served by the on-demand route instead (documented deviation in the T7.4
    report).
    """
    end = day_end(day) if utc_offset_h is None else day_end(day, offset_hours=utc_offset_h)
    instant = now if now is not None else utcnow()
    users: set[int] = set()
    due_rows = await session.execute(
        select(SpokenCard.user_id)
        .where(
            SpokenCard.status == "active",
            SpokenCard.due_at.is_not(None),
            SpokenCard.due_at <= end,
        )
        .distinct()
    )
    users.update(int(row[0]) for row in due_rows.all())
    activity_rows = await session.execute(
        select(Activity.user_id).where(Activity.status == "pending").distinct()
    )
    users.update(int(row[0]) for row in activity_rows.all())
    session_rows = await session.execute(
        select(VoiceSession.user_id)
        .where(VoiceSession.started_at >= instant - timedelta(days=CANDIDATE_SESSION_DAYS))
        .distinct()
    )
    users.update(int(row[0]) for row in session_rows.all())
    return sorted(users)


def context_payload(context: ScriptContext) -> dict[str, Any]:
    """The user message the script call receives (facts only, no prose)."""
    return {
        "day": context.day,
        "target_seconds": context.target_seconds,
        "pause_ms": context.pause_ms,
        "due_cards": [
            {
                "id": card.card_id,
                "prompt_cue_pt": card.prompt_cue,
                "target_sentence": card.target_sentence,
                "register_native": card.register_native,
            }
            for card in context.cards
        ],
        "notes_of_the_day": [
            {"index": note.index, "day": note.day, "text": note.text} for note in context.notes
        ],
        "chunk_of_the_week": (
            {
                "text": context.chunk.text,
                "function_pt": context.chunk.function_pt,
                "register": context.chunk.register,
                "scenario": context.chunk.scenario_title_pt,
            }
            if context.chunk is not None
            else None
        ),
    }


__all__ = [
    "CANDIDATE_SESSION_DAYS",
    "PRAGMATICS_PATH",
    "build_context",
    "candidate_users",
    "context_payload",
    "load_chunk",
    "load_notes",
    "select_due_cards",
]

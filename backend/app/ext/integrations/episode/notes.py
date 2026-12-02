"""The "notas do dia" field of the daily episode (ROADMAP §7 T7.4).

The learner's *work notes* are what the episode is generated from besides the due
cards and the pragmatic chunk.  ROADMAP §3.5 has no notes column and T7.4 is not
allowed to change the canonical schema (that would be a §R3 decision plus an
``ep_*`` migration), so the field is stored **additively** as a small JSON
artifact next to the episode::

    episodes/{user_id}/notes/{YYYY-MM-DD}.json

One object per learner and local day; writing the same day again overwrites it
(the notes are an editable field, not an append-only log).  The paste-ready
canonical proposal (a ``ep.daily_notes`` table, or the field inside
``ep.daily_plans.plan_json``) is in ``.work/roadmap/T7.4.md``; when it lands, only
this module changes — the rest of the feature talks to the
:class:`NotesStore` protocol.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Protocol, runtime_checkable

from app.ext.core.settings import ExtSettings, get_settings
from app.ext.integrations.episode.errors import EpisodeStorageError, InvalidNotesError
from app.ext.tts.cache import TTSStorageError, TTSStore, build_store

logger = logging.getLogger(__name__)

#: Version of the notes artifact (independent of the manifest version).
NOTES_VERSION = 1

#: Content type of the stored artifact.
NOTES_CONTENT_TYPE = "application/json"


@dataclass(frozen=True, slots=True)
class DayNotes:
    """One learner/day of "notas do dia"."""

    user_id: int
    day: date
    text: str
    updated_at: datetime

    def as_json(self) -> dict[str, Any]:
        return {
            "version": NOTES_VERSION,
            "user_id": self.user_id,
            "day": self.day.isoformat(),
            "text": self.text,
            "updated_at": _iso(self.updated_at),
        }


@runtime_checkable
class NotesStore(Protocol):
    """Where "notas do dia" live (object store in production, memory in tests)."""

    async def load(self, user_id: int, day: date) -> DayNotes | None: ...

    async def save(self, user_id: int, day: date, text: str) -> DayNotes: ...


def notes_key(user_id: int, day: date) -> str:
    """Object key of one learner/day of notes (``episodes/...`` layout)."""
    return f"episodes/{int(user_id)}/notes/{day.isoformat()}.json"


def normalise_notes(text: object, *, max_chars: int) -> str:
    """Validate and trim the notes text; raise :class:`InvalidNotesError`."""
    if not isinstance(text, str):
        raise InvalidNotesError(f"notas do dia must be a string, got {type(text).__name__}")
    cleaned = " ".join(text.split())
    if not cleaned:
        raise InvalidNotesError("notas do dia is empty")
    if len(cleaned) > max_chars:
        raise InvalidNotesError(
            f"notas do dia has {len(cleaned)} characters; the limit is {max_chars}"
        )
    return cleaned


class ObjectNotesStore:
    """Notes as a JSON object in the T3.4 store (MinIO in production)."""

    def __init__(
        self,
        *,
        store: TTSStore | None = None,
        settings: ExtSettings | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._store = store if store is not None else build_store(self._settings)

    @property
    def store(self) -> TTSStore:
        return self._store

    async def load(self, user_id: int, day: date) -> DayNotes | None:
        key = notes_key(user_id, day)
        try:
            payload = await self._store.get(key)
        except TTSStorageError:
            return None
        except Exception as error:  # noqa: BLE001 - storage backends raise anything
            raise EpisodeStorageError(f"could not read notes {key!r}: {error}") from error
        try:
            data = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            logger.warning("notes artifact %s is malformed; treating the day as empty", key)
            return None
        return _notes_from_json(data, user_id=user_id, day=day)

    async def save(self, user_id: int, day: date, text: str) -> DayNotes:
        from app.ext.core.clock import utcnow

        notes = DayNotes(user_id=int(user_id), day=day, text=text, updated_at=utcnow())
        body = json.dumps(notes.as_json(), sort_keys=True, ensure_ascii=False).encode("utf-8")
        key = notes_key(user_id, day)
        try:
            await self._store.put(
                key,
                body,
                cache_key=hashlib.sha256(body).hexdigest(),
                content_type=NOTES_CONTENT_TYPE,
                metadata={"ep-kind": "episode-notes", "ep-day": day.isoformat()},
            )
        except TTSStorageError as error:
            raise EpisodeStorageError(f"could not store notes {key!r}: {error}") from error
        return notes


class MemoryNotesStore:
    """In-process notes store: deterministic, no disk, no network (tests/memory)."""

    def __init__(self) -> None:
        self.objects: dict[tuple[int, date], DayNotes] = {}
        self.puts: list[tuple[int, date]] = []

    async def load(self, user_id: int, day: date) -> DayNotes | None:
        return self.objects.get((int(user_id), day))

    async def save(self, user_id: int, day: date, text: str) -> DayNotes:
        from app.ext.core.clock import utcnow

        notes = DayNotes(user_id=int(user_id), day=day, text=text, updated_at=utcnow())
        self.objects[(int(user_id), day)] = notes
        self.puts.append((int(user_id), day))
        return notes


_default_store: NotesStore | None = None


def default_store(settings: ExtSettings | None = None) -> NotesStore:
    """The configured notes store (one instance per process; tests inject their own)."""
    global _default_store
    if _default_store is None:
        _default_store = ObjectNotesStore(settings=settings)
    return _default_store


def set_default_store(store: NotesStore | None) -> None:
    """Install the process-wide notes store (tests and the worker)."""
    global _default_store
    _default_store = store


def _notes_from_json(data: object, *, user_id: int, day: date) -> DayNotes | None:
    if not isinstance(data, Mapping):
        return None
    text = data.get("text")
    if not isinstance(text, str) or not text.strip():
        return None
    updated = data.get("updated_at")
    try:
        instant = datetime.fromisoformat(str(updated))
    except (TypeError, ValueError):
        instant = datetime.now(UTC)
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=UTC)
    return DayNotes(user_id=int(user_id), day=day, text=text, updated_at=instant)


def _iso(instant: datetime) -> str:
    resolved = instant if instant.tzinfo is not None else instant.replace(tzinfo=UTC)
    return resolved.astimezone(UTC).isoformat().replace("+00:00", "Z")


__all__ = [
    "NOTES_CONTENT_TYPE",
    "NOTES_VERSION",
    "DayNotes",
    "MemoryNotesStore",
    "NotesStore",
    "ObjectNotesStore",
    "default_store",
    "normalise_notes",
    "notes_key",
    "set_default_store",
]

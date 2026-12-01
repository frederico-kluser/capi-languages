"""Durable memory of the agentic tutor tools (ROADMAP §7 T3.1).

``readMemory`` / ``addMemory`` / ``rewriteAllMemory`` are adapted from
``pretzelai/openlingo`` (MIT — see ``THIRD_PARTY_NOTICES.txt`` item [3]).  In
OpenLingo they persist in a JSON store next to the agent; here they persist
behind a small :class:`MemoryStore` protocol so the storage can change without
touching a tool:

* :class:`JsonFileMemoryStore` — one JSON document per user under
  ``EP_TUTOR_MEMORY_DIR`` (default ``<repo>/.local/tutor``, git-ignored).  Writes
  are atomic (temp file + ``os.replace``) and serialised per user, so a crash
  never leaves a half-written memory file.  This is the default outside tests.
* :class:`InMemoryMemoryStore` — process-local, used by the suite and by
  ``EP_TUTOR_MEMORY_STORE=memory``.

**Why not a table?**  The canonical `ep` schema (§3.5) has no memory table, LLM
memories are *global per user* (AGENTS.md invariant) and §6.3 forbids this task
from editing ``app/ext/db/models.py`` or creating an ``ep_*`` migration.  A table
declared only in Python would exist in the SQLite test schema and never in
PostgreSQL (ADR-007 compares the migrated schema with the canonical SQL), so the
store is the extension's own state directory and the table is a reported seam —
see ``.work/roadmap/T3.1.md``.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from app.ext.core.clock import utcnow
from app.ext.core.settings import get_settings

#: Kinds a memory entry can have (mirrors the OpenLingo tool arguments).
MEMORY_KINDS: tuple[str, ...] = (
    "profile",
    "goal",
    "preference",
    "fact",
    "error_pattern",
)

#: How many entries one user keeps; the oldest are dropped past the cap.
MAX_MEMORIES = 200

#: Longest accepted entry (characters).  Memories are prompt material, not notes.
MAX_MEMORY_CHARS = 500

_ALLOWED_STORES = ("json", "memory")


class MemoryStoreError(RuntimeError):
    """The memory store cannot read or write its document."""


@dataclass(frozen=True, slots=True)
class MemoryEntry:
    """One durable memory of the learner."""

    content: str
    kind: str = "fact"
    created_at: str = ""

    def __post_init__(self) -> None:
        text = " ".join(str(self.content or "").split())
        if not text:
            raise MemoryStoreError("a memory entry cannot be empty")
        if len(text) > MAX_MEMORY_CHARS:
            raise MemoryStoreError(
                f"a memory entry is limited to {MAX_MEMORY_CHARS} characters, got {len(text)}"
            )
        if self.kind not in MEMORY_KINDS:
            raise MemoryStoreError(
                f"unknown memory kind {self.kind!r}; expected one of {MEMORY_KINDS}"
            )
        object.__setattr__(self, "content", text)
        if not self.created_at:
            object.__setattr__(self, "created_at", utcnow().isoformat().replace("+00:00", "Z"))

    def to_dict(self) -> dict[str, str]:
        return {"content": self.content, "kind": self.kind, "created_at": self.created_at}

    @classmethod
    def from_dict(cls, raw: Any) -> MemoryEntry:
        if not isinstance(raw, dict):
            raise MemoryStoreError("a stored memory entry must be a mapping")
        return cls(
            content=str(raw.get("content", "")),
            kind=str(raw.get("kind", "fact")),
            created_at=str(raw.get("created_at", "")),
        )


def normalise(entries: Iterable[MemoryEntry], *, limit: int = MAX_MEMORIES) -> list[MemoryEntry]:
    """Deduplicate (case-insensitive) and cap a list of entries, keeping order."""
    seen: set[str] = set()
    result: list[MemoryEntry] = []
    for entry in entries:
        key = entry.content.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(entry)
    return result[-limit:] if limit > 0 else []


@runtime_checkable
class MemoryStore(Protocol):
    """Durable memory of one user's tutor sessions."""

    async def load(self, user_id: int) -> list[MemoryEntry]: ...

    async def save(self, user_id: int, entries: Sequence[MemoryEntry]) -> None: ...


class InMemoryMemoryStore:
    """Process-local store (tests, ``EP_TUTOR_MEMORY_STORE=memory``)."""

    def __init__(self, entries: dict[int, list[MemoryEntry]] | None = None) -> None:
        self._entries: dict[int, list[MemoryEntry]] = {
            int(user): list(values) for user, values in (entries or {}).items()
        }
        self._lock = asyncio.Lock()

    async def load(self, user_id: int) -> list[MemoryEntry]:
        async with self._lock:
            return list(self._entries.get(int(user_id), ()))

    async def save(self, user_id: int, entries: Sequence[MemoryEntry]) -> None:
        async with self._lock:
            self._entries[int(user_id)] = list(entries)


class JsonFileMemoryStore:
    """One JSON document per user under ``root`` (durable, atomic writes)."""

    def __init__(self, root: Path | str | None = None) -> None:
        self._root = Path(root) if root is not None else default_memory_dir()
        self._locks: dict[int, asyncio.Lock] = {}

    @property
    def root(self) -> Path:
        return self._root

    def path_for(self, user_id: int) -> Path:
        return self._root / f"user-{int(user_id)}.json"

    def _lock_for(self, user_id: int) -> asyncio.Lock:
        return self._locks.setdefault(int(user_id), asyncio.Lock())

    async def load(self, user_id: int) -> list[MemoryEntry]:
        path = self.path_for(user_id)
        async with self._lock_for(user_id):
            if not path.is_file():
                return []
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as error:
                raise MemoryStoreError(f"cannot read {path}: {error}") from error
        raw_entries = payload.get("memories") if isinstance(payload, dict) else None
        if not isinstance(raw_entries, list):
            raise MemoryStoreError(f"{path} does not contain a 'memories' list")
        return [MemoryEntry.from_dict(item) for item in raw_entries]

    async def save(self, user_id: int, entries: Sequence[MemoryEntry]) -> None:
        path = self.path_for(user_id)
        payload = {
            "version": 1,
            "user_id": int(user_id),
            "updated_at": utcnow().isoformat().replace("+00:00", "Z"),
            "memories": [entry.to_dict() for entry in entries],
        }
        async with self._lock_for(user_id):
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
            try:
                temporary.write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                os.replace(temporary, path)
            except OSError as error:
                temporary.unlink(missing_ok=True)
                raise MemoryStoreError(f"cannot write {path}: {error}") from error


def store_mode() -> str:
    """Resolve the store backend (``EP_TUTOR_MEMORY_STORE``, env first).

    Follows the precedent of ``app.ext.tts.cache.store_mode``: the variable is
    read from ``os.environ`` because ``app/ext/core/settings.py`` is a shared seam
    this task must not edit (ROADMAP §6.3).  ``EP_TEST_MODE`` defaults to
    ``memory`` so the suite never writes to disk.
    """
    settings = get_settings()
    override = os.environ.get("EP_TUTOR_MEMORY_STORE", "").strip().lower()
    if not override:
        override = str(getattr(settings, "EP_TUTOR_MEMORY_STORE", "") or "").strip().lower()
    if not override:
        override = "memory" if settings.EP_TEST_MODE else "json"
    if override not in _ALLOWED_STORES:
        raise MemoryStoreError(
            f"unknown EP_TUTOR_MEMORY_STORE {override!r}; expected one of "
            f"{', '.join(_ALLOWED_STORES)}"
        )
    return override


def default_memory_dir() -> Path:
    """Directory of the JSON store (``EP_TUTOR_MEMORY_DIR`` or ``<repo>/.local/tutor``)."""
    override = os.environ.get("EP_TUTOR_MEMORY_DIR", "").strip()
    root = Path(override).expanduser() if override else get_settings().repo_root / ".local" / "tutor"
    return root


_store: MemoryStore | None = None


def memory_store(store: MemoryStore | None = None) -> MemoryStore:
    """Process-wide memory store, resolved from ``EP_TUTOR_MEMORY_STORE`` once."""
    global _store
    if store is not None:
        return store
    if _store is None:
        mode = store_mode()
        _store = InMemoryMemoryStore() if mode == "memory" else JsonFileMemoryStore()
    return _store


def set_memory_store(store: MemoryStore | None) -> None:
    """Install a store (tests and workers)."""
    global _store
    _store = store


__all__ = [
    "MAX_MEMORIES",
    "MAX_MEMORY_CHARS",
    "MEMORY_KINDS",
    "InMemoryMemoryStore",
    "JsonFileMemoryStore",
    "MemoryEntry",
    "MemoryStore",
    "MemoryStoreError",
    "default_memory_dir",
    "memory_store",
    "normalise",
    "set_memory_store",
    "store_mode",
]

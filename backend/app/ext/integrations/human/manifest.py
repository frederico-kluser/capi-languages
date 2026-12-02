"""Sidecar manifest of one human conversation (ROADMAP §7 T7.5).

The canonical ``ep`` schema has no human-conversation table (§3.5): a human upload is
a ``ep.voice_sessions`` row of ``kind='human_upload'`` plus its turns in
``ep.utterances``, exactly like a voice session.  What the schema cannot hold is the
*provenance* the privacy review needs: the consent confirmation, the source tool
(italki/Toastmasters/Episoden), the original filename and the ingestion state the
screen polls.

That object lives in the same object store as the audio (T3.4 store, §3.9):

    human/{user_id}/{session_id}/manifest.json

It is a sidecar, not a second source of truth: the session and the turns are the
database rows, the manifest only records how they came to be and how the
asynchronous ingestion is going.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from typing import Any

from app.ext.core.settings import ExtSettings
from app.ext.tts.cache import TTSStorageError, TTSStore, build_store

logger = logging.getLogger(__name__)

#: Prefix of every manifest key (§3.9 layout).
MANIFEST_PREFIX = "human"

#: Ingestion states of an uploaded recording (the UI shows them as progress).
STATUS_PENDING = "pending"
STATUS_INGESTING = "ingesting"
STATUS_INGESTED = "ingested"
STATUS_FAILED = "failed"

#: Ingest modes of a human session (§7 T7.5: form, transcript or recording).
MODE_FORM = "form"
MODE_TRANSCRIPT = "transcript"
MODE_AUDIO = "audio"
MODES: tuple[str, ...] = (MODE_FORM, MODE_TRANSCRIPT, MODE_AUDIO)


def manifest_key(user_id: int, session_id: str) -> str:
    """Object key of one human-session manifest."""
    return f"{MANIFEST_PREFIX}/{int(user_id)}/{session_id}/manifest.json"


@dataclass(frozen=True, slots=True)
class HumanManifest:
    """Provenance and ingestion state of one human conversation."""

    session_id: str
    user_id: int
    mode: str
    consent: bool
    consent_at: str | None
    status: str = STATUS_PENDING
    source: str | None = None
    context: str | None = None
    learner_speaker: str | None = None
    audio_utterance_id: str | None = None
    original_filename: str | None = None
    error: str | None = None
    counts: dict[str, int] = field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "user_id": int(self.user_id),
            "mode": self.mode,
            "consent": bool(self.consent),
            "consent_at": self.consent_at,
            "status": self.status,
            "source": self.source,
            "context": self.context,
            "learner_speaker": self.learner_speaker,
            "audio_utterance_id": self.audio_utterance_id,
            "original_filename": self.original_filename,
            "error": self.error,
            "counts": {str(key): int(value) for key, value in self.counts.items()},
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_mapping(cls, payload: dict[str, Any]) -> HumanManifest:
        counts = payload.get("counts")
        return cls(
            session_id=str(payload.get("session_id") or ""),
            user_id=int(payload.get("user_id") or 0),
            mode=str(payload.get("mode") or ""),
            consent=bool(payload.get("consent")),
            consent_at=payload.get("consent_at"),
            status=str(payload.get("status") or STATUS_PENDING),
            source=payload.get("source"),
            context=payload.get("context"),
            learner_speaker=payload.get("learner_speaker"),
            audio_utterance_id=payload.get("audio_utterance_id"),
            original_filename=payload.get("original_filename"),
            error=payload.get("error"),
            counts={str(key): int(value) for key, value in (counts or {}).items()}
            if isinstance(counts, dict)
            else {},
            created_at=str(payload.get("created_at") or ""),
            updated_at=str(payload.get("updated_at") or ""),
        )


class HumanManifestStore:
    """JSON sidecars over a :class:`~app.ext.tts.cache.TTSStore`."""

    def __init__(self, store: TTSStore) -> None:
        self._store = store

    @property
    def store(self) -> TTSStore:
        return self._store

    async def load(self, user_id: int, session_id: str) -> HumanManifest | None:
        """Read one manifest; a missing/corrupt sidecar is ``None`` (never a crash)."""
        key = manifest_key(user_id, session_id)
        try:
            raw = await self._store.get(key)
        except TTSStorageError:
            return None
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            logger.warning("human manifest %s is not valid JSON; ignoring it", key)
            return None
        if not isinstance(payload, dict):
            logger.warning("human manifest %s is not a JSON object; ignoring it", key)
            return None
        return HumanManifest.from_mapping(payload)

    async def save(self, manifest: HumanManifest) -> None:
        """Write one manifest (best effort: the database is the source of truth)."""
        key = manifest_key(manifest.user_id, manifest.session_id)
        payload = json.dumps(manifest.as_dict(), ensure_ascii=False, sort_keys=True).encode("utf-8")
        try:
            await self._store.put(
                key,
                payload,
                cache_key=hashlib.sha256(payload).hexdigest(),
                content_type="application/json",
                metadata={
                    "ep-user-id": str(manifest.user_id),
                    "ep-session-id": manifest.session_id,
                    "ep-human-mode": manifest.mode,
                    "ep-human-status": manifest.status,
                },
            )
        except TTSStorageError as error:  # pragma: no cover - storage outage is not fatal
            logger.warning("could not save human manifest %s: %s", key, error)

    async def aclose(self) -> None:
        await self._store.aclose()


def build_manifest_store(settings: ExtSettings | None = None) -> HumanManifestStore:
    """Build the configured object store (MinIO in production, memory in tests)."""
    return HumanManifestStore(build_store(settings))


_manifest_store: HumanManifestStore | None = None


def get_manifest_store() -> HumanManifestStore:
    """Process-wide store: the route writes and the worker reads the same object."""
    global _manifest_store
    if _manifest_store is None:
        _manifest_store = build_manifest_store()
    return _manifest_store


def set_manifest_store(store: HumanManifestStore | TTSStore | None) -> None:
    """Override the process-wide store (tests and the worker entrypoint)."""
    global _manifest_store
    if store is None:
        _manifest_store = None
    elif isinstance(store, HumanManifestStore):
        _manifest_store = store
    else:
        _manifest_store = HumanManifestStore(store)


__all__ = [
    "MANIFEST_PREFIX",
    "MODES",
    "MODE_AUDIO",
    "MODE_FORM",
    "MODE_TRANSCRIPT",
    "STATUS_FAILED",
    "STATUS_INGESTED",
    "STATUS_INGESTING",
    "STATUS_PENDING",
    "HumanManifest",
    "HumanManifestStore",
    "build_manifest_store",
    "get_manifest_store",
    "manifest_key",
    "set_manifest_store",
]

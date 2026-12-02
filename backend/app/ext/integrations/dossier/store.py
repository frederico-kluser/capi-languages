"""Period-addressed cache of the dossiers (ROADMAP §7 T7.5).

The dossier must be idempotent **by period**: asking again for the same week must
return the same document instead of re-collecting the evidence (and, more
importantly, instead of mixing a generation that happened mid-week with one that
happened later).  The cache is a JSON object in the same object store the rest of
the extension uses (T3.4's store, §3.9):

    dossiers/{user_id}/{period_key}.json

The envelope carries a ``schema_version`` and the ``generated_at`` instant;
:class:`~app.ext.integrations.dossier.schemas.DossierOut` is the payload, so the
Markdown/text exports are re-rendered from the cached document (never stored twice).
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from typing import Any

from app.ext.core.settings import ExtSettings
from app.ext.integrations.dossier.schemas import SCHEMA_VERSION, DossierOut
from app.ext.tts.cache import TTSStorageError, TTSStore, build_store

logger = logging.getLogger(__name__)

#: Prefix of every dossier object key (§3.9 layout).
DOSSIER_PREFIX = "dossiers"

#: Content type stored in the object metadata.
CONTENT_TYPE = "application/json"


def dossier_key(user_id: int, period_key: str) -> str:
    """Object key of one cached dossier (period-addressed, never overwritten in place)."""
    return f"{DOSSIER_PREFIX}/{int(user_id)}/{period_key}.json"


@dataclass(frozen=True, slots=True)
class DossierCacheEntry:
    """One cached generation: the document plus when it was produced."""

    period_key: str
    generated_at: str
    document: DossierOut

    def envelope(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "generated_at": self.generated_at,
            "document": self.document.model_dump(mode="json"),
        }


class DossierStore:
    """Document cache over a :class:`~app.ext.tts.cache.TTSStore`."""

    def __init__(self, store: TTSStore) -> None:
        self._store = store

    @property
    def store(self) -> TTSStore:
        return self._store

    async def get(self, user_id: int, period_key: str) -> DossierCacheEntry | None:
        """Read one cached dossier; a missing/corrupt object is "not cached"."""
        key = dossier_key(user_id, period_key)
        try:
            raw = await self._store.get(key)
        except TTSStorageError:
            return None
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            logger.warning("dossier cache object %s is not valid JSON; ignoring it", key)
            return None
        if not isinstance(payload, dict):
            logger.warning("dossier cache object %s is not a JSON object; ignoring it", key)
            return None
        if int(payload.get("schema_version") or 0) != SCHEMA_VERSION:
            logger.info("dossier cache object %s has another schema version; ignoring", key)
            return None
        generated_at = str(payload.get("generated_at") or "")
        document = payload.get("document")
        if not generated_at or not isinstance(document, dict):
            logger.warning("dossier cache object %s has no document; ignoring it", key)
            return None
        try:
            parsed = DossierOut.model_validate(document)
        except Exception:  # noqa: BLE001 - a corrupt cache is a cache miss
            logger.warning("dossier cache object %s is invalid; ignoring it", key, exc_info=True)
            return None
        return DossierCacheEntry(period_key=period_key, generated_at=generated_at, document=parsed)

    async def put(self, user_id: int, entry: DossierCacheEntry) -> None:
        """Store one generation; the write is a best effort (the answer still stands)."""
        key = dossier_key(user_id, entry.period_key)
        payload = json.dumps(entry.envelope(), ensure_ascii=False, sort_keys=True).encode("utf-8")
        try:
            await self._store.put(
                key,
                payload,
                cache_key=hashlib.sha256(payload).hexdigest(),
                content_type=CONTENT_TYPE,
                metadata={
                    "ep-user-id": str(int(user_id)),
                    "ep-period-key": entry.period_key,
                    "ep-dossier-schema": str(SCHEMA_VERSION),
                },
            )
        except TTSStorageError as error:  # pragma: no cover - storage outage is not fatal
            logger.warning("could not cache dossier %s: %s", entry.period_key, error)

    async def aclose(self) -> None:
        await self._store.aclose()


def build_dossier_store(settings: ExtSettings | None = None) -> DossierStore:
    """Build the configured object store (MinIO in production, memory in tests)."""
    return DossierStore(build_store(settings))


_dossier_store: DossierStore | None = None


def get_dossier_store() -> DossierStore:
    """Process-wide dossier cache (the routes and the tests share one object store)."""
    global _dossier_store
    if _dossier_store is None:
        _dossier_store = build_dossier_store()
    return _dossier_store


def set_dossier_store(store: DossierStore | TTSStore | None) -> None:
    """Override the process-wide cache (tests and the worker entrypoint)."""
    global _dossier_store
    if store is None:
        _dossier_store = None
    elif isinstance(store, DossierStore):
        _dossier_store = store
    else:
        _dossier_store = DossierStore(store)


__all__ = [
    "CONTENT_TYPE",
    "DOSSIER_PREFIX",
    "DossierCacheEntry",
    "DossierStore",
    "build_dossier_store",
    "dossier_key",
    "get_dossier_store",
    "set_dossier_store",
]

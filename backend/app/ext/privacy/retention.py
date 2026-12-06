"""Audio retention and "erase my audios" (ROADMAP §7 T9.2, ADR-006, §3.9).

Two operations over the same object store the rest of the extension uses
(:mod:`app.ext.tts.cache`) plus the two ``ep`` tables that carry an
``audio_s3_uri`` column (``ep.utterances`` and ``ep.word_game_answers``):

* :func:`run_retention` — the *daily* sweep: deletes the learner's **raw** audio
  older than ``EP_AUDIO_RETENTION_DAYS`` (90 by default, ADR-006) and clears the
  column.  The evidence survives (verbatim, metrics, CAPT JSON, FSRS history);
  only the voice bytes go, so the dossier, the audio clips of the cards and the
  progress panel keep working.
* :func:`erase_user_audio` — the "apagar meus áudios" callable behind
  ``DELETE /api/ext/privacy/audio``: every raw recording of one learner,
  regardless of age, erased on demand.

The raw/preserved split is the privacy policy, not an implementation detail, so
it lives in :data:`PRESERVED_FAMILIES` and is exposed verbatim by the API:

* **raw (deleted)**: ``utterances/`` (dialogue turns, human-conversation turns and
  pronunciation attempts all share this §3.9 layout) and the audio files of
  ``takes/`` (the learner's own review/studio/drill recordings);
* **preserved (never deleted by either call)**: the paid/generated reference
  audio of the cards, the word bank and the daily episode, the cached audio
  lines, the dossier documents and the human-conversation consent manifests.

How each side is enumerated differs on purpose:

* ``utterances/`` is **database-driven**: the age of a turn is the age of its
  row (``created_at``/``answered_at``), which is the same fact the evidence
  uses.  A store listing cannot tell a 100-day-old orphan from a fresh retry;
  the database can, and it also gives the row to clear.
* ``takes/`` has no ``ep`` table (T6.1 keeps JSON sidecars), so the sweep lists
  the family and uses the backend's ``last_modified``.  When the backend cannot
  tell the age of an object (the in-memory store) the object is left alone:
  "unknown" never means "expired".  The JSON sidecars are *not* audio and are
  never deleted by the sweep.

The sweep is idempotent: the second run finds no row older than the cutoff and
nothing to delete, so it reports zeros instead of duplicating work or touching
a preserved family.  The erase call is idempotent the same way.

The canonical trigger is ``daily.tick``, published by the ``scheduler`` service
(§3.3/§3.4): the callable is :func:`run_retention`, the worker group is ``audio_retention``
(:mod:`app.ext.privacy.worker`, registered in the §6.3 seam
``app.ext.workers.__main__.GROUPS``) and the CLI is
``python -m app.ext.privacy purge``; ``infra/backup`` ships the cron/unit that
runs it daily next to the backup.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core import config as ext_config
from app.ext.core.clock import utcnow
from app.ext.core.settings import ExtSettings, get_settings
from app.ext.db.models import SpokenCard, Utterance, WordGameAnswer, WordGameSession
from app.ext.db.session import session_scope
from app.ext.privacy.errors import PrivacyConfigurationError, PrivacyStoreError
from app.ext.tts.cache import StoredRef, TTSStorageError, TTSStore
from app.ext.verbatim.storage import object_key

logger = logging.getLogger(__name__)

#: Window used when neither the environment nor ``config/flags.yaml`` says one
#: (ADR-006: raw audio is kept for 90 days).
DEFAULT_RETENTION_DAYS = 90

#: Families of §3.9 object keys that hold a recording of the learner's voice.
RAW_PREFIXES: tuple[str, ...] = ("utterances/", "takes/")

#: Families of §3.9 objects that are paid/generated audio or provenance, and the
#: plain-Portuguese reason the screen shows next to each one (never deleted).
PRESERVED_FAMILIES: tuple[tuple[str, str], ...] = (
    ("cards/", "áudio de referência dos cards (gerado por TTS)"),
    ("words/", "áudio do banco de palavras (HVPT)"),
    ("scripts/", "falas do episódio diário (cache de TTS)"),
    ("episodes/", "MP3 e manifestos do episódio diário"),
    ("dossiers/", "dossiês do tutor humano (documento derivado)"),
    ("human/", "manifestos de consentimento das conversas humanas"),
)

PRESERVED_PREFIXES: tuple[str, ...] = tuple(prefix for prefix, _ in PRESERVED_FAMILIES)

#: Prefix of the learner's own recordings that the sweep ages out.
TAKE_PREFIX = "takes/"

#: The drill takes of T6.4 live under ``takes/drill-shadowing-<digest>-u<user>/``.
DRILL_TAKE_PREFIX = "drill-shadowing-"

#: A take's JSON sidecar is metadata, not audio, and survives the sweep.
_SIDECAR_SUFFIX = ".json"


# --------------------------------------------------------------------------- #
# Policy
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class RetentionPolicy:
    """The resolved retention window and its kill switch."""

    retention_days: int
    enabled: bool = True

    @classmethod
    def load(cls, settings: ExtSettings | None = None) -> RetentionPolicy:
        """Resolve the policy: explicit env setting, then flags.yaml, then ADR-006."""
        resolved = settings or get_settings()
        return cls(
            retention_days=_resolve_retention_days(resolved),
            enabled=bool(resolved.EP_AUDIO_RETENTION_ENABLED),
        )

    def cutoff(self, now: datetime | None = None) -> datetime:
        """Instant before which a raw recording is due for deletion."""
        return (now or utcnow()) - timedelta(days=self.retention_days)

    def as_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "retention_days": self.retention_days,
            "raw_prefixes": list(RAW_PREFIXES),
            "preserved_families": [
                {"prefix": prefix, "reason": reason} for prefix, reason in PRESERVED_FAMILIES
            ],
        }


def _resolve_retention_days(settings: ExtSettings) -> int:
    """``EP_AUDIO_RETENTION_DAYS`` (explicit) → ``flags.yaml`` → :data:`DEFAULT_RETENTION_DAYS`.

    The environment wins only when it was actually configured: the pydantic
    default of the field is 90, and silently overriding the canonical
    ``audio_retention_days`` key of ``config/flags.yaml`` with a default would
    make the generated configuration advisory instead of canonical.
    """
    if "EP_AUDIO_RETENTION_DAYS" in settings.model_fields_set:
        days = int(settings.EP_AUDIO_RETENTION_DAYS)
    else:
        canonical: object = None
        try:
            canonical = ext_config.flags().get("audio_retention_days")
        except ext_config.ConfigError:  # pragma: no cover - only a broken checkout
            canonical = None
        days = int(canonical) if isinstance(canonical, int) else DEFAULT_RETENTION_DAYS
    if days < 1:
        raise PrivacyConfigurationError(
            f"audio retention must be at least 1 day, got {days} (T9.2)"
        )
    return days


# --------------------------------------------------------------------------- #
# Key classification
# --------------------------------------------------------------------------- #
def is_preserved(key: str) -> bool:
    """True for a key of a family the policy never deletes."""
    return any(key.startswith(prefix) for prefix in PRESERVED_PREFIXES)


def is_raw(key: str) -> bool:
    """True for a key of a family that holds a recording of the learner's voice."""
    return any(key.startswith(prefix) for prefix in RAW_PREFIXES)


def is_take_audio(key: str) -> bool:
    """The audio files of ``takes/``; the JSON sidecars are metadata and survive."""
    return key.startswith(TAKE_PREFIX) and not key.endswith(_SIDECAR_SUFFIX)


def is_drill_take(key: str, user_id: int) -> bool:
    """True for a drill take whose key was scoped to ``user_id`` (T6.4 + T9.2)."""
    parts = key.split("/")
    if len(parts) < 2 or parts[0] != "takes":
        return False
    segment = parts[1]
    return segment.startswith(DRILL_TAKE_PREFIX) and segment.endswith(f"-u{int(user_id)}")


# --------------------------------------------------------------------------- #
# Plan and result
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class AudioTarget:
    """One object the sweep/erase must delete, with the row it belongs to."""

    key: str
    utterance_id: uuid.UUID | None = None
    answer_id: int | None = None


@dataclass(frozen=True, slots=True)
class RetentionPlan:
    """What one sweep would delete and clear (built before anything changes)."""

    cutoff: datetime
    retention_days: int
    enabled: bool
    targets: tuple[AudioTarget, ...]
    #: Raw objects examined to build the plan (diagnostics, not a limit).
    examined: int = 0
    #: Preserved-family objects seen and left alone (diagnostics).
    preserved: int = 0

    @property
    def empty(self) -> bool:
        return not self.targets

    @property
    def object_keys(self) -> tuple[str, ...]:
        return tuple(target.key for target in self.targets)

    def as_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "retention_days": self.retention_days,
            "cutoff": self.cutoff.isoformat(),
            "targets": len(self.targets),
            "utterances": sum(1 for target in self.targets if target.utterance_id is not None),
            "answers": sum(1 for target in self.targets if target.answer_id is not None),
            "keys": list(self.object_keys),
            "examined": self.examined,
            "preserved": self.preserved,
        }


@dataclass(frozen=True, slots=True)
class RetentionResult:
    """What one sweep (or erase) actually changed."""

    cutoff: datetime
    retention_days: int
    deleted_objects: int
    nulled_audio_uris: int
    enabled: bool = True

    @property
    def idempotent(self) -> bool:
        """True when a replayed call found nothing left to do."""
        return self.deleted_objects == 0 and self.nulled_audio_uris == 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "retention_days": self.retention_days,
            "cutoff": self.cutoff.isoformat(),
            "deleted_objects": self.deleted_objects,
            "nulled_audio_uris": self.nulled_audio_uris,
            "idempotent": self.idempotent,
        }


# --------------------------------------------------------------------------- #
# Store helpers
# --------------------------------------------------------------------------- #
async def _list(store: TTSStore, prefix: str) -> list[StoredRef]:
    try:
        return await store.list_objects(prefix)
    except TTSStorageError as error:
        raise PrivacyStoreError(f"could not list {prefix!r}: {error}") from error


async def _delete(store: TTSStore, key: str) -> bool:
    try:
        return await store.delete(key)
    except TTSStorageError as error:
        raise PrivacyStoreError(f"could not delete {key!r}: {error}") from error


# --------------------------------------------------------------------------- #
# Retention sweep
# --------------------------------------------------------------------------- #
async def build_retention_plan(
    session: AsyncSession,
    store: TTSStore,
    *,
    policy: RetentionPolicy | None = None,
    now: datetime | None = None,
) -> RetentionPlan:
    """The raw audio due for deletion at ``now`` (no side effect)."""
    resolved = policy or RetentionPolicy.load()
    cutoff = resolved.cutoff(now)
    if not resolved.enabled:
        return RetentionPlan(
            cutoff=cutoff,
            retention_days=resolved.retention_days,
            enabled=False,
            targets=(),
        )
    targets: dict[str, AudioTarget] = {}
    examined = 0
    preserved = 0

    rows = await session.execute(
        select(Utterance.id, Utterance.audio_s3_uri).where(
            Utterance.audio_s3_uri.is_not(None),
            Utterance.created_at < cutoff,
        )
    )
    for row_id, uri in rows.all():
        key = _raw_key(uri)
        if key is None:
            continue
        examined += 1
        targets.setdefault(key, AudioTarget(key=key, utterance_id=row_id))

    answers = await session.execute(
        select(WordGameAnswer.id, WordGameAnswer.audio_s3_uri).where(
            WordGameAnswer.audio_s3_uri.is_not(None),
            WordGameAnswer.answered_at < cutoff,
        )
    )
    for answer_id, uri in answers.all():
        key = _raw_key(uri)
        if key is None:
            continue
        examined += 1
        targets.setdefault(key, AudioTarget(key=key, answer_id=int(answer_id)))

    for ref in await _list(store, TAKE_PREFIX):
        if is_preserved(ref.key) or not is_take_audio(ref.key):
            # Metadata (the JSON sidecar) and any preserved family are not audio:
            # they are counted as preserved and never deleted.
            preserved += 1
            continue
        examined += 1
        if ref.last_modified is None or ref.last_modified >= cutoff:
            continue
        targets.setdefault(ref.key, AudioTarget(key=ref.key))

    return RetentionPlan(
        cutoff=cutoff,
        retention_days=resolved.retention_days,
        enabled=True,
        targets=tuple(targets.values()),
        examined=examined,
        preserved=preserved,
    )


async def apply_retention_plan(
    session: AsyncSession,
    store: TTSStore,
    plan: RetentionPlan,
) -> RetentionResult:
    """Delete the planned objects and clear their rows (idempotent replay)."""
    deleted = 0
    for target in plan.targets:
        if await _delete(store, target.key):
            deleted += 1
    cleared = 0
    utterance_ids = [target.utterance_id for target in plan.targets if target.utterance_id]
    if utterance_ids:
        result = await session.execute(
            update(Utterance)
            .where(Utterance.id.in_(utterance_ids))
            .values(audio_s3_uri=None)
        )
        cleared += int(getattr(result, "rowcount", 0) or 0)
    answer_ids = [target.answer_id for target in plan.targets if target.answer_id is not None]
    if answer_ids:
        result = await session.execute(
            update(WordGameAnswer)
            .where(WordGameAnswer.id.in_(answer_ids))
            .values(audio_s3_uri=None)
        )
        cleared += int(getattr(result, "rowcount", 0) or 0)
    await session.flush()
    logger.info(
        "audio retention before %s: deleted %d object(s), cleared %d uri(s)",
        plan.cutoff.isoformat(),
        deleted,
        cleared,
    )
    return RetentionResult(
        cutoff=plan.cutoff,
        retention_days=plan.retention_days,
        deleted_objects=deleted,
        nulled_audio_uris=cleared,
        enabled=plan.enabled,
    )


async def run_retention(
    *,
    now: datetime | None = None,
    store: TTSStore | None = None,
    policy: RetentionPolicy | None = None,
) -> RetentionResult:
    """The daily callable: plan and apply one sweep over the whole installation."""
    from app.ext.verbatim.storage import get_audio_store

    resolved_store = store or get_audio_store().store
    resolved_policy = policy or RetentionPolicy.load()
    async with session_scope() as session:
        plan = await build_retention_plan(
            session, resolved_store, policy=resolved_policy, now=now
        )
        return await apply_retention_plan(session, resolved_store, plan)


# --------------------------------------------------------------------------- #
# "Erase my audios"
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class UserAudioSummary:
    """How much raw audio of one learner the store holds right now."""

    user_id: int
    objects: int
    bytes: int

    def as_dict(self) -> dict[str, Any]:
        return {"user_id": self.user_id, "objects": self.objects, "bytes": self.bytes}


@dataclass(frozen=True, slots=True)
class UserEraseResult:
    """Outcome of one erase call (a replay reports zeros and ``already_empty``)."""

    user_id: int
    purged_at: datetime
    deleted_objects: int
    nulled_audio_uris: int
    retention_days: int

    @property
    def already_empty(self) -> bool:
        return self.deleted_objects == 0 and self.nulled_audio_uris == 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "purged_at": self.purged_at.isoformat(),
            "deleted_objects": self.deleted_objects,
            "nulled_audio_uris": self.nulled_audio_uris,
            "retention_days": self.retention_days,
            "already_empty": self.already_empty,
        }


async def user_audio_objects(
    session: AsyncSession,
    store: TTSStore,
    user_id: int,
) -> list[StoredRef]:
    """Every raw recording of ``user_id`` currently in the store, oldest key first."""
    found: dict[str, StoredRef] = {}
    for ref in await _list(store, f"utterances/{int(user_id)}/"):
        found[ref.key] = ref
    card_ids = {str(card_id) for card_id in await _owned_card_ids(session, user_id)}
    for ref in await _list(store, TAKE_PREFIX):
        parts = ref.key.split("/")
        if len(parts) < 2:
            continue
        segment = parts[1]
        if segment in card_ids or is_drill_take(ref.key, user_id):
            found[ref.key] = ref
    return sorted(found.values(), key=lambda ref: ref.key)


async def summarize_user_audio(
    session: AsyncSession,
    store: TTSStore,
    user_id: int,
) -> UserAudioSummary:
    """The counters of the privacy screen (objects and bytes of raw audio)."""
    refs = await user_audio_objects(session, store, user_id)
    return UserAudioSummary(
        user_id=int(user_id),
        objects=len(refs),
        bytes=sum(int(ref.size_bytes) for ref in refs),
    )


async def erase_user_audio(
    session: AsyncSession,
    store: TTSStore,
    user_id: int,
    *,
    now: datetime | None = None,
    policy: RetentionPolicy | None = None,
) -> UserEraseResult:
    """Erase every raw recording of one learner (idempotent, age-independent)."""
    resolved = policy or RetentionPolicy.load()
    instant = now or utcnow()
    refs = await user_audio_objects(session, store, user_id)
    deleted = 0
    for ref in refs:
        if await _delete(store, ref.key):
            deleted += 1
    result = await session.execute(
        update(Utterance)
        .where(
            Utterance.user_id == int(user_id),
            Utterance.audio_s3_uri.is_not(None),
        )
        .values(audio_s3_uri=None)
    )
    cleared = int(getattr(result, "rowcount", 0) or 0)
    answer_ids = (
        (
            await session.execute(
                select(WordGameAnswer.id)
                .join(WordGameSession, WordGameAnswer.session_id == WordGameSession.id)
                .where(
                    WordGameSession.user_id == int(user_id),
                    WordGameAnswer.audio_s3_uri.is_not(None),
                )
            )
        )
        .scalars()
        .all()
    )
    if answer_ids:
        result = await session.execute(
            update(WordGameAnswer)
            .where(WordGameAnswer.id.in_(list(answer_ids)))
            .values(audio_s3_uri=None)
        )
        cleared += int(getattr(result, "rowcount", 0) or 0)
    await session.flush()
    logger.info(
        "erase-my-audios of user %s: deleted %d object(s), cleared %d uri(s)",
        user_id,
        deleted,
        cleared,
    )
    return UserEraseResult(
        user_id=int(user_id),
        purged_at=instant,
        deleted_objects=deleted,
        nulled_audio_uris=cleared,
        retention_days=resolved.retention_days,
    )


# --------------------------------------------------------------------------- #
# Internals
# --------------------------------------------------------------------------- #
async def _owned_card_ids(session: AsyncSession, user_id: int) -> list[str]:
    rows = await session.execute(select(SpokenCard.id).where(SpokenCard.user_id == int(user_id)))
    return [str(card_id) for card_id in rows.scalars().all()]


def _raw_key(uri: object) -> str | None:
    """Object key of an ``audio_s3_uri`` that belongs to a raw family (else ``None``)."""
    key = object_key(str(uri or ""))
    if not key or not is_raw(key) or is_preserved(key):
        return None
    return key


__all__ = [
    "DEFAULT_RETENTION_DAYS",
    "DRILL_TAKE_PREFIX",
    "PRESERVED_FAMILIES",
    "PRESERVED_PREFIXES",
    "RAW_PREFIXES",
    "TAKE_PREFIX",
    "AudioTarget",
    "RetentionPlan",
    "RetentionPolicy",
    "RetentionResult",
    "UserAudioSummary",
    "UserEraseResult",
    "apply_retention_plan",
    "build_retention_plan",
    "erase_user_audio",
    "is_drill_take",
    "is_preserved",
    "is_raw",
    "is_take_audio",
    "run_retention",
    "summarize_user_audio",
    "user_audio_objects",
]

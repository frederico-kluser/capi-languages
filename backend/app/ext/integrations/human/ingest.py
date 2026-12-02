"""The human-conversation ingest path (ROADMAP §3.4 step 2, §7 T7.5).

A human conversation enters the **same cycle** as a voice session (§4): it becomes a
``ep.voice_sessions`` row of ``kind='human_upload'`` with learner turns in
``ep.utterances``, and then the existing workers do the rest.  There are three ways
in, and they differ only in where the turns come from:

``form`` / ``transcript`` (synchronous, offline)
    the route validates the payload, writes the session and its turns, marks the
    audit complete and publishes ``session.audit_complete``.  The v2 synthesizer
    (T6.3) then produces error nodes and cards exactly as it does for a voice
    session; the cards are tagged ``source='human_session'``;
``audio`` (asynchronous, diarised)
    the route stores the recording, writes a sentinel learner turn and publishes
    ``session.ended``.  The ``human_ingest`` worker (``session.ended`` consumer)
    diarises the recording, slices the learner's segments into per-turn WAVs, writes
    the turns and publishes ``utterance.recorded``; the existing verbatim, CAPT and
    audit workers then close the session, and the same v2 synthesizer runs.

This module owns the database writes and the payload validation.  It never commits
and never publishes: the caller owns the transaction and announces only after the
commit, so no consumer ever reads an event whose rows were rolled back.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core.clock import utcnow
from app.ext.db.models import Utterance, VoiceSession
from app.ext.integrations.human.diarization import (
    DiarizationResult,
    Diarizer,
    select_learner_speaker,
    wav_slice,
)
from app.ext.integrations.human.errors import (
    HumanNotFoundError,
    HumanPayloadError,
    HumanProviderError,
)
from app.ext.integrations.human.manifest import (
    MODE_AUDIO,
    MODE_FORM,
    MODE_TRANSCRIPT,
    STATUS_PENDING,
    HumanManifest,
    HumanManifestStore,
)
from app.ext.integrations.human.transcript import (
    SPEAKER_LEARNER,
    FormNotes,
    TranscriptTurn,
)
from app.ext.verbatim.metrics import compute_metrics, words_payload
from app.ext.verbatim.storage import UtteranceAudioStore

logger = logging.getLogger(__name__)

#: ``ep.voice_sessions.kind`` of a human conversation (§3.5).
KIND_HUMAN_UPLOAD = "human_upload"

#: ``ep.voice_sessions.engine`` of a human conversation: no voice engine drove it.
ENGINE_NONE = "none"

#: ``ep.voice_sessions.audit_status`` of a human session whose turns already exist.
AUDIT_COMPLETE = "complete"

#: ``ep.voice_sessions.audit_status`` of a recording waiting for the ingest worker.
AUDIT_PENDING = "pending"

#: Speaker label of the non-learner participants (§3.5 allows ``other``).
SPEAKER_OTHER = "other"

#: Event published after the synchronous paths (the v2 synthesizer's trigger, §3.7).
AUDIT_EVENT = "session.audit_complete"

#: Event published after the audio path (the ingest trigger + the audit start, §3.7).
ENDED_EVENT = "session.ended"


@dataclass(frozen=True, slots=True)
class HumanSessionRecord:
    """One created (or already existing) human session, ready to announce."""

    session_id: uuid.UUID
    user_id: int
    mode: str
    status: str
    created_at: datetime
    consent_at: datetime
    event: str
    payload: dict[str, Any]


@dataclass(frozen=True, slots=True)
class AudioIngestResult:
    """What one asynchronous ingest wrote (the worker publishes after the commit)."""

    session_id: uuid.UUID
    learner_speaker: str
    segments: int
    learner_turns: int
    other_turns: int
    learner_utterance_ids: tuple[uuid.UUID, ...]
    learner_audio_uris: tuple[str, ...] = ()


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.isoformat().replace("+00:00", "Z")


def _new_session(
    *,
    user_id: int,
    started_at: datetime,
    audit_status: str,
) -> VoiceSession:
    return VoiceSession(
        id=uuid.uuid4(),
        user_id=int(user_id),
        kind=KIND_HUMAN_UPLOAD,
        engine=ENGINE_NONE,
        persona=None,
        scenario=None,
        started_at=started_at,
        ended_at=started_at,
        audit_status=audit_status,
    )


def _manifest(
    *,
    session_id: uuid.UUID,
    user_id: int,
    mode: str,
    consent_at: datetime,
    source: str | None,
    context: str | None,
    learner_speaker: str | None = None,
    audio_utterance_id: str | None = None,
    original_filename: str | None = None,
    created_at: datetime,
) -> HumanManifest:
    return HumanManifest(
        session_id=str(session_id),
        user_id=int(user_id),
        mode=mode,
        consent=True,
        consent_at=_iso(consent_at),
        status=STATUS_PENDING,
        source=source,
        context=context,
        learner_speaker=learner_speaker,
        audio_utterance_id=audio_utterance_id,
        original_filename=original_filename,
        counts={},
        created_at=_iso(created_at) or "",
        updated_at=_iso(created_at) or "",
    )


async def create_form_session(
    session: AsyncSession,
    *,
    user_id: int,
    notes: FormNotes,
    consent_at: datetime | None = None,
    source: str | None = None,
    context: str | None = None,
    manifest_store: HumanManifestStore,
    now: datetime | None = None,
) -> HumanSessionRecord:
    """Create the session of a post-session form (text-only manual insight)."""
    created_at = now or utcnow()
    moment = consent_at or created_at
    row = _new_session(user_id=user_id, started_at=created_at, audit_status=AUDIT_COMPLETE)
    session.add(row)
    await session.flush()
    utterance = Utterance(
        session_id=row.id,
        user_id=int(user_id),
        turn_index=0,
        speaker=SPEAKER_LEARNER,
        transcript_verbatim=notes.as_text(),
    )
    session.add(utterance)
    await session.flush()
    await manifest_store.save(
        _manifest(
            session_id=row.id,
            user_id=user_id,
            mode=MODE_FORM,
            consent_at=moment,
            source=source,
            context=context,
            created_at=created_at,
        )
    )
    logger.info(
        "human session %s created from a post-session form (%d chars)",
        row.id,
        len(notes.as_text()),
    )
    return HumanSessionRecord(
        session_id=row.id,
        user_id=int(user_id),
        mode=MODE_FORM,
        status="ready",
        created_at=created_at,
        consent_at=moment,
        event=AUDIT_EVENT,
        payload={"session_id": str(row.id), "status": AUDIT_COMPLETE},
    )


async def create_transcript_session(
    session: AsyncSession,
    *,
    user_id: int,
    turns: tuple[TranscriptTurn, ...],
    consent_at: datetime | None = None,
    source: str | None = None,
    context: str | None = None,
    manifest_store: HumanManifestStore,
    now: datetime | None = None,
) -> HumanSessionRecord:
    """Create the session of a pasted conversation transcript (learner turns only)."""
    created_at = now or utcnow()
    moment = consent_at or created_at
    if not turns:
        raise HumanPayloadError("the transcript has no turns")
    row = _new_session(user_id=user_id, started_at=created_at, audit_status=AUDIT_COMPLETE)
    session.add(row)
    await session.flush()
    for index, turn in enumerate(turns):
        session.add(
            Utterance(
                session_id=row.id,
                user_id=int(user_id),
                turn_index=index,
                speaker=turn.speaker,
                transcript_verbatim=turn.text,
                duration_ms=turn.duration_ms,
            )
        )
    await session.flush()
    await manifest_store.save(
        _manifest(
            session_id=row.id,
            user_id=user_id,
            mode=MODE_TRANSCRIPT,
            consent_at=moment,
            source=source,
            context=context,
            created_at=created_at,
        )
    )
    logger.info(
        "human session %s created from a transcript (%d turns, %d learner)",
        row.id,
        len(turns),
        sum(1 for turn in turns if turn.speaker == SPEAKER_LEARNER),
    )
    return HumanSessionRecord(
        session_id=row.id,
        user_id=int(user_id),
        mode=MODE_TRANSCRIPT,
        status="ready",
        created_at=created_at,
        consent_at=moment,
        event=AUDIT_EVENT,
        payload={"session_id": str(row.id), "status": AUDIT_COMPLETE},
    )


async def create_audio_session(
    session: AsyncSession,
    *,
    user_id: int,
    wav: bytes,
    original_filename: str | None,
    learner_speaker: str | None,
    consent_at: datetime | None = None,
    source: str | None = None,
    context: str | None = None,
    manifest_store: HumanManifestStore,
    audio_store: UtteranceAudioStore,
    now: datetime | None = None,
) -> HumanSessionRecord:
    """Create the session of an uploaded recording and its sentinel learner turn.

    The recording is stored as-is under the session's audio prefix; the sentinel turn
    carries it so the audit tracker already sees a learner turn to wait for while the
    ``human_ingest`` worker diarises and slices it.  The sentinel is deleted by the
    worker once the real turns exist.
    """
    created_at = now or utcnow()
    moment = consent_at or created_at
    if not wav:
        raise HumanPayloadError("the uploaded recording is empty")
    row = _new_session(user_id=user_id, started_at=created_at, audit_status=AUDIT_PENDING)
    session.add(row)
    await session.flush()
    sentinel_id = uuid.uuid4()
    stored = await audio_store.save_wav(
        user_id=int(user_id),
        session_id=str(row.id),
        utterance_id=str(sentinel_id),
        wav=wav,
    )
    sentinel = Utterance(
        id=sentinel_id,
        session_id=row.id,
        user_id=int(user_id),
        turn_index=0,
        speaker=SPEAKER_LEARNER,
        audio_s3_uri=stored.uri,
        duration_ms=stored.duration_ms,
    )
    session.add(sentinel)
    await session.flush()
    await manifest_store.save(
        _manifest(
            session_id=row.id,
            user_id=user_id,
            mode=MODE_AUDIO,
            consent_at=moment,
            source=source,
            context=context,
            learner_speaker=(learner_speaker or "").strip() or None,
            audio_utterance_id=str(sentinel_id),
            original_filename=original_filename,
            created_at=created_at,
        )
    )
    logger.info(
        "human session %s created from a recording (%d bytes, %d ms)",
        row.id,
        len(wav),
        stored.duration_ms,
    )
    return HumanSessionRecord(
        session_id=row.id,
        user_id=int(user_id),
        mode=MODE_AUDIO,
        status="processing",
        created_at=created_at,
        consent_at=moment,
        event=ENDED_EVENT,
        payload={"session_id": str(row.id), "kind": KIND_HUMAN_UPLOAD},
    )


async def load_human_session(
    session: AsyncSession, session_id: uuid.UUID, *, user_id: int
) -> VoiceSession:
    """Load one human session, enforcing ownership (another learner is a 404)."""
    row = await session.get(VoiceSession, session_id)
    if row is None or int(row.user_id) != int(user_id) or row.kind != KIND_HUMAN_UPLOAD:
        raise HumanNotFoundError(f"unknown human session {session_id}")
    return row


async def load_manifest(
    session_id: uuid.UUID,
    *,
    user_id: int,
    manifest_store: HumanManifestStore,
) -> HumanManifest | None:
    """Read the sidecar manifest of a human session (not a source of truth)."""
    return await manifest_store.load(int(user_id), str(session_id))


def _turn_row(
    *,
    utterance_id: uuid.UUID | None = None,
    session_id: uuid.UUID,
    user_id: int,
    turn_index: int,
    speaker: str,
    text: str,
    duration_ms: int | None,
    audio_s3_uri: str | None,
    words: tuple[Any, ...],
    provider: str,
    model: str,
) -> Utterance:
    """Build one ``ep.utterances`` row plus the metrics payload of its timeline."""
    columns: dict[str, Any] | None = None
    words_json: dict[str, Any] | None = None
    if words:
        metrics = compute_metrics(list(words), duration_ms=duration_ms)
        columns = metrics.as_columns()
        words_json = words_payload(
            list(words),
            duration_ms=float(duration_ms or 0),
            metrics=metrics,
            provider=provider,
            model=model,
        )
    values: dict[str, Any] = {
        "session_id": session_id,
        "user_id": int(user_id),
        "turn_index": turn_index,
        "speaker": speaker,
        "transcript_verbatim": text,
        "duration_ms": duration_ms,
        "audio_s3_uri": audio_s3_uri,
        "words_json": words_json,
        "filler_count": None if columns is None else columns["filler_count"],
        "wpm": None if columns is None else columns["wpm"],
        "articulation_rate": None if columns is None else columns["articulation_rate"],
        "mean_length_run": None if columns is None else columns["mean_length_run"],
        "long_pause_count": None if columns is None else columns["long_pause_count"],
    }
    if utterance_id is not None:
        values["id"] = utterance_id
    return Utterance(**values)


async def ingest_audio_conversation(
    session: AsyncSession,
    *,
    voice: VoiceSession,
    manifest: HumanManifest,
    diarizer: Diarizer,
    audio_store: UtteranceAudioStore,
) -> AudioIngestResult:
    """Diarise the stored recording and write the per-speaker turns (no commit).

    The caller (``human_ingest`` worker) owns the transaction: the sentinel turn is
    deleted and the real turns are inserted atomically, so a retry after a failure
    never duplicates a turn.  The learner's segments are sliced into their own WAVs
    and stored through the same audio store as a voice turn (T4.2 contract).
    """
    if manifest.mode != MODE_AUDIO:
        raise HumanPayloadError(
            f"session {voice.id} was ingested as {manifest.mode!r}; the audio path is required"
        )
    sentinel_id = manifest.audio_utterance_id
    if not sentinel_id:
        raise HumanPayloadError(f"session {voice.id} has no audio sentinel turn")
    sentinel = await session.get(Utterance, uuid.UUID(str(sentinel_id)))
    if sentinel is None or sentinel.session_id != voice.id:
        raise HumanPayloadError(f"the sentinel turn of session {voice.id} does not exist")
    uri = sentinel.audio_s3_uri
    if not uri:
        raise HumanPayloadError(f"the sentinel turn of session {voice.id} has no audio")
    audio = await audio_store.load_wav(uri)
    result: DiarizationResult = await diarizer.diarize(audio)
    learner_speaker = select_learner_speaker(result, manifest.learner_speaker)

    await session.delete(sentinel)
    await session.flush()

    learner_ids: list[uuid.UUID] = []
    learner_uris: list[str] = []
    other_turns = 0
    for index, segment in enumerate(result.segments):
        is_learner = segment.speaker == learner_speaker
        audio_uri: str | None = None
        if is_learner:
            utterance_id = uuid.uuid4()
            try:
                excerpt = wav_slice(audio, segment.start_ms, segment.end_ms)
                stored = await audio_store.save_wav(
                    user_id=int(voice.user_id),
                    session_id=str(voice.id),
                    utterance_id=str(utterance_id),
                    wav=excerpt,
                )
                audio_uri = stored.uri
            except Exception as error:  # noqa: BLE001 - the transcript is still evidence
                logger.warning(
                    "could not slice learner segment %d of session %s: %s",
                    index,
                    voice.id,
                    error,
                )
            row = _turn_row(
                utterance_id=utterance_id,
                session_id=voice.id,
                user_id=int(voice.user_id),
                turn_index=index,
                speaker=SPEAKER_LEARNER,
                text=segment.text,
                duration_ms=segment.duration_ms,
                audio_s3_uri=audio_uri,
                words=segment.words,
                provider=getattr(diarizer, "provider", "assemblyai"),
                model=getattr(diarizer, "model", ""),
            )
            session.add(row)
            await session.flush()
            learner_ids.append(row.id)
            if audio_uri:
                learner_uris.append(audio_uri)
        else:
            other_turns += 1
            row = _turn_row(
                session_id=voice.id,
                user_id=int(voice.user_id),
                turn_index=index,
                speaker=SPEAKER_OTHER,
                text=segment.text,
                duration_ms=segment.duration_ms,
                audio_s3_uri=None,
                words=(),
                provider=getattr(diarizer, "provider", "assemblyai"),
                model=getattr(diarizer, "model", ""),
            )
            session.add(row)
            await session.flush()
    if not learner_ids:
        raise HumanProviderError(
            "the diarisation produced no learner segment; nothing to synthesize"
        )
    logger.info(
        "human session %s ingested: %d learner turn(s), %d other turn(s)",
        voice.id,
        len(learner_ids),
        other_turns,
    )
    return AudioIngestResult(
        session_id=voice.id,
        learner_speaker=learner_speaker,
        segments=len(result.segments),
        learner_turns=len(learner_ids),
        other_turns=other_turns,
        learner_utterance_ids=tuple(learner_ids),
        learner_audio_uris=tuple(learner_uris),
    )


async def learner_turns(session: AsyncSession, session_id: uuid.UUID) -> list[Utterance]:
    """The learner turns of one session, in turn order (status/progress routes)."""
    statement = (
        select(Utterance)
        .where(Utterance.session_id == session_id, Utterance.speaker == SPEAKER_LEARNER)
        .order_by(Utterance.turn_index.asc())
    )
    return list((await session.execute(statement)).scalars().all())


__all__ = [
    "AUDIT_COMPLETE",
    "AUDIT_EVENT",
    "AUDIT_PENDING",
    "ENDED_EVENT",
    "ENGINE_NONE",
    "KIND_HUMAN_UPLOAD",
    "AudioIngestResult",
    "HumanSessionRecord",
    "create_audio_session",
    "create_form_session",
    "create_transcript_session",
    "ingest_audio_conversation",
    "learner_turns",
    "load_human_session",
    "load_manifest",
]

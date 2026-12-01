"""One learner turn recorded: object store + ``ep.utterances`` + ``utterance.recorded``.

This is the backend half of the audio fork (ROADMAP T4.2, §3.4 steps 3–4).  The
voice-engine cuts each finished turn into a WAV and POSTs it to
``/internal/utterances``; this module turns that upload into exactly one row and
exactly one event.

Two rules drive the design:

* **One row per turn.**  ``ep.utterances`` has ``UNIQUE(session_id, turn_index,
  speaker)``, and the dialogue side (``POST /internal/sessions/{id}/turns``, T3.3)
  already writes the learner row of the same turn with ``transcript_stream``.
  The upload therefore *attaches* the audio to that row when it exists and
  creates it (without a dialogue transcript) when the audio arrives first.  The
  order of the two calls is irrelevant, and neither ever writes the other's
  columns.
* **The event comes after the commit.**  A consumer is a different process: it
  must not see ``utterance.recorded`` before the row it points at is visible.
  :func:`record_utterance` returns the record and
  :func:`publish_utterance_recorded` announces it once the session scope closed.

The upload is idempotent on ``(session, turn_index, speaker)``: a retried POST
finds the row with audio already attached, re-publishes the (idempotent) event and
reports ``created=False`` — it never writes a second row nor a second object.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.db.models import Utterance, VoiceSession
from app.ext.events import get_bus
from app.ext.verbatim.errors import VerbatimError, VerbatimNotFoundError
from app.ext.verbatim.storage import UtteranceAudioStore, get_audio_store

logger = logging.getLogger(__name__)

#: The event of §3.7 (producer: ``backend /internal/utterances``).
RECORDED_EVENT = "utterance.recorded"

#: Speakers of ``ep.utterances.speaker`` (§3.5).  Only the learner is forked today.
SPEAKER_LEARNER: Literal["learner", "tutor", "other"] = "learner"
SPEAKERS: tuple[str, ...] = ("learner", "tutor", "other")


@dataclass(frozen=True, slots=True)
class UtteranceUpload:
    """One WAV as the voice-engine sends it (metadata + bytes)."""

    session_id: uuid.UUID
    turn_index: int
    speaker: str
    wav: bytes


@dataclass(frozen=True, slots=True)
class UtteranceRecord:
    """Result of the upload: the row it wrote and what happened to it."""

    utterance_id: uuid.UUID
    session_id: uuid.UUID
    turn_index: int
    speaker: str
    audio_s3_uri: str
    duration_ms: int | None
    created: bool
    attached: bool

    @property
    def event_payload(self) -> dict[str, str]:
        """Payload of ``utterance.recorded`` (§3.7: id, session, speaker, uri)."""
        return {
            "utterance_id": str(self.utterance_id),
            "session_id": str(self.session_id),
            "speaker": self.speaker,
            "audio_s3_uri": self.audio_s3_uri,
        }


async def find_utterance(
    session: AsyncSession,
    *,
    session_id: uuid.UUID,
    turn_index: int,
    speaker: str,
) -> Utterance | None:
    """The row of one side of one turn (the unique key of §3.5)."""
    statement = select(Utterance).where(
        Utterance.session_id == session_id,
        Utterance.turn_index == turn_index,
        Utterance.speaker == speaker,
    )
    return (await session.execute(statement)).scalar_one_or_none()


async def record_utterance(
    session: AsyncSession,
    upload: UtteranceUpload,
    *,
    store: UtteranceAudioStore | None = None,
) -> UtteranceRecord:
    """Store the WAV, attach it to the turn row and return what to announce.

    The caller owns the transaction and **must** call
    :func:`publish_utterance_recorded` after it commits.
    """
    if upload.speaker not in SPEAKERS:
        raise VerbatimError(
            f"unknown speaker {upload.speaker!r}; §3.5 allows {list(SPEAKERS)}"
        )
    voice_session = await session.get(VoiceSession, upload.session_id)
    if voice_session is None:
        raise VerbatimNotFoundError(f"unknown voice session {upload.session_id}")
    audio_store = store or get_audio_store()

    row = await find_utterance(
        session,
        session_id=upload.session_id,
        turn_index=upload.turn_index,
        speaker=upload.speaker,
    )
    created = row is None
    if row is None:
        row = Utterance(
            session_id=upload.session_id,
            user_id=voice_session.user_id,
            turn_index=upload.turn_index,
            speaker=upload.speaker,
        )
        session.add(row)
        try:
            await session.flush()
        except IntegrityError:
            # A retried upload raced us: the unique key of §3.5 did its job.
            await session.rollback()
            row = await find_utterance(
                session,
                session_id=upload.session_id,
                turn_index=upload.turn_index,
                speaker=upload.speaker,
            )
            if row is None:  # pragma: no cover - the constraint implies a row
                raise
            created = False

    if row.audio_s3_uri:
        logger.info(
            "turn %s/%s/%s already has audio; re-announcing it",
            upload.session_id,
            upload.turn_index,
            upload.speaker,
        )
        return UtteranceRecord(
            utterance_id=row.id,
            session_id=row.session_id,
            turn_index=row.turn_index,
            speaker=row.speaker,
            audio_s3_uri=row.audio_s3_uri,
            duration_ms=row.duration_ms,
            created=created,
            attached=False,
        )

    stored = await audio_store.save_wav(
        user_id=voice_session.user_id,
        session_id=str(upload.session_id),
        utterance_id=str(row.id),
        wav=upload.wav,
    )
    row.audio_s3_uri = stored.uri
    if row.duration_ms is None:
        row.duration_ms = stored.duration_ms
    await session.flush()
    logger.info(
        "turn %s/%s/%s: %d ms of audio stored at %s",
        upload.session_id,
        upload.turn_index,
        upload.speaker,
        stored.duration_ms,
        stored.uri,
    )
    return UtteranceRecord(
        utterance_id=row.id,
        session_id=row.session_id,
        turn_index=row.turn_index,
        speaker=row.speaker,
        audio_s3_uri=stored.uri,
        duration_ms=row.duration_ms,
        created=created,
        attached=True,
    )


async def publish_utterance_recorded(record: UtteranceRecord) -> str:
    """Announce ``utterance.recorded`` (key = ``utterance_id``, §3.7).

    Called once the row is committed.  Repeating it is harmless: the bus
    deduplicates the same ``(event, key, payload)`` inside its window.
    """
    return await get_bus().publish(
        RECORDED_EVENT, str(record.utterance_id), record.event_payload
    )


__all__ = [
    "RECORDED_EVENT",
    "SPEAKERS",
    "SPEAKER_LEARNER",
    "UtteranceRecord",
    "UtteranceUpload",
    "find_utterance",
    "publish_utterance_recorded",
    "record_utterance",
]

"""Progress of one human conversation (ROADMAP §7 T7.5).

The upload form is asynchronous: the browser must be able to tell "recording
uploaded", "diarising", "transcribing", "analysing" and "ready" apart, and it must
never show a fabricated percentage.  Everything below is derived from committed
rows (``ep.utterances``, ``ep.session_insights``, ``ep.voice_sessions``) plus the
sidecar manifest: the database is the source of truth, the manifest only carries the
reason of a failure.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.db.models import SessionInsight, Utterance, VoiceSession
from app.ext.integrations.human.errors import HumanNotFoundError
from app.ext.integrations.human.ingest import KIND_HUMAN_UPLOAD, learner_turns
from app.ext.integrations.human.manifest import (
    MODE_AUDIO,
    STATUS_FAILED,
    STATUS_INGESTED,
    STATUS_INGESTING,
    STATUS_PENDING,
    HumanManifest,
    HumanManifestStore,
    get_manifest_store,
)
from app.ext.integrations.human.schemas import (
    HumanProgressOut,
    HumanSessionOut,
    HumanSessionStatus,
)

#: Version of the multimodal synthesizer document (T6.3); its row means "ready".
INSIGHTS_VERSION_V2 = 2


def _created_at(value: datetime | None) -> str | None:
    if value is None:
        return None
    try:
        return value.isoformat().replace("+00:00", "Z")
    except AttributeError:  # pragma: no cover - defensive for exotic drivers
        return str(value)


async def session_insights_ready(session: AsyncSession, session_id: uuid.UUID) -> bool:
    """True when the v2 synthesizer already persisted its document."""
    found = await session.scalar(
        select(SessionInsight.id).where(
            SessionInsight.session_id == session_id,
            SessionInsight.version == INSIGHTS_VERSION_V2,
        )
    )
    return found is not None


async def _turn_counts(session: AsyncSession, session_id: uuid.UUID) -> tuple[int, int, int]:
    """``(learner, transcribed, measured)`` counts of one session's real turns."""
    statement = select(
        func.count(Utterance.id),
        func.count(Utterance.transcript_verbatim),
        func.count(Utterance.azure_capt_json),
    ).where(Utterance.session_id == session_id, Utterance.speaker == "learner")
    row = (await session.execute(statement)).one()
    return int(row[0] or 0), int(row[1] or 0), int(row[2] or 0)


async def _other_turns(session: AsyncSession, session_id: uuid.UUID) -> int:
    total = await session.scalar(
        select(func.count(Utterance.id)).where(
            Utterance.session_id == session_id, Utterance.speaker == "other"
        )
    )
    return int(total or 0)


def derive_status(
    *,
    mode: str,
    manifest: HumanManifest | None,
    learner_total: int,
    learner_transcribed: int,
    insights_ready: bool,
) -> HumanSessionStatus:
    """Map the persisted state to the lifecycle the screen shows."""
    if insights_ready:
        return "ready"
    if manifest is not None and manifest.status == STATUS_FAILED:
        return "failed"
    if mode == MODE_AUDIO:
        if manifest is None:
            return "transcribing" if learner_transcribed < learner_total else "analyzing"
        if manifest.status == STATUS_PENDING:
            return "queued"
        if manifest.status == STATUS_INGESTING:
            return "processing"
        if manifest.status == STATUS_INGESTED:
            if learner_transcribed < learner_total:
                return "transcribing"
            return "analyzing"
    return "analyzing"


async def load_status(
    session: AsyncSession,
    *,
    session_id: uuid.UUID,
    user_id: int,
    manifest_store: HumanManifestStore | None = None,
) -> HumanSessionOut:
    """Compose the wire status of one human session (ownership enforced)."""
    row = await session.get(VoiceSession, session_id)
    if row is None or int(row.user_id) != int(user_id) or row.kind != KIND_HUMAN_UPLOAD:
        raise HumanNotFoundError(f"unknown human session {session_id}")
    store = manifest_store or get_manifest_store()
    manifest = await store.load(int(user_id), str(session_id))
    mode = manifest.mode if manifest is not None else "form"
    turns = await learner_turns(session, session_id)
    sentinel = str(manifest.audio_utterance_id) if manifest and manifest.audio_utterance_id else ""
    real_turns = [turn for turn in turns if str(turn.id) != sentinel]
    learner_total = len(real_turns)
    transcribed = sum(1 for turn in real_turns if turn.transcript_verbatim)
    measured = sum(1 for turn in real_turns if turn.azure_capt_json is not None)
    ready = await session_insights_ready(session, session_id)
    status = derive_status(
        mode=mode,
        manifest=manifest,
        learner_total=learner_total,
        learner_transcribed=transcribed,
        insights_ready=ready,
    )
    return HumanSessionOut(
        session_id=row.id,
        mode=mode,  # type: ignore[arg-type]
        status=status,
        progress=HumanProgressOut(
            learner_turns=learner_total,
            transcribed_turns=transcribed,
            measured_turns=measured,
            other_turns=await _other_turns(session, session_id),
            insights_ready=ready,
        ),
        error=None if manifest is None else manifest.error,
        source=None if manifest is None else manifest.source,
        learner_speaker=None if manifest is None else manifest.learner_speaker,
        consent=True if manifest is None else bool(manifest.consent),
        created_at=_created_at(row.started_at),
        audit_status=row.audit_status,
    )


__all__ = ["INSIGHTS_VERSION_V2", "derive_status", "load_status", "session_insights_ready"]

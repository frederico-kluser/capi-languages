"""The ``human_ingest`` worker: diarise an uploaded human conversation (§7 T7.5).

A human conversation recorded outside the app is the one path that needs a worker:
the route stores the recording and publishes ``session.ended``; this group consumes
that same event (the session **is** over — it happened in the real world) and:

1. reads the sidecar manifest the route wrote (consent, mode, learner speaker);
2. diarises the recording with AssemblyAI ``speaker_labels`` (T4.2 profile);
3. writes only the learner's segments as ``speaker='learner'`` turns — each one a
   sliced WAV, a verbatim transcript and its measured metrics — and the other
   speaker's segments as context turns without audio;
4. deletes the sentinel turn, commits, and publishes one ``utterance.recorded`` per
   learner turn.  The existing verbatim and CAPT workers then re-announce/measure
   the turns, the audit tracker closes the session and the v2 synthesizer produces
   the cards with ``source='human_session'``.

Regular voice sessions publish ``session.ended`` too: the handler ignores every
session whose ``kind`` is not ``human_upload`` without calling any provider, and a
form/transcript session (already ingested synchronously) is ignored as well.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime

from app.ext.core.clock import utcnow
from app.ext.db.models import VoiceSession
from app.ext.db.session import session_scope
from app.ext.events import Envelope, get_bus
from app.ext.integrations.human.diarization import Diarizer, get_diarizer
from app.ext.integrations.human.errors import (
    HumanConsentError,
    HumanIngestError,
)
from app.ext.integrations.human.ingest import (
    KIND_HUMAN_UPLOAD,
    AudioIngestResult,
    ingest_audio_conversation,
)
from app.ext.integrations.human.manifest import (
    MODE_AUDIO,
    STATUS_FAILED,
    STATUS_INGESTED,
    STATUS_INGESTING,
    HumanManifest,
    HumanManifestStore,
    get_manifest_store,
)
from app.ext.verbatim.storage import UtteranceAudioStore, get_audio_store

logger = logging.getLogger(__name__)

#: Worker group registered in ``app.ext.workers.__main__.GROUPS`` (§6.3 seam).
GROUP = "human_ingest"

#: The event this group consumes: the session is already over in the real world.
EVENTS: tuple[str, ...] = ("session.ended",)

#: The event this worker produces per learner turn (the T4.2 contract).
RECORDED_EVENT = "utterance.recorded"


@dataclass(frozen=True, slots=True)
class HumanIngestOutcome:
    """What one delivery of ``session.ended`` produced."""

    session_id: str
    mode: str
    status: str
    reason: str
    learner_speaker: str = ""
    segments: int = 0
    learner_turns: int = 0
    other_turns: int = 0
    published: int = 0


def _payload_session_id(envelope: Envelope) -> uuid.UUID | None:
    try:
        return uuid.UUID(str((envelope.payload or {}).get("session_id", "")).strip())
    except (TypeError, ValueError):
        return None


async def _load_voice(session_id: uuid.UUID) -> VoiceSession | None:
    async with session_scope() as session:
        return await session.get(VoiceSession, session_id)


def _save_manifest(
    manifest: HumanManifest,
    *,
    status: str,
    error: str | None = None,
    counts: dict[str, int] | None = None,
    learner_speaker: str | None = None,
    now: datetime | None = None,
) -> HumanManifest:
    moment = now or utcnow()
    updated = HumanManifest(
        session_id=manifest.session_id,
        user_id=manifest.user_id,
        mode=manifest.mode,
        consent=manifest.consent,
        consent_at=manifest.consent_at,
        status=status,
        source=manifest.source,
        context=manifest.context,
        learner_speaker=learner_speaker or manifest.learner_speaker,
        audio_utterance_id=manifest.audio_utterance_id,
        original_filename=manifest.original_filename,
        error=error,
        counts=dict(counts or {}),
        created_at=manifest.created_at,
        updated_at=moment.isoformat().replace("+00:00", "Z"),
    )
    return updated


async def _publish_turns(result: AudioIngestResult) -> int:
    """Announce ``utterance.recorded`` for every learner turn (after the commit)."""
    bus = get_bus()
    published = 0
    for index, utterance_id in enumerate(result.learner_utterance_ids):
        uri = result.learner_audio_uris[index] if index < len(result.learner_audio_uris) else ""
        await bus.publish(
            RECORDED_EVENT,
            str(utterance_id),
            {
                "utterance_id": str(utterance_id),
                "session_id": str(result.session_id),
                "speaker": "learner",
                "audio_s3_uri": uri,
            },
        )
        published += 1
    return published


async def ingest(
    session_id: uuid.UUID,
    *,
    diarizer: Diarizer | None = None,
    audio_store: UtteranceAudioStore | None = None,
    manifest_store: HumanManifestStore | None = None,
) -> HumanIngestOutcome:
    """Run the asynchronous ingest of one human conversation (idempotent)."""
    voice = await _load_voice(session_id)
    if voice is None:
        logger.error("human_ingest: session %s does not exist; nothing to ingest", session_id)
        return HumanIngestOutcome(
            session_id=str(session_id), mode="", status="missing", reason="missing"
        )
    if voice.kind != KIND_HUMAN_UPLOAD:
        return HumanIngestOutcome(
            session_id=str(session_id),
            mode="",
            status="ignored",
            reason="not_human",
        )
    manifests = manifest_store or get_manifest_store()
    manifest = await manifests.load(int(voice.user_id), str(session_id))
    if manifest is None:
        logger.error(
            "human_ingest: session %s has no manifest; cannot diarise without consent "
            "and mode (the route always writes one)",
            session_id,
        )
        return HumanIngestOutcome(
            session_id=str(session_id), mode="", status="missing", reason="no_manifest"
        )
    if manifest.mode != MODE_AUDIO:
        return HumanIngestOutcome(
            session_id=str(session_id),
            mode=manifest.mode,
            status="ignored",
            reason="not_audio",
        )
    if not manifest.consent:
        raise HumanConsentError(
            f"human session {session_id} has no recorded consent; refusing to diarise"
        )
    if manifest.status == STATUS_INGESTED:
        logger.info("human_ingest: session %s was already ingested; re-announcing", session_id)
        return HumanIngestOutcome(
            session_id=str(session_id),
            mode=manifest.mode,
            status="already_ingested",
            reason="already_ingested",
        )
    updated = _save_manifest(manifest, status=STATUS_INGESTING)
    await manifests.save(updated)
    store = audio_store or get_audio_store()
    provider = diarizer or get_diarizer()
    try:
        async with session_scope() as session:
            row = await session.get(VoiceSession, session_id, populate_existing=True)
            if row is None:
                raise HumanIngestError(f"human session {session_id} disappeared during ingest")
            result = await ingest_audio_conversation(
                session, voice=row, manifest=manifest, diarizer=provider, audio_store=store
            )
    except Exception as error:  # noqa: BLE001 - the manifest must record the failure
        logger.warning("human_ingest: session %s failed: %s", session_id, error)
        failed = _save_manifest(
            manifest,
            status=STATUS_FAILED,
            error=f"{type(error).__name__}: {error}",
        )
        await manifests.save(failed)
        raise
    published = await _publish_turns(result)
    ingested = _save_manifest(
        manifest,
        status=STATUS_INGESTED,
        counts={
            "segments": result.segments,
            "learner_turns": result.learner_turns,
            "other_turns": result.other_turns,
        },
        learner_speaker=result.learner_speaker,
    )
    await manifests.save(ingested)
    logger.info(
        "human_ingest: session %s ingested %d learner turn(s) and published %d event(s)",
        session_id,
        result.learner_turns,
        published,
    )
    return HumanIngestOutcome(
        session_id=str(session_id),
        mode=manifest.mode,
        status="ingested",
        reason="ingested",
        learner_speaker=result.learner_speaker,
        segments=result.segments,
        learner_turns=result.learner_turns,
        other_turns=result.other_turns,
        published=published,
    )


async def handle(
    envelope: Envelope,
    *,
    diarizer: Diarizer | None = None,
    audio_store: UtteranceAudioStore | None = None,
    manifest_store: HumanManifestStore | None = None,
) -> HumanIngestOutcome:
    """Consume one ``session.ended`` (the group's handler, §6.3 seam)."""
    if envelope.event not in EVENTS:
        logger.warning("human_ingest ignored unexpected event %r", envelope.event)
        return HumanIngestOutcome(
            session_id="", mode="", status="ignored", reason="unexpected_event"
        )
    session_id = _payload_session_id(envelope)
    if session_id is None:
        logger.error(
            "human_ingest: session.ended without a usable session_id: %s", envelope.payload
        )
        return HumanIngestOutcome(session_id="", mode="", status="missing", reason="bad_payload")
    return await ingest(
        session_id,
        diarizer=diarizer,
        audio_store=audio_store,
        manifest_store=manifest_store,
    )


__all__ = [
    "EVENTS",
    "GROUP",
    "RECORDED_EVENT",
    "HumanIngestOutcome",
    "handle",
    "ingest",
]

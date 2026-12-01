"""The ``capt`` worker: ``utterance.verbatim_ready`` → acoustic evidence (T5.1).

Track 2 of the ROADMAP (§3.4 step 6, §6.7) assesses every learner turn off the
dialogue path:

    utterance.verbatim_ready ─► load the WAV + the validated verbatim
        ─► Azure pronunciation assessment (plan locale + the en-US prosody pass)
        ─► UPDATE ep.utterances.azure_capt_json
        ─► utterance.capt_ready

Guarantees this module implements, and its tests assert:

* **No reference, no CAPT.**  The spontaneous pass grades the turn against
  ``transcript_verbatim`` (T4.2) — never against the dialogue ``transcript_stream``
  (principle P4).  A turn whose verbatim is empty/absent is skipped with a log
  line; retrying would not create evidence.
* **Publish after commit.**  ``utterance.capt_ready`` is published only after the
  transaction that wrote ``azure_capt_json`` committed, so a consumer that reacts
  to the event always reads the row it announces (§3.7).
* **Idempotent.**  The update is conditional on ``azure_capt_json IS NULL``; a
  duplicate delivery re-announces the ready event without a second provider call or
  a second billing row (the bus deduplicates identical payloads).
* **Retry-friendly.**  Provider failures propagate, so the bus retries (3 attempts)
  and finally dead-letters the envelope.  A missing row, missing audio, empty
  verbatim, no-speech recognition or a budget refusal is *not* retried: none of
  them can heal.
* **Free tier first.**  The budget gate runs before the paid request; the worker
  never starts a request the F0 allowance cannot cover (§2.5, T5.1).
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any, cast

from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.capt import normalize
from app.ext.capt.azure import (
    ENGINE,
    MODE_SPONTANEOUS,
    AzureAssessment,
    AzureSpeechClient,
    CaptAudioError,
    CaptBudget,
    CaptBudgetError,
    CaptConfigurationError,
    CaptNoSpeechError,
    build_client,
    ensure_capt_budget,
    record_capt_usage,
    reference_words_from_payload,
    segment_wav,
)
from app.ext.db.models import Utterance
from app.ext.db.session import session_scope
from app.ext.events import Envelope, get_bus
from app.ext.verbatim.storage import UtteranceAudioStore, get_audio_store

logger = logging.getLogger(__name__)

#: Worker group registered in ``app.ext.workers.__main__.GROUPS`` (§6.3 seam).
GROUP = "capt"

#: The event this group consumes (§3.7: ``capt`` is a consumer of verbatim_ready).
EVENTS: tuple[str, ...] = ("utterance.verbatim_ready",)

#: The event this worker produces (§3.7: key ``utterance_id:engine``).
READY_EVENT = "utterance.capt_ready"


@dataclass(frozen=True, slots=True)
class UtteranceSnapshot:
    """The fields of one turn the worker needs (read in its own transaction)."""

    utterance_id: uuid.UUID
    session_id: uuid.UUID
    user_id: int
    audio_s3_uri: str | None
    duration_ms: int | None
    transcript_verbatim: str | None
    words_json: dict[str, Any] | None
    azure_capt_json: dict[str, Any] | None


@dataclass(frozen=True, slots=True)
class CaptOutcome:
    """What one delivery of ``utterance.verbatim_ready`` produced."""

    utterance_id: str
    session_id: str
    updated: bool
    reason: str
    requests: int = 0
    usage_ids: tuple[int, ...] = ()
    published: bool = False


def _payload_ids(envelope: Envelope) -> tuple[uuid.UUID | None, str]:
    """Read ``utterance_id``/``session_id`` from the event payload (§3.7)."""
    payload = envelope.payload or {}
    raw_id = str(payload.get("utterance_id", "")).strip()
    session_id = str(payload.get("session_id", "")).strip()
    if not raw_id:
        return None, session_id
    try:
        return uuid.UUID(raw_id), session_id
    except ValueError:
        return None, session_id


async def load_snapshot(
    session: AsyncSession, utterance_id: uuid.UUID
) -> UtteranceSnapshot | None:
    """Read the turn in its own transaction (no provider call inside it).

    ``populate_existing`` is deliberate: the idempotency check must observe what a
    previous delivery **committed**, not a stale identity-mapped instance.
    """
    statement = (
        select(Utterance)
        .where(Utterance.id == utterance_id)
        .execution_options(populate_existing=True)
    )
    row = (await session.execute(statement)).scalar_one_or_none()
    if row is None:
        return None
    return UtteranceSnapshot(
        utterance_id=row.id,
        session_id=row.session_id,
        user_id=row.user_id,
        audio_s3_uri=row.audio_s3_uri,
        duration_ms=row.duration_ms,
        transcript_verbatim=row.transcript_verbatim,
        words_json=cast(dict[str, Any] | None, row.words_json),
        azure_capt_json=cast(dict[str, Any] | None, row.azure_capt_json),
    )


def planned_seconds(audio: bytes, *, client: AzureSpeechClient) -> float:
    """Audio seconds this turn will bill (budget gate, before paying)."""
    segments = segment_wav(audio)
    passes = len(client.pass_specs())
    total_ms = sum(segment.end_ms - segment.start_ms for segment in segments)
    return total_ms / 1000.0 * passes


async def assess_snapshot(
    snapshot: UtteranceSnapshot,
    audio: bytes,
    *,
    client: AzureSpeechClient,
) -> AzureAssessment:
    """Run the spontaneous assessment (the slow part, outside any transaction)."""
    if not snapshot.audio_s3_uri:
        raise CaptNoSpeechError(f"utterance {snapshot.utterance_id} has no audio")
    reference = str(snapshot.transcript_verbatim or "").strip()
    if not reference:
        raise CaptNoSpeechError(f"utterance {snapshot.utterance_id} has no verbatim")
    return await client.assess(
        audio,
        reference_text=reference,
        mode=MODE_SPONTANEOUS,
        reference_words=reference_words_from_payload(snapshot.words_json),
    )


async def persist_capt(
    session: AsyncSession,
    snapshot: UtteranceSnapshot,
    evidence: dict[str, Any],
    assessment: AzureAssessment,
    budget: CaptBudget,
) -> tuple[bool, tuple[int, ...]]:
    """Write the evidence and its usage rows **only if** the row has none yet.

    Returns ``(updated, usage_ids)``.  ``updated`` is ``False`` when another
    delivery won the race — then nothing is written and nothing is billed (the
    provider call already happened, but a duplicate delivery is bus-level rare and
    re-announcing is what matters).
    """
    statement = (
        update(Utterance)
        .where(
            Utterance.id == snapshot.utterance_id,
            Utterance.azure_capt_json.is_(None),
        )
        .values(azure_capt_json=evidence)
    )
    result = cast(CursorResult[Any], await session.execute(statement))
    if result.rowcount != 1:
        logger.info(
            "utterance %s already has CAPT evidence; nothing to write",
            snapshot.utterance_id,
        )
        return False, ()
    usage_ids = await record_capt_usage(
        assessment,
        budget=budget,
        session_id=snapshot.session_id,
        session=session,
    )
    return True, usage_ids


async def publish_capt_ready(utterance_id: uuid.UUID, session_id: uuid.UUID) -> bool:
    """Announce ``utterance.capt_ready`` after the row is committed (§3.7)."""
    await get_bus().publish(
        READY_EVENT,
        f"{utterance_id}:{ENGINE}",
        {
            "utterance_id": str(utterance_id),
            "session_id": str(session_id),
            "engine": ENGINE,
        },
    )
    return True


async def handle(
    envelope: Envelope,
    *,
    client: AzureSpeechClient | None = None,
    store: UtteranceAudioStore | None = None,
) -> CaptOutcome:
    """Consume one ``utterance.verbatim_ready`` (the group's handler, §6.3).

    The provider and the store are injectable so the suite never touches the
    network; the worker entrypoint calls it with ``envelope`` only.
    """
    utterance_id, wire_session_id = _payload_ids(envelope)
    if utterance_id is None:
        logger.error("utterance.verbatim_ready without a usable utterance_id: %s", envelope.payload)
        return CaptOutcome(
            utterance_id="", session_id=wire_session_id, updated=False, reason="bad_payload"
        )
    try:
        provider = client or build_client()
    except CaptConfigurationError as error:
        logger.error("capt: provider not configured: %s", error)
        return CaptOutcome(
            utterance_id=str(utterance_id),
            session_id=wire_session_id,
            updated=False,
            reason="not_configured",
        )
    audio_store = store or get_audio_store()

    async with session_scope() as session:
        snapshot = await load_snapshot(session, utterance_id)
        if snapshot is None:
            logger.error(
                "utterance %s of event %s does not exist; nothing to assess",
                utterance_id,
                envelope.id,
            )
            return CaptOutcome(
                utterance_id=str(utterance_id),
                session_id=wire_session_id,
                updated=False,
                reason="missing",
            )
        if snapshot.audio_s3_uri is None:
            logger.warning(
                "utterance %s has no audio (only a dialogue transcript); the CAPT "
                "track has no evidence to produce (T5.1)",
                utterance_id,
            )
            return CaptOutcome(
                utterance_id=str(utterance_id),
                session_id=str(snapshot.session_id),
                updated=False,
                reason="no_audio",
            )
        if not str(snapshot.transcript_verbatim or "").strip():
            logger.warning(
                "utterance %s has no validated verbatim; spontaneous CAPT has no "
                "reference text (T5.1)",
                utterance_id,
            )
            return CaptOutcome(
                utterance_id=str(utterance_id),
                session_id=str(snapshot.session_id),
                updated=False,
                reason="no_verbatim",
            )
        done = snapshot.azure_capt_json is not None

    if done:
        # The row is committed; re-announcing heals a delivery whose publish was lost.
        logger.info("utterance %s already has CAPT evidence; re-announcing", utterance_id)
        await publish_capt_ready(utterance_id, snapshot.session_id)
        return CaptOutcome(
            utterance_id=str(utterance_id),
            session_id=str(snapshot.session_id),
            updated=False,
            reason="already_done",
            published=True,
        )

    audio = await audio_store.load_wav(snapshot.audio_s3_uri or "")
    try:
        needed = planned_seconds(audio, client=provider)
    except CaptAudioError as error:
        logger.error("capt: unusable audio for utterance %s: %s", utterance_id, error)
        return CaptOutcome(
            utterance_id=str(utterance_id),
            session_id=str(snapshot.session_id),
            updated=False,
            reason="bad_audio",
        )
    async with session_scope() as session:
        try:
            budget = await ensure_capt_budget(needed, session=session)
        except CaptBudgetError as error:
            logger.warning("capt: budget refuses utterance %s: %s", utterance_id, error)
            return CaptOutcome(
                utterance_id=str(utterance_id),
                session_id=str(snapshot.session_id),
                updated=False,
                reason="budget_refused",
                requests=0,
            )
    started = time.monotonic()
    try:
        assessment = await assess_snapshot(snapshot, audio, client=provider)
    except CaptNoSpeechError as error:
        logger.warning("capt: no evidence for utterance %s: %s", utterance_id, error)
        return CaptOutcome(
            utterance_id=str(utterance_id),
            session_id=str(snapshot.session_id),
            updated=False,
            reason="no_speech",
        )
    except CaptAudioError as error:
        logger.error("capt: unusable audio for utterance %s: %s", utterance_id, error)
        return CaptOutcome(
            utterance_id=str(utterance_id),
            session_id=str(snapshot.session_id),
            updated=False,
            reason="bad_audio",
        )
    except CaptConfigurationError as error:
        logger.error("capt: provider not configured: %s", error)
        return CaptOutcome(
            utterance_id=str(utterance_id),
            session_id=str(snapshot.session_id),
            updated=False,
            reason="not_configured",
        )
    latency_ms = int((time.monotonic() - started) * 1000.0)
    evidence = normalize.normalize_assessment(
        assessment,
        utterance_id=snapshot.utterance_id,
        mode=MODE_SPONTANEOUS,
        reference_text=str(snapshot.transcript_verbatim or ""),
    )
    logger.info(
        "capt %s: %d request(s), %d word(s), %d deviation(s) in %.0f ms",
        utterance_id,
        assessment.requests,
        len(evidence.get("words", [])),
        len(evidence.get("deviations", [])),
        float(latency_ms),
    )
    updated = False
    usage_ids: tuple[int, ...] = ()
    async with session_scope() as session:
        updated, usage_ids = await persist_capt(session, snapshot, evidence, assessment, budget)
    await publish_capt_ready(utterance_id, snapshot.session_id)
    return CaptOutcome(
        utterance_id=str(utterance_id),
        session_id=str(snapshot.session_id),
        updated=updated,
        reason="assessed" if updated else "raced",
        requests=assessment.requests,
        usage_ids=usage_ids,
        published=True,
    )

__all__ = [
    "EVENTS",
    "GROUP",
    "READY_EVENT",
    "CaptOutcome",
    "UtteranceSnapshot",
    "assess_snapshot",
    "handle",
    "load_snapshot",
    "persist_capt",
    "planned_seconds",
    "publish_capt_ready",
]

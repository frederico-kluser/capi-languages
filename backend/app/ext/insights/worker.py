"""The ``insights`` worker: sessions → cards and activities (§3.4, T3.5, T6.3).

Two event paths share one pipeline:

``session.ended`` → **v1** (T3.5, ``insights`` group)
    :func:`process_session` builds the text-only evidence bundle of the T3.5
    synthesizer: verbatim by utterance id, profile, the 10 most similar error nodes,
    taxonomy, activity map and the four measured fluency metrics. No acoustic
    evidence is read and the validator therefore empties ``pronunciation_findings``.

``session.audit_complete`` → **v2** (T6.3, ``insights_v2`` group)
    :func:`process_session_v2` first applies the review-driven ``ewma_mastery``
    movement (:func:`app.ext.insights.mastery.refresh_mastery_for_session`), then
    builds the multimodal evidence: the v1 text evidence **plus**
    ``acoustic_evidence`` from ``ep.utterances`` and the mastery movement. The
    validator anchors every ``pronunciation_finding`` to a measured deviation and
    the document is persisted as ``ep.session_insights.version = 2``. The v1 row and
    the v2 row of the same session coexist; each is the idempotency marker of its
    own pipeline, so replaying one never double-counts the other.

**Transaction discipline.** The evidence is built, the document is validated and the
upserts happen inside the caller's transaction; the worker commits and only then
publishes ``insights.ready``/``card.created``. A failed synthesis rolls the mastery
movement back together with the insight write, so the reviews are applied again on
the retry instead of being silently counted twice.

A session with no verbatim learner turn is not an error: the worker logs it and
returns, because there is no evidence to synthesize and retrying would not create
any. Every other failure propagates, so the bus retries and finally dead-letters the
envelope instead of losing the session silently.
"""

from __future__ import annotations

import dataclasses
import logging
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.db.models import VoiceSession
from app.ext.db.session import session_scope
from app.ext.events.bus import Envelope
from app.ext.insights.errors import InsightsError
from app.ext.insights.evidence import (
    EvidenceBundle,
    LearnerProfile,
    build_evidence,
    session_has_learner_evidence,
)
from app.ext.insights.mastery import MasteryChange, refresh_mastery_for_session
from app.ext.insights.postprocess import (
    ApplyResult,
    AudioGenerator,
    apply_insights,
    publish_result,
)
from app.ext.insights.synthesizer import synthesize
from app.ext.insights.validate import ValidationReport, validate_insights

logger = logging.getLogger(__name__)

#: Worker group of the text-only synthesizer, registered in the §6.3 seam.
GROUP = "insights"

#: Worker group of the multimodal synthesizer (T6.3, ``packages/contracts/events.yaml``).
GROUP_V2 = "insights_v2"

#: The events this module consumes (§3.7: v1 ends on ``session.ended``, v2 on audit).
EVENTS: tuple[str, ...] = ("session.ended",)
EVENTS_V2: tuple[str, ...] = ("session.audit_complete",)

#: Version of the text-only document (T3.5).
VERSION_V1 = 1

#: Version of the multimodal document: verbatim + acoustic evidence (T6.3).
VERSION_V2 = 2

#: Kind of a human conversation (ROADMAP T7.5); its evidence arrives asynchronously.
KIND_HUMAN_UPLOAD = "human_upload"


@dataclass(frozen=True, slots=True)
class SessionOutcome:
    """Result of processing one session (``None`` when there is nothing to write)."""

    session_id: str
    result: ApplyResult
    validation: ValidationReport
    evidence: EvidenceBundle


async def _synthesize_session(
    session: AsyncSession,
    evidence: EvidenceBundle,
    *,
    router: Any | None = None,
    audio: AudioGenerator | None = None,
    prompt: str | None = None,
    now: Any | None = None,
) -> SessionOutcome:
    """Steps 2–4 of the pipeline for an already built evidence bundle (no commit)."""
    outcome = await synthesize(evidence, router=router, prompt=prompt, session=session)
    report = validate_insights(outcome.insights, evidence)
    validated = dataclasses.replace(outcome, insights=report.insights)
    result = await apply_insights(
        session,
        evidence,
        validated,
        router=router,
        audio=audio,
        now=now,
        commit=False,
        publish=False,
        version=evidence.version,
    )
    logger.info(
        "session %s synthesized v%d: %d pattern(s), %d card(s), %d activity(ies), %d dropped",
        evidence.session_id,
        evidence.version,
        len(result.error_node_ids),
        len(result.card_ids),
        len(result.activity_ids),
        report.dropped_count,
    )
    return SessionOutcome(
        session_id=evidence.session_id,
        result=result,
        validation=report,
        evidence=evidence,
    )


async def process_session(
    session: AsyncSession,
    session_id: uuid.UUID | str,
    *,
    router: Any | None = None,
    audio: AudioGenerator | None = None,
    prompt: str | None = None,
    learner_profile: LearnerProfile | None = None,
    now: Any | None = None,
) -> SessionOutcome | None:
    """Run the **v1** pipeline for one session inside ``session`` (no commit/events).

    Returns ``None`` when the session has no verbatim learner turn. The caller owns
    the transaction: it commits and then calls
    :func:`app.ext.insights.postprocess.publish_result`, so an event never describes
    work that was rolled back.
    """
    kind = await _session_kind(session, session_id)
    if kind == KIND_HUMAN_UPLOAD:
        logger.info(
            "session %s is a human conversation; the v2 pipeline synthesizes it after "
            "the ingest/audit window (T7.5)",
            session_id,
        )
        return None
    evidence = await build_evidence(
        session, session_id, router=router, learner_profile=learner_profile
    )
    if not evidence.has_learner_evidence():
        logger.info(
            "session %s has no verbatim learner turn; nothing to synthesize", evidence.session_id
        )
        return None
    return await _synthesize_session(
        session, evidence, router=router, audio=audio, prompt=prompt, now=now
    )


async def _session_kind(session: AsyncSession, session_id: uuid.UUID | str) -> str | None:
    """The ``kind`` of the session, or ``None`` when it does not exist (v1 pre-check)."""
    try:
        identifier = uuid.UUID(str(session_id))
    except (TypeError, ValueError):
        return None
    return (
        await session.execute(select(VoiceSession.kind).where(VoiceSession.id == identifier))
    ).scalar_one_or_none()


async def process_session_v2(
    session: AsyncSession,
    session_id: uuid.UUID | str,
    *,
    router: Any | None = None,
    audio: AudioGenerator | None = None,
    prompt: str | None = None,
    learner_profile: LearnerProfile | None = None,
    now: Any | None = None,
    mastery_changes: tuple[MasteryChange, ...] | None = None,
) -> SessionOutcome | None:
    """Run the **v2** (multimodal) pipeline for one session inside ``session``.

    The review-driven mastery movement is applied before the evidence bundle is
    built, so the prompt sees the graph as it is now and the movement it must
    respect. The session existence and "has a citable learner turn" checks run
    first: neither a missing session nor an empty one must commit a mastery update
    that no persisted insight would ever mark as applied.

    ``mastery_changes`` is injectable (tests and callers that already applied the
    movement); when omitted the worker computes it from the review log.
    """
    if mastery_changes is None:
        if not await session_has_learner_evidence(session, session_id):
            logger.info(
                "session %s has no verbatim learner turn; nothing to synthesize", session_id
            )
            return None
        mastery_changes = await refresh_mastery_for_session(session, session_id)
    evidence = await build_evidence(
        session,
        session_id,
        router=router,
        learner_profile=learner_profile,
        version=VERSION_V2,
        mastery_changes=mastery_changes,
    )
    if not evidence.has_learner_evidence():
        logger.info(
            "session %s has no verbatim learner turn; nothing to synthesize", evidence.session_id
        )
        return None
    return await _synthesize_session(
        session, evidence, router=router, audio=audio, prompt=prompt, now=now
    )


async def handle(envelope: Envelope) -> None:
    """Bus handler of ``session.ended`` (registered as the ``insights`` group)."""
    if envelope.event not in EVENTS:
        logger.warning("insights worker ignored unexpected event %r", envelope.event)
        return
    payload = dict(envelope.payload or {})
    session_id = payload.get("session_id")
    if not session_id:
        raise InsightsError(f"session.ended envelope {envelope.id} has no session_id")
    async with session_scope() as session:
        outcome = await process_session(session, session_id)
    if outcome is None:
        return
    await publish_result(outcome.result)


async def handle_v2(envelope: Envelope) -> None:
    """Bus handler of ``session.audit_complete`` (the ``insights_v2`` group)."""
    if envelope.event not in EVENTS_V2:
        logger.warning("insights v2 worker ignored unexpected event %r", envelope.event)
        return
    payload = dict(envelope.payload or {})
    session_id = payload.get("session_id")
    if not session_id:
        raise InsightsError(f"session.audit_complete envelope {envelope.id} has no session_id")
    if payload.get("status") not in (None, "complete", "partial", "timeout"):
        logger.warning(
            "session %s was audited with unknown status %r; synthesizing what exists",
            session_id,
            payload.get("status"),
        )
    async with session_scope() as session:
        outcome = await process_session_v2(session, session_id)
    if outcome is None:
        return
    await publish_result(outcome.result)


__all__ = [
    "EVENTS",
    "EVENTS_V2",
    "GROUP",
    "GROUP_V2",
    "SessionOutcome",
    "VERSION_V1",
    "VERSION_V2",
    "handle",
    "handle_v2",
    "process_session",
    "process_session_v2",
]

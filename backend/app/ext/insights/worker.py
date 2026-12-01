"""The ``insights`` worker: ``session.ended`` → cards and activities (§3.4, T3.5).

The worker is the only entry point of the synthesizer. It consumes exactly one
event of ``packages/contracts/events.yaml``:

``session.ended`` (producer ``backend``, key ``session_id``, payload
``[session_id, kind]``) and runs the pipeline of ROADMAP §7 T3.5:

1. :func:`app.ext.insights.evidence.build_evidence` — verbatim by utterance id,
   profile, the 10 most similar error nodes, taxonomy and the activity map;
2. :func:`app.ext.insights.synthesizer.synthesize` — one ``structured()`` call on the
   ``diagnostic_frontier`` profile with the Appendix A.3 prompt;
3. :func:`app.ext.insights.validate.validate_insights` — every citation checked
   against the persisted verbatim; unsupported findings are dropped;
4. :func:`app.ext.insights.postprocess.apply_insights` — idempotent upsert inside
   **one** transaction, then ``insights.ready`` and ``card.created``.

A session with no verbatim learner turn is not an error: the worker logs it and
returns, because there is no evidence to synthesize and retrying would not create
any. Every other failure propagates, so the bus retries (3 attempts) and finally
dead-letters the envelope instead of losing the session silently.
"""

from __future__ import annotations

import dataclasses
import logging
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.db.session import session_scope
from app.ext.events.bus import Envelope
from app.ext.insights.errors import InsightsError
from app.ext.insights.evidence import EvidenceBundle, LearnerProfile, build_evidence
from app.ext.insights.postprocess import (
    ApplyResult,
    AudioGenerator,
    apply_insights,
    publish_result,
)
from app.ext.insights.synthesizer import synthesize
from app.ext.insights.validate import ValidationReport, validate_insights

logger = logging.getLogger(__name__)

#: Worker group registered in :data:`app.ext.workers.__main__.GROUPS` (§6.3 seam).
GROUP = "insights"

#: The single event this group consumes (§3.7).
EVENTS: tuple[str, ...] = ("session.ended",)


@dataclass(frozen=True, slots=True)
class SessionOutcome:
    """Result of processing one session (``None`` when there is nothing to write)."""

    session_id: str
    result: ApplyResult
    validation: ValidationReport
    evidence: EvidenceBundle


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
    """Run steps 1–4 for one session inside ``session`` (no commit, no events).

    Returns ``None`` when the session has no verbatim learner turn. The caller owns
    the transaction: it commits and then calls
    :func:`app.ext.insights.postprocess.publish_result`, so an event never describes
    work that was rolled back.
    """
    evidence = await build_evidence(
        session, session_id, router=router, learner_profile=learner_profile
    )
    if not evidence.has_learner_evidence():
        logger.info(
            "session %s has no verbatim learner turn; nothing to synthesize", evidence.session_id
        )
        return None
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
    )
    logger.info(
        "session %s synthesized: %d pattern(s), %d card(s), %d activity(ies), %d dropped",
        evidence.session_id,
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


async def handle(envelope: Envelope) -> None:
    """Bus handler of ``session.ended`` (registered as ``insights`` group)."""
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


__all__ = ["EVENTS", "GROUP", "SessionOutcome", "handle", "process_session"]

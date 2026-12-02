"""The ``audit_tracker`` worker: close a session's audit window (§3.4 step 8).

Track 2 of the ROADMAP closes the loop between the audit workers and the memory
tracker (``§3.4`` steps 7–9, ``§3.7``):

    session.ended ─► ep.voice_sessions + the learner turns of ep.utterances
        ─► wait for transcript_verbatim (+ azure_capt_json when CAPT is on)
        ─► ep.voice_sessions.audit_status = complete | partial | timeout
        ─► session.audit_complete          [the ONLY producer of the v2 trigger]

The event is the one the multimodal synthesizer (T6.3, group ``insights_v2``)
consumes: while this worker does not run, the v2 pipeline is inert.  The contract
is declared in ``packages/contracts/events.yaml`` (§3.7): producer
``audit_tracker``, consumers ``[insights_v2]``, key ``session_id``, payload
``[session_id, status]`` — this module publishes exactly that shape.

Guarantees this module implements, and its tests assert:

* **The database is the source of truth.**  The tracker reads the rows the ready
  events announce (``transcript_verbatim``, ``azure_capt_json``) instead of
  keeping a count from deliveries: a lost or duplicated ``utterance.verbatim_ready``
  / ``utterance.capt_ready`` can only cost latency, never correctness.  That is why
  the group consumes ``session.ended`` only — the ready events are announcements,
  and the bus delivers one group's events sequentially, so a wake-up could not
  preempt the wait anyway.
* **Every auditable turn, or the window.**  Learner turns are the evidence; tutor
  and ``other`` turns are ignored.  When the budget profile pays for the primary
  CAPT pass (``capt_primary``, §2.5) every learner turn also needs the acoustic
  evidence; with CAPT off the verbatim alone closes the turn.
* **The 90 s window closes the session.**  The deadline is anchored at
  ``ep.voice_sessions.ended_at`` (never at the delivery time), and the wait is
  bounded by ``EP_SESSION_AUDIT_TIMEOUT_S``; when it elapses the tracker publishes
  anyway, with ``partial`` (some evidence exists) or ``timeout`` (none does), so
  the v2 synthesizer never waits forever (``EP_SESSION_AUDIT_POLL_S`` is how often
  the rows are re-read while waiting).
* **Exactly one status transition, one event.**  The status update is conditional
  on ``audit_status = 'pending'``; only the delivery that wins the race commits a
  terminal status and publishes.  A duplicate delivery re-announces the already
  persisted status (the discipline of the verbatim/CAPT workers, needed to heal a
  publish lost after the commit); the bus deduplicates the identical
  ``(event, key, payload)`` so the consumer still sees it once.
* **Publish after commit.**  ``session.audit_complete`` is published only after the
  transaction that marked ``audit_status`` committed, so the v2 consumer always
  reads the row its event describes.
* **Nothing to audit is not a hang.**  A session with zero learner turns is closed
  ``complete`` immediately (vacuously every turn is audited); a non-finished
  session (``ended_at IS NULL``) is ignored after one poll-interval grace, because
  the backend is the only writer of ``ended_at`` and the tracker never audits a
  live session.  The grace also covers the backend publishing ``session.ended``
  inside the same transaction that stamps ``ended_at``: a delivery from another
  process that arrives before the commit is re-read once instead of lost.
* **Retry-friendly.**  Database/publish failures propagate, so the bus retries the
  delivery (3 attempts) and finally dead-letters it; a malformed payload or a
  missing session is not retried because it cannot heal.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core import config as ext_config
from app.ext.core.clock import utcnow
from app.ext.core.settings import ExtSettings, get_settings
from app.ext.db.models import Utterance, VoiceSession
from app.ext.db.session import session_scope
from app.ext.events import Envelope, get_bus

logger = logging.getLogger(__name__)

#: Worker group registered in ``app.ext.workers.__main__.GROUPS`` (§6.3 seam).
GROUP = "audit_tracker"

#: The single event this group consumes (§3.7: ``audit_tracker`` starts on the end).
EVENTS: tuple[str, ...] = ("session.ended",)

#: The event this worker produces (§3.7: key ``session_id``, payload
#: ``[session_id, status]``); the v2 insights worker is its only consumer.
AUDIT_EVENT = "session.audit_complete"

#: ``ep.voice_sessions.audit_status`` values (canonical CHECK of §3.5).
PENDING = "pending"
PARTIAL = "partial"
COMPLETE = "complete"
TIMEOUT = "timeout"
TERMINAL_STATUSES: frozenset[str] = frozenset({PARTIAL, COMPLETE, TIMEOUT})

#: Only learner turns carry the evidence the audit synthesizes (§3.5).
LEARNER = "learner"


# --------------------------------------------------------------------------- #
# Configuration (documented defaults; env vars of §3.9 in ``core.settings``)
# --------------------------------------------------------------------------- #
def audit_timeout_s(settings: ExtSettings | None = None) -> float:
    """Total audit window, in seconds, from ``ended_at`` (default 90 s).

    ``EP_SESSION_AUDIT_TIMEOUT_S``; the voice-engine receives the same value in
    the session context (``app.ext.api.internal.session_flags``).
    """
    return float((settings or get_settings()).EP_SESSION_AUDIT_TIMEOUT_S)


def audit_poll_s(settings: ExtSettings | None = None) -> float:
    """How often the tracker re-reads the turns while it waits (default 2 s).

    ``EP_SESSION_AUDIT_POLL_S``; a small value only affects latency, not
    correctness, because the evidence is read from the committed rows.
    """
    return float((settings or get_settings()).EP_SESSION_AUDIT_POLL_S)


def capt_is_expected(flags: Mapping[str, Any] | None = None) -> bool:
    """Whether every learner turn needs CAPT evidence when the window closes.

    CAPT is the primary Azure pass (T5.1) paid for by the active budget profile
    (``capt_primary`` in ``config/flags.yaml``, §2.5); it is the only pass that
    produces an asynchronous ``utterance.capt_ready`` for session turns (T5.2 is
    the synchronous take path, T6.4 the optional local pass).  A missing/ragged
    budget profile degrades to "no CAPT expected" instead of blocking the audit.
    """
    try:
        profile = dict(flags) if flags is not None else ext_config.profile_flags()
    except ext_config.ConfigError as error:
        logger.warning("audit: budget profile unavailable; CAPT not expected: %s", error)
        return False
    return bool(profile.get("capt_primary", True))


# --------------------------------------------------------------------------- #
# Evidence snapshot (read in its own transaction)
# --------------------------------------------------------------------------- #
def as_utc(value: datetime) -> datetime:
    """Normalise a timestamp read back from SQLite (naive) to aware UTC."""
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class TurnAudit:
    """One learner turn and whether it already carries the required evidence."""

    utterance_id: uuid.UUID
    turn_index: int
    has_verbatim: bool
    has_capt: bool

    @property
    def has_evidence(self) -> bool:
        return self.has_verbatim or self.has_capt


@dataclass(frozen=True, slots=True)
class SessionAudit:
    """What the tracker needs to know about one session (no provider, no writes)."""

    session_id: uuid.UUID
    user_id: int
    audit_status: str
    ended_at: datetime | None
    turns: tuple[TurnAudit, ...]
    capt_expected: bool

    @property
    def total(self) -> int:
        """Number of learner turns (the ones that must be audited)."""
        return len(self.turns)

    @property
    def missing_verbatim(self) -> int:
        return sum(1 for turn in self.turns if not turn.has_verbatim)

    @property
    def missing_capt(self) -> int:
        if not self.capt_expected:
            return 0
        return sum(1 for turn in self.turns if not turn.has_capt)

    def turn_is_complete(self, turn: TurnAudit) -> bool:
        """A turn is audited with its verbatim and, when CAPT is on, its acoustic pass."""
        return turn.has_verbatim and (turn.has_capt or not self.capt_expected)

    @property
    def missing(self) -> int:
        """Learner turns still missing required evidence (0 = fully audited)."""
        return sum(1 for turn in self.turns if not self.turn_is_complete(turn))

    @property
    def is_complete(self) -> bool:
        """True when every learner turn is audited (vacuously true with zero turns)."""
        return all(self.turn_is_complete(turn) for turn in self.turns)

    @property
    def has_evidence(self) -> bool:
        """True when at least one learner turn has something measurable."""
        return any(turn.has_evidence for turn in self.turns)

    @property
    def deadline_status(self) -> str:
        """The status to persist when the window closes with evidence missing."""
        return PARTIAL if self.has_evidence else TIMEOUT


@dataclass(frozen=True, slots=True)
class AuditOutcome:
    """What one delivery of ``session.ended`` (or one track) produced."""

    session_id: str
    status: str | None
    published: bool
    reason: str
    turns: int = 0
    missing: int = 0
    waited_s: float = 0.0


async def load_session_audit(
    session: AsyncSession,
    session_id: uuid.UUID,
    *,
    capt_expected: bool | None = None,
) -> SessionAudit | None:
    """Read one session and its learner turns (no provider call, no writes).

    ``populate_existing`` is deliberate, like in the CAPT worker: the wait loop
    must observe what the audit workers **committed**, not an identity-mapped
    instance cached before their transaction.
    """
    session_statement = (
        select(VoiceSession)
        .where(VoiceSession.id == session_id)
        .execution_options(populate_existing=True)
    )
    row = (await session.execute(session_statement)).scalar_one_or_none()
    if row is None:
        return None
    statement = (
        select(Utterance)
        .where(Utterance.session_id == session_id, Utterance.speaker == LEARNER)
        .order_by(Utterance.turn_index.asc(), Utterance.created_at.asc())
        .execution_options(populate_existing=True)
    )
    rows = (await session.execute(statement)).scalars().all()
    turns = tuple(
        TurnAudit(
            utterance_id=item.id,
            turn_index=item.turn_index,
            has_verbatim=bool(str(item.transcript_verbatim or "").strip()),
            has_capt=item.azure_capt_json is not None,
        )
        for item in rows
    )
    expected = capt_is_expected() if capt_expected is None else capt_expected
    return SessionAudit(
        session_id=row.id,
        user_id=row.user_id,
        audit_status=row.audit_status,
        ended_at=None if row.ended_at is None else as_utc(row.ended_at),
        turns=turns,
        capt_expected=expected,
    )


async def mark_audit_status(
    session_id: uuid.UUID, status: str
) -> tuple[bool, str | None]:
    """Persist a terminal ``audit_status`` once (``pending`` → terminal).

    Returns ``(won, persisted)``: ``won`` is ``True`` for the delivery that made
    the transition; ``persisted`` is the status now stored (``None`` when the
    session row disappeared).  A delivery that lost the race reads the winner's
    status so it can re-announce it without overwriting the row.
    """
    async with session_scope() as session:
        statement = (
            update(VoiceSession)
            .where(
                VoiceSession.id == session_id,
                VoiceSession.audit_status == PENDING,
            )
            .values(audit_status=status)
        )
        result = cast(CursorResult[Any], await session.execute(statement))
        if result.rowcount == 1:
            return True, status
        row = await session.get(VoiceSession, session_id, populate_existing=True)
        return False, None if row is None else row.audit_status


async def publish_audit_complete(session_id: uuid.UUID, status: str) -> bool:
    """Announce ``session.audit_complete`` after the status committed (§3.7)."""
    await get_bus().publish(
        AUDIT_EVENT,
        str(session_id),
        {"session_id": str(session_id), "status": status},
    )
    return True


# --------------------------------------------------------------------------- #
# Waiting and closing
# --------------------------------------------------------------------------- #
async def track_session(
    session_id: uuid.UUID,
    *,
    timeout_s: float | None = None,
    poll_s: float | None = None,
    clock: Callable[[], datetime] | None = None,
    sleep: Callable[[float], Awaitable[None]] | None = None,
) -> AuditOutcome:
    """Wait for the session's evidence or for its 90 s window (§3.4 step 8).

    The deadline is ``ended_at + EP_SESSION_AUDIT_TIMEOUT_S`` and every learner
    turn must carry the required evidence.  ``clock``/``sleep`` are injectable so
    the suite drives the window deterministically; the worker entrypoint calls it
    with ``session_id`` only.
    """
    now = clock or utcnow
    wait = sleep or asyncio.sleep
    settings = get_settings()
    window = audit_timeout_s(settings) if timeout_s is None else float(timeout_s)
    poll = audit_poll_s(settings) if poll_s is None else float(poll_s)
    started = time.monotonic()
    commit_grace_used = False

    while True:
        async with session_scope() as session:
            audit = await load_session_audit(session, session_id)
        if audit is None:
            logger.error(
                "audit: session %s of session.ended does not exist; nothing to audit",
                session_id,
            )
            return AuditOutcome(
                session_id=str(session_id), status=None, published=False, reason="missing"
            )
        if audit.audit_status != PENDING:
            persisted = audit.audit_status
            await publish_audit_complete(session_id, persisted)
            logger.info(
                "audit: session %s was already closed as %r; re-announcing", session_id, persisted
            )
            return AuditOutcome(
                session_id=str(session_id),
                status=persisted,
                published=True,
                reason="already_audited",
                turns=audit.total,
                missing=audit.missing,
                waited_s=time.monotonic() - started,
            )
        if audit.ended_at is None:
            # The backend marks ``ended_at`` and publishes ``session.ended`` inside the
            # same transaction, so a delivery from another process can arrive a few
            # milliseconds before the commit is visible.  One poll-interval grace
            # heals that race; a session that is genuinely still live is ignored.
            if not commit_grace_used:
                commit_grace_used = True
                await wait(poll)
                continue
            logger.warning(
                "audit: session %s has no ended_at yet; the event is ignored because the "
                "tracker never audits a live session (a redelivery after the commit will heal it)",
                session_id,
            )
            return AuditOutcome(
                session_id=str(session_id),
                status=None,
                published=False,
                reason="not_finished",
                turns=audit.total,
                missing=audit.missing,
            )
        if audit.is_complete:
            status = COMPLETE
            break
        elapsed = time.monotonic() - started
        remaining = (
            audit.ended_at + timedelta(seconds=window) - as_utc(now())
        ).total_seconds()
        if remaining <= 0 or elapsed >= window:
            status = audit.deadline_status
            logger.warning(
                "audit: session %s closed %r after %.1fs: %d of %d learner turn(s) "
                "missing evidence",
                session_id,
                status,
                window,
                audit.missing,
                audit.total,
            )
            break
        delay = min(poll, remaining, window - elapsed)
        await wait(delay)

    won, stored = await mark_audit_status(session_id, status)
    if stored is None:
        logger.error(
            "audit: session %s disappeared while the audit window closed", session_id
        )
        return AuditOutcome(
            session_id=str(session_id), status=None, published=False, reason="missing"
        )
    if stored not in TERMINAL_STATUSES:
        logger.error(
            "audit: session %s kept audit_status %r after a %r transition",
            session_id,
            stored,
            status,
        )
        return AuditOutcome(
            session_id=str(session_id),
            status=stored,
            published=False,
            reason="conflict",
            waited_s=time.monotonic() - started,
        )
    await publish_audit_complete(session_id, stored)
    logger.info(
        "audit: session %s closed %r (%d learner turn(s), %d missing) in %.1fs",
        session_id,
        stored,
        audit.total,
        audit.missing,
        time.monotonic() - started,
    )
    return AuditOutcome(
        session_id=str(session_id),
        status=stored,
        published=True,
        reason="audited" if won else "raced",
        turns=audit.total,
        missing=audit.missing,
        waited_s=time.monotonic() - started,
    )


def _payload_session_id(envelope: Envelope) -> uuid.UUID | None:
    """Read the ``session_id`` of the event payload (§3.7), or ``None`` if unusable."""
    payload = envelope.payload or {}
    try:
        return uuid.UUID(str(payload.get("session_id", "")).strip())
    except (TypeError, ValueError):
        return None


async def handle(
    envelope: Envelope,
    *,
    timeout_s: float | None = None,
    poll_s: float | None = None,
    clock: Callable[[], datetime] | None = None,
    sleep: Callable[[float], Awaitable[None]] | None = None,
) -> AuditOutcome:
    """Consume one ``session.ended`` (the group's handler, §6.3 seam).

    The window knobs and the clock are injectable so the suite never really waits;
    the worker entrypoint calls it with ``envelope`` only.
    """
    if envelope.event not in EVENTS:
        logger.warning("audit tracker ignored unexpected event %r", envelope.event)
        return AuditOutcome(
            session_id="", status=None, published=False, reason="unexpected_event"
        )
    session_id = _payload_session_id(envelope)
    if session_id is None:
        logger.error(
            "session.ended without a usable session_id: %s (event %s)",
            envelope.payload,
            envelope.id,
        )
        return AuditOutcome(
            session_id="", status=None, published=False, reason="bad_payload"
        )
    return await track_session(
        session_id,
        timeout_s=timeout_s,
        poll_s=poll_s,
        clock=clock,
        sleep=sleep,
    )


__all__ = [
    "AUDIT_EVENT",
    "COMPLETE",
    "EVENTS",
    "GROUP",
    "LEARNER",
    "PARTIAL",
    "PENDING",
    "TERMINAL_STATUSES",
    "TIMEOUT",
    "AuditOutcome",
    "SessionAudit",
    "TurnAudit",
    "as_utc",
    "audit_poll_s",
    "audit_timeout_s",
    "capt_is_expected",
    "handle",
    "load_session_audit",
    "mark_audit_status",
    "publish_audit_complete",
    "track_session",
]

"""Audit track: the ``session.ended`` → ``session.audit_complete`` reconciler.

The package owns the last step of track 2 (ROADMAP §3.4 steps 7–9):

* :mod:`app.ext.audit.tracker` — the ``audit_tracker`` consumer group: it waits
  for every learner turn of a finished session to carry its verbatim (and CAPT
  when the budget profile pays for it) or for the ``EP_SESSION_AUDIT_TIMEOUT_S``
  window to close, marks ``ep.voice_sessions.audit_status`` once and publishes
  ``session.audit_complete`` — the only producer of the trigger the multimodal
  insights synthesizer v2 (T6.3, group ``insights_v2``) consumes.

No provider, no network and no migration live here: the tracker only reads and
writes the canonical ``ep`` rows of §3.5 and speaks the §3.7 event contract.
"""

from __future__ import annotations

from app.ext.audit.tracker import (
    AUDIT_EVENT,
    COMPLETE,
    EVENTS,
    GROUP,
    LEARNER,
    PARTIAL,
    PENDING,
    TERMINAL_STATUSES,
    TIMEOUT,
    AuditOutcome,
    SessionAudit,
    TurnAudit,
    as_utc,
    audit_poll_s,
    audit_timeout_s,
    capt_is_expected,
    handle,
    load_session_audit,
    mark_audit_status,
    publish_audit_complete,
    track_session,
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

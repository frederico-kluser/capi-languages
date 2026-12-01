"""Spontaneous reinjection of due structures into the conversation (ROADMAP §7 T4.5).

The closed cycle of §3.4 ("Reinjeção") and K2 §3.3 in three steps:

1. :mod:`app.ext.reinjection.selector` — before a session starts, pick 3–5 cards
   (due first, then the weakest ``error_nodes`` patterns; never a mastered one) and,
   when ``reinjection.include_words`` is on, up to two "consolidating" words of the
   bank.  Deterministic: the RNG is injected and seeded from the session id;
2. :mod:`app.ext.reinjection.inject` — the targets travel **only** in the
   ``[HIDDEN_TARGETS]`` block of the tail; the prefix hash is checked, not assumed
   (Appendix A.2, K2 §5: the prefix is the KV-cache key);
3. :mod:`app.ext.reinjection.detector` — after a learner turn, one
   ``llm_router.structured`` call with its own JSON Schema decides whether the
   learner produced each target correctly and writes a ``spontaneous_live`` review
   (4 fluent / 3 hesitant) through the SRS service.  The evidence source is
   recorded: only ``transcript_verbatim`` is trusted, the dialogue transcript is
   written with ``low_confidence``.

The wiring (:func:`remember_session_plan`, :func:`session_targets`,
:func:`detect_after_turn`) is called by ``POST /api/ext/sessions``,
``GET /internal/sessions/{id}/context`` and ``POST /internal/sessions/{id}/turns``.
Every entry point is inert when the ``reinjection`` block is absent or disabled, and
a configuration error never breaks a session: the feature is additive by design.
"""

from __future__ import annotations

import logging
import random
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core.clock import utcnow
from app.ext.db.models import Utterance, VoiceSession
from app.ext.reinjection import config, detector, inject, selector
from app.ext.reinjection.config import (
    CONFIG_PATH,
    DEFAULT_DETECTOR_PROFILE,
    MAX_TARGETS,
    ReinjectionConfig,
    ReinjectionConfigError,
    config_or_none,
    detector_profile,
    enabled,
    load_config,
)
from app.ext.reinjection.detector import (
    DETECTION_PROMPT,
    MODE,
    Detection,
    DetectionError,
    TurnEvidence,
    Verdict,
    build_messages,
    detect,
    detection_schema,
)
from app.ext.reinjection.inject import (
    EMPTY,
    MARKER,
    InjectionError,
    assert_prefix_is_canonical,
    assert_prefix_unchanged,
    assert_targets_only_in_tail,
    build_with_targets,
    hidden_targets,
    wire_targets,
)
from app.ext.reinjection.selector import (
    WORD_TAXONOMY,
    ReinjectionSelectionError,
    SessionCache,
    SessionPlan,
    Target,
    TierBounds,
    choose_cards,
    choose_words,
    get_cache,
    load_tier_bounds,
    new_plan,
    plan_for_session,
    reset_cache,
    seed_for,
    select_card_targets,
    select_targets,
    select_word_targets,
    set_cache,
    stability_days,
)
from app.ext.srs.cards import as_utc

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# Wiring: session creation, context assembly, turn handling
# --------------------------------------------------------------------------- #
async def remember_session_plan(
    session: AsyncSession,
    *,
    session_id: uuid.UUID | str,
    user_id: int,
    now: datetime | None = None,
    rng: random.Random | None = None,
    settings: ReinjectionConfig | None = None,
) -> SessionPlan | None:
    """Select and remember the targets of a new session (``POST /sessions``).

    Returns ``None`` when the feature is off or the configuration is broken: the
    session is created either way — this is an enhancement, never a precondition.
    ``POST /api/ext/sessions`` calls it right after the ``ep.voice_sessions`` row is
    written, so the plan exists before the worker asks for the context
    (``GET /internal/sessions/{id}/context``, step 2 of §3.4).
    """
    try:
        active = settings if settings is not None else config_or_none()
        if active is None:
            return None
        return await plan_for_session(
            session,
            session_id=session_id,
            user_id=int(user_id),
            now=now,
            config=active,
            rng=rng,
        )
    except (ReinjectionConfigError, ReinjectionSelectionError, ValueError) as error:
        logger.error(
            "reinjection: could not select the targets of session %s: %s", session_id, error
        )
        return None


async def session_targets(
    session: AsyncSession,
    row: VoiceSession,
    *,
    now: datetime | None = None,
    rng: random.Random | None = None,
    settings: ReinjectionConfig | None = None,
) -> tuple[Target, ...]:
    """The hidden targets of a persisted session, in selection order.

    Called by ``GET /internal/sessions/{id}/context``: it reuses the plan frozen at
    session creation and, when the process lost it (a restart, another replica),
    selects a new one — deterministic because the seed comes from the session id.
    """
    try:
        active = settings if settings is not None else config_or_none()
        if active is None:
            return ()
        plan = await plan_for_session(
            session,
            session_id=str(row.id),
            user_id=int(row.user_id),
            now=now,
            config=active,
            rng=rng,
        )
        return plan.targets
    except (ReinjectionConfigError, ReinjectionSelectionError, ValueError) as error:
        logger.error("reinjection: no targets for session %s: %s", row.id, error)
        return ()


async def _previous_tutor_turn(
    session: AsyncSession, *, session_id: uuid.UUID, turn_index: int
) -> str:
    """The tutor's line right before ``turn_index`` (context for the detector)."""
    statement = (
        select(Utterance)
        .where(
            Utterance.session_id == session_id,
            Utterance.speaker == "tutor",
            Utterance.turn_index < turn_index,
        )
        .order_by(Utterance.turn_index.desc())
        .limit(1)
    )
    row = (await session.execute(statement)).scalars().first()
    if row is None:
        return ""
    return str(row.transcript_verbatim or row.transcript_stream or "")


def evidence_from_utterance(
    utterance: Utterance, *, session_id: uuid.UUID | str, tutor_text: str = ""
) -> TurnEvidence | None:
    """Build the detector evidence from a persisted turn (verbatim preferred).

    ``transcript_verbatim`` (T4.2) is the only trustworthy source; the dialogue
    ``transcript_stream`` is accepted with ``source="dialogue"`` and turns the review
    into ``low_confidence`` (§7 T4.5).  An empty turn returns ``None``: nothing to
    detect and nothing to pay for.
    """
    verbatim = " ".join(str(utterance.transcript_verbatim or "").split())
    stream = " ".join(str(utterance.transcript_stream or "").split())
    text = verbatim or stream
    if not text:
        return None
    return TurnEvidence(
        learner_text=text,
        tutor_text=tutor_text,
        source="verbatim" if verbatim else "dialogue",
        session_id=str(session_id),
        turn_key=str(utterance.id),
        utterance_id=utterance.id,
    )


def session_started_at(row: VoiceSession, *, fallback: datetime | None = None) -> datetime:
    """``started_at`` of the session as aware UTC (SQLite drops ``tzinfo``)."""
    if row.started_at is None:  # pragma: no cover - the column is NOT NULL
        return fallback if fallback is not None else utcnow()
    return as_utc(row.started_at, field="voice_sessions.started_at")


async def detect_after_turn(
    session: AsyncSession,
    row: VoiceSession,
    utterance: Utterance,
    *,
    router: Any | None = None,
    now: datetime | None = None,
    tutor_text: str | None = None,
) -> Detection | None:
    """Detect the spontaneous use of the session targets in one learner turn.

    Called by ``POST /internal/sessions/{id}/turns`` for every learner utterance.
    Returns ``None`` when the feature is off, the session has no target, or the turn
    has no transcript — so the route never pays for a call it cannot use.
    """
    try:
        active = config_or_none()
        if active is None:
            return None
        plan = await plan_for_session(
            session,
            session_id=str(row.id),
            user_id=int(row.user_id),
            config=active,
        )
        if not plan.targets:
            return None
        context = (
            tutor_text
            if tutor_text is not None
            else await _previous_tutor_turn(
                session, session_id=row.id, turn_index=int(utterance.turn_index)
            )
        )
        evidence = evidence_from_utterance(utterance, session_id=row.id, tutor_text=context)
        if evidence is None:
            return None
        return await detect(
            session,
            plan,
            evidence,
            router=router,
            config=active,
            now=now,
            since=session_started_at(row),
        )
    except DetectionError as error:
        logger.warning("reinjection: detection skipped for %s: %s", utterance.id, error)
        return None
    except Exception as error:  # noqa: BLE001 - a detector must never break a turn
        logger.warning("reinjection: detection failed for %s: %s", utterance.id, error)
        return None


__all__ = [
    "CONFIG_PATH",
    "DEFAULT_DETECTOR_PROFILE",
    "DETECTION_PROMPT",
    "EMPTY",
    "MARKER",
    "MAX_TARGETS",
    "MODE",
    "WORD_TAXONOMY",
    "Detection",
    "DetectionError",
    "InjectionError",
    "ReinjectionConfig",
    "ReinjectionConfigError",
    "ReinjectionSelectionError",
    "SessionCache",
    "SessionPlan",
    "Target",
    "TierBounds",
    "TurnEvidence",
    "Verdict",
    "assert_prefix_is_canonical",
    "assert_prefix_unchanged",
    "assert_targets_only_in_tail",
    "build_messages",
    "build_with_targets",
    "choose_cards",
    "choose_words",
    "config",
    "config_or_none",
    "detect",
    "detect_after_turn",
    "detection_schema",
    "detector",
    "detector_profile",
    "enabled",
    "evidence_from_utterance",
    "get_cache",
    "hidden_targets",
    "inject",
    "load_config",
    "load_tier_bounds",
    "new_plan",
    "plan_for_session",
    "remember_session_plan",
    "reset_cache",
    "seed_for",
    "select_card_targets",
    "select_targets",
    "select_word_targets",
    "selector",
    "session_started_at",
    "session_targets",
    "set_cache",
    "stability_days",
    "wire_targets",
]

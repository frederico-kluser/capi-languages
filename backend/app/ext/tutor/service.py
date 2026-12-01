"""Turn orchestration of the anti-sycophancy tutor (ROADMAP §7 T3.1, §3.4).

``run_turn`` is the whole dialogue step of the tutor:

1. append the learner's utterance to the session history;
2. assemble the context (``prefix + last k turns + tail``, §3.4 step 3) with the
   hidden targets and the acoustic evidence of the moment;
3. stream the answer from ``llm_router`` on the session's profile
   (``voice_fast`` / ``voice_nuance``, resolved from ``config/flags.yaml`` — the
   model id is never hardcoded);
4. apply the post-checks of :mod:`app.ext.tutor.guardrails` — no praise, at most
   one critical error, at most three sentences, no pronunciation claim without
   ``[ACOUSTIC_EVIDENCE]`` — regenerating **once** when the model broke them and
   falling back to a neutral self-repair prompt when it broke them twice;
5. record telemetry (tokens, cost and the LLM TTFT span) without ever storing
   learner content;
6. append the guarded answer to the history and return it.

``end_session`` asks the tutor for the ENDING report of Appendix A.1 (once — a
second call returns the cached result), builds the per-utterance transcript and
publishes ``session.ended`` (§3.7) with the transcript and the session metadata.

The session registry is in-process and deliberately small: the voice-engine
(T3.3) creates the session through ``POST /api/ext/sessions`` and every later
turn arrives as ``POST /internal/sessions/{id}/turns``; both call into this
module, which owns no HTTP of its own.
"""

from __future__ import annotations

import hashlib
import logging
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core import config as ext_config
from app.ext.core.clock import utcnow
from app.ext.events.bus import EventBus, get_bus
from app.ext.telemetry import estimate_cost_usd, record_span, record_usage
from app.ext.tutor.guardrails import (
    REGENERATION_NUDGE,
    GuardedReply,
    ReplyPolicy,
    default_policy,
    enforce_reply_policy,
    policy_for,
)
from app.ext.tutor.memory import MemoryStore, memory_store
from app.ext.tutor.personas import (
    Persona,
    Scenario,
    TutorContentError,
    default_personas,
    default_scenarios,
    pick_scenario,
)
from app.ext.tutor.prompting import (
    DEFAULT_HISTORY_TURNS,
    SESSION_TYPES,
    HiddenTarget,
    PromptContext,
    PromptError,
    Turn,
    assert_no_unsupported_pronunciation,
    build_context,
    prefix_for_session,
    validate_targets,
)
from llm_router import LLMRouter, Message, get_router

logger = logging.getLogger(__name__)

#: Engines of ``ep.voice_sessions`` that can drive a tutor turn (``none`` cannot).
ENGINES: tuple[str, ...] = ("cascade", "realtime", "text")

#: Realtime has its own provider profile (Appendix A.1b); the others use the flag.
REALTIME_PROFILE = "realtime"

#: The learner ends the session by saying this (``tutor_core.txt``, ENDING).
ENDING_TRIGGER = "END SESSION"

#: Instruction that asks for the ENDING report when the learner said nothing.
ENDING_REQUEST = (
    "The learner is ending the session now. Leave the role-play and produce the ENDING "
    "report: (1) the top 3 grammar/syntax patterns to fix, each with the learner's exact "
    "words and a corrected version; (2) 3 more idiomatic collocations they missed; "
    "(3) 1 pragmatic note on tone and directness. No praise, no filler."
)

#: Event of §3.7 published when a session ends.
SESSION_ENDED_EVENT = "session.ended"

#: Namespace of the deterministic utterance ids of the ``session.ended`` payload.
_UTTERANCE_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "english-project/tutor/utterance")

#: Characters per token used to *estimate* streaming usage (no tokenizer here).
CHARS_PER_TOKEN = 4


class TutorError(RuntimeError):
    """The tutor cannot run the requested operation."""


class UnknownSessionError(TutorError, KeyError):
    """The session id is not in the registry (it expired or never existed)."""


class SessionEndedError(TutorError):
    """The session already ended; no more turns are accepted."""


def _uuid_or_none(value: str | None) -> uuid.UUID | None:
    if not value:
        return None
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


def resolve_profile(engine: str, profile: str | None = None) -> str:
    """Dialogue profile of ``engine`` (``config/flags.yaml``, never hardcoded).

    ``elite``/``ultra`` map to ``voice_nuance`` and ``lite`` to ``voice_fast``
    through ``profiles.<active>.voice_profile``; the Realtime engine answers on
    the ``realtime`` profile of ``config/providers.yaml`` (ADR-009).
    """
    if engine not in ENGINES:
        raise TutorError(f"unknown engine {engine!r}; expected one of {ENGINES}")
    if profile:
        try:
            ext_config.profile(profile)
        except ext_config.ConfigError as error:
            raise TutorError(str(error)) from error
        return profile
    if engine == "realtime":
        return REALTIME_PROFILE
    flags = ext_config.profile_flags()
    candidate = str(flags.get("voice_profile") or "")
    if not candidate:
        raise TutorError(
            f"config/flags.yaml profile {ext_config.active_profile()!r} has no voice_profile"
        )
    return candidate


def is_ending_request(text: str) -> bool:
    """True when the learner said the ENDING trigger (case/space insensitive)."""
    return " ".join(str(text or "").split()).upper() == ENDING_TRIGGER


@dataclass
class TutorSession:
    """One tutor conversation (the state the registry keeps between turns)."""

    session_id: str
    user_id: int
    persona: Persona
    scenario: Scenario | None = None
    kind: str = "roleplay"
    engine: str = "cascade"
    profile: str = ""
    goal: str = ""
    hidden_targets: tuple[HiddenTarget, ...] = ()
    acoustic_evidence: Mapping[str, Any] | str | None = None
    history: list[Turn] = field(default_factory=list)
    turn_index: int = 0
    #: Number of the learner's attempt at the correction in play (A.2 "attempt").
    attempt: int = 1
    #: How many self-repair clues the tutor has given so far (A.2 "clues_given").
    clues_given: int = 0
    ending_requested: bool = False
    ending_generated: bool = False
    report: str = ""
    ended: bool = False
    ended_at: datetime | None = None
    end_result: SessionEnd | None = None
    created_at: datetime = field(default_factory=utcnow)
    memory: MemoryStore | None = None
    history_turns: int = DEFAULT_HISTORY_TURNS

    def __post_init__(self) -> None:
        if not str(self.session_id or "").strip():
            raise TutorError("a tutor session needs a session_id")
        if self.kind not in SESSION_TYPES:
            raise TutorError(f"unknown session type {self.kind!r}; expected one of {SESSION_TYPES}")
        if self.engine not in ENGINES:
            raise TutorError(f"unknown engine {self.engine!r}; expected one of {ENGINES}")
        if not self.profile:
            self.profile = resolve_profile(self.engine)
        self.hidden_targets = tuple(self.hidden_targets)

    # -- context -----------------------------------------------------------
    def context(self, *, now: datetime | None = None) -> PromptContext:
        """Assemble this turn's context (prefix is byte-identical every turn)."""
        return build_context(
            self,
            self.history,
            hidden_targets=self.hidden_targets,
            acoustic_evidence=self.acoustic_evidence,
            now=now,
            history_turns=self.history_turns,
            attempt=self.attempt,
            clues_given=self.clues_given,
        )

    def prefix_sha256(self) -> str:
        """Hash of the static prefix (what the voice-engine caches, §3.4)."""
        return hashlib.sha256(prefix_for_session(self).encode("utf-8")).hexdigest()

    # -- mutable state helpers --------------------------------------------
    def store(self) -> MemoryStore:
        return self.memory if self.memory is not None else memory_store()

    @property
    def turns(self) -> int:
        """Number of utterances in the transcript (learner + tutor)."""
        return len(self.history)


class SessionRegistry:
    """In-process registry of live tutor sessions."""

    def __init__(self) -> None:
        self._sessions: dict[str, TutorSession] = {}

    def add(self, session: TutorSession) -> TutorSession:
        self._sessions[session.session_id] = session
        return session

    def get(self, session_id: str) -> TutorSession:
        try:
            return self._sessions[str(session_id)]
        except KeyError as error:
            raise UnknownSessionError(f"unknown tutor session {session_id!r}") from error

    def find(self, session_id: str) -> TutorSession | None:
        return self._sessions.get(str(session_id))

    def discard(self, session_id: str) -> None:
        self._sessions.pop(str(session_id), None)

    def clear(self) -> None:
        self._sessions.clear()

    def ids(self) -> tuple[str, ...]:
        return tuple(self._sessions)

    def __len__(self) -> int:
        return len(self._sessions)

    def __contains__(self, session_id: object) -> bool:
        return str(session_id) in self._sessions


_registry = SessionRegistry()


def get_registry() -> SessionRegistry:
    """Process-wide registry (the one the API seam of T3.3 talks to)."""
    return _registry


def set_registry(registry: SessionRegistry | None) -> None:
    """Replace the process-wide registry (tests and workers)."""
    global _registry
    _registry = registry or SessionRegistry()


def reset_registry() -> SessionRegistry:
    """Clear the process-wide registry (tests)."""
    set_registry(SessionRegistry())
    return get_registry()


# --------------------------------------------------------------------------- #
# Starting a session
# --------------------------------------------------------------------------- #
def scenario_targets(
    scenario: Scenario, *, taxonomy: str = "pragmatic_hedging"
) -> tuple[HiddenTarget, ...]:
    """Derive ``[HIDDEN_TARGETS]`` from a scenario's canonical chunks.

    The chunks of ``content/scenarios/pragmatics.yaml`` are the expressions the
    learner should produce; the ``pattern_key`` is the scenario's speech act,
    which is exactly the coordinate ``ep.error_nodes`` stores for a pragmatic
    gap (§4.2).  T4.5 replaces this default with the due cards of the moment.
    """
    return tuple(
        HiddenTarget(text=chunk.text, taxonomy=taxonomy, pattern_key=scenario.speech_act)
        for chunk in scenario.chunks
    )


def start_session(
    *,
    session_id: str,
    user_id: int,
    persona: str | None = None,
    scenario: str | None = None,
    speech_act: str | None = None,
    kind: str = "roleplay",
    engine: str = "cascade",
    profile: str | None = None,
    goal: str = "",
    hidden_targets: Sequence[HiddenTarget] | None = None,
    derive_targets: bool = True,
    acoustic_evidence: Mapping[str, Any] | str | None = None,
    memory: MemoryStore | None = None,
    registry: SessionRegistry | None = None,
    history_turns: int = DEFAULT_HISTORY_TURNS,
) -> TutorSession:
    """Create and register a tutor session (called by ``POST /api/ext/sessions``).

    Selection rules, in order:

    * an explicit ``scenario`` wins; otherwise a ``speech_act`` picks a scenario
      that trains it; otherwise a ``roleplay`` picks one deterministically and a
      free ``conversation`` runs persona-only;
    * an explicit ``persona`` wins; otherwise the persona of the scenario is
      used; otherwise the first persona of ``content/personas.yaml``.

    Every id is validated against ``content/`` — an unknown id raises
    :class:`TutorContentError` instead of starting a session with a silent
    fallback.
    """
    personas = default_personas()
    scenarios = default_scenarios()
    chosen_scenario: Scenario | None = None
    if scenario:
        chosen_scenario = scenarios.get(scenario)
    if persona:
        chosen_persona = personas.get(persona)
        if chosen_scenario is None:
            try:
                chosen_scenario = pick_scenario(
                    speech_act, persona=chosen_persona.id, seed=session_id, catalog=scenarios
                )
            except TutorContentError:
                chosen_scenario = None
    elif chosen_scenario is not None:
        chosen_persona = personas.get(chosen_scenario.persona)
    elif speech_act is not None or kind == "roleplay":
        chosen_scenario = pick_scenario(speech_act, seed=session_id, catalog=scenarios)
        chosen_persona = personas.get(chosen_scenario.persona)
    else:
        chosen_persona = personas.personas[0]

    targets = tuple(hidden_targets) if hidden_targets is not None else ()
    if hidden_targets is None and derive_targets and chosen_scenario is not None:
        targets = scenario_targets(chosen_scenario)
    validate_targets(targets)

    session = TutorSession(
        session_id=str(session_id),
        user_id=int(user_id),
        persona=chosen_persona,
        scenario=chosen_scenario,
        kind=kind,
        engine=engine,
        profile=resolve_profile(engine, profile),
        goal=goal,
        hidden_targets=targets,
        acoustic_evidence=acoustic_evidence,
        memory=memory,
        history_turns=max(int(history_turns), 0),
    )
    (registry or get_registry()).add(session)
    logger.info(
        "tutor session %s started (persona=%s scenario=%s profile=%s engine=%s)",
        session.session_id,
        session.persona.id,
        session.scenario.id if session.scenario else "none",
        session.profile,
        session.engine,
    )
    return session


def tutor_system_prompt(session_id: str, *, registry: SessionRegistry | None = None) -> str:
    """``prefix + tail`` of a live session, flattened for the upstream pipeline.

    This is the whole seam the upstream ``/ws/conversation`` needs (ROADMAP §R2,
    T3.1): the router keeps STT, TTS, barge-in and its own history, and only
    swaps the system prompt for ours when the client opened an ``ep`` session.
    Returns ``""`` for an unknown id so the upstream tutor keeps working.

    The canonical path stays the voice-engine: it fetches
    ``{prefix, tail, profile, flags}`` from ``GET /internal/sessions/{id}/context``
    and streams with ``llm_router`` (T3.3), which keeps the tail out of the
    cached prompt (K2 §5).
    """
    session = (registry or get_registry()).find(session_id)
    if session is None:
        return ""
    context = session.context()
    return f"{context.prefix}\n\n{context.tail}"


# --------------------------------------------------------------------------- #
# One turn
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class TurnResult:
    """What one tutor turn produced (the seam the voice-engine consumes)."""

    session_id: str
    turn_index: int
    text: str
    raw_text: str
    violations: tuple[str, ...]
    profile: str
    prefix_sha256: str
    ending: bool = False
    latency_ms: int = 0
    ttft_ms: int | None = None
    usage_recorded: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "turn_index": self.turn_index,
            "text": self.text,
            "violations": list(self.violations),
            "profile": self.profile,
            "prefix_sha256": self.prefix_sha256,
            "ending": self.ending,
            "latency_ms": self.latency_ms,
            "ttft_ms": self.ttft_ms,
        }


async def _stream(
    router: LLMRouter, profile: str, messages: Sequence[Message], session_id: str
) -> tuple[str, int | None]:
    """Collect a streamed answer, returning ``(text, time_to_first_token_ms)``."""
    started = time.perf_counter()
    first: int | None = None
    parts: list[str] = []
    async for chunk in router.stream(profile, messages, session_id=session_id):
        if first is None:
            first = int((time.perf_counter() - started) * 1000)
        parts.append(chunk)
    return "".join(parts).strip(), first


def _apply_guards(
    session: TutorSession, raw: str, policy: ReplyPolicy | None, *, sentence_cap: bool
) -> GuardedReply:
    """Run the post-checks, including the pronunciation rule of the core prompt."""
    guarded = enforce_reply_policy(raw, policy, sentence_cap=sentence_cap)
    try:
        assert_no_unsupported_pronunciation(guarded.text, session.acoustic_evidence)
    except PromptError:
        guarded = replace(
            guarded, violations=(*guarded.violations, "pronunciation_without_evidence")
        )
    return guarded


def _needs_regeneration(guarded: GuardedReply) -> bool:
    return any(
        violation in guarded.violations
        for violation in ("praise", "pronunciation_without_evidence")
    )


def _update_correction_state(session: TutorSession, guarded: GuardedReply) -> None:
    """Track ``attempt``/``clues_given`` of Appendix A.2 for the next turn.

    ``tutor_core.txt`` reads both fields from ``[SESSION_CONTEXT]``: on the first
    attempt it may only give a self-repair clue, and from ``attempt`` 2 (or once
    a clue was given) it must state the correct form once.  The counters are
    derived from the guards, so they never need a second model call:

    * a reply with a correction cue counts as a clue → ``clues_given += 1`` and
      the learner's next utterance is attempt 2;
    * a reply without a cue means the learner moved on → ``attempt`` resets to 1.
    """
    if guarded.corrections > 0:
        session.clues_given += 1
        session.attempt = min(session.attempt + 1, 2)
    else:
        session.attempt = 1


async def _record_turn_usage(
    session: TutorSession,
    *,
    prompt_chars: int,
    completion_chars: int,
    latency_ms: int,
    ttft_ms: int | None,
    db: AsyncSession | None,
) -> bool:
    """Record the paid call of one turn (estimated tokens, real prices)."""
    try:
        spec = ext_config.profile(session.profile)
    except ext_config.ConfigError as error:  # pragma: no cover - validated earlier
        logger.warning("tutor telemetry skipped: %s", error)
        return False
    provider = str(spec.get("provider") or "router")
    model = str(spec.get("model") or "")
    session_uuid = _uuid_or_none(session.session_id)
    tokens_in = max(1, prompt_chars // CHARS_PER_TOKEN)
    tokens_out = max(1, completion_chars // CHARS_PER_TOKEN)
    meta: dict[str, Any] = {"estimated": True, "turns": session.turn_index}
    if ttft_ms is not None:
        meta["ttft_ms"] = int(ttft_ms)
    recorded = False
    try:
        for unit, quantity in (("tokens_in", tokens_in), ("tokens_out", tokens_out)):
            await record_usage(
                provider=provider,
                model=model,
                unit=unit,
                qty=quantity,
                cost_usd=estimate_cost_usd(session.profile, unit, quantity),
                latency_ms=latency_ms,
                session_id=session_uuid,
                profile=session.profile,
                meta=meta,
                session=db,
            )
            recorded = True
    except Exception as error:  # telemetry never breaks a turn
        logger.warning("tutor usage recording failed: %s", error)
        return False
    if ttft_ms is not None:
        try:
            record_span(
                "llm_ttft",
                float(ttft_ms),
                mode="B" if session.engine == "realtime" else "A",
                session_id=session.session_id,
                turn_index=session.turn_index,
            )
        except Exception as error:  # metrics are best effort
            logger.warning("tutor span recording failed: %s", error)
    return recorded


async def run_turn(
    session_id: str,
    user_text: str,
    *,
    registry: SessionRegistry | None = None,
    router: LLMRouter | None = None,
    db: AsyncSession | None = None,
    policy: ReplyPolicy | None = None,
    now: datetime | None = None,
    regenerate: bool = True,
    record_telemetry: bool = True,
) -> TurnResult:
    """Run one tutor turn: context → stream → guards → telemetry (ROADMAP T3.1)."""
    session = (registry or get_registry()).get(session_id)
    if session.ended:
        raise SessionEndedError(f"session {session.session_id} already ended")
    utterance = " ".join(str(user_text or "").split())
    if not utterance:
        raise TutorError("the learner's utterance is empty")

    session.turn_index += 1
    session.history.append(Turn("user", utterance))
    ending = is_ending_request(utterance)
    if ending:
        session.ending_requested = True
    context = session.context(now=now)
    active_policy = policy or policy_for(session.persona)
    client = router or get_router()

    started = time.perf_counter()
    raw, ttft = await _stream(client, session.profile, context.messages, session.session_id)
    guarded = _apply_guards(session, raw, active_policy, sentence_cap=not ending)
    if regenerate and _needs_regeneration(guarded):
        retry_messages = [*context.messages, Message("system", REGENERATION_NUDGE)]
        retry_raw, retry_ttft = await _stream(
            client, session.profile, retry_messages, session.session_id
        )
        retry_guarded = _apply_guards(session, retry_raw, active_policy, sentence_cap=not ending)
        if len(retry_guarded.violations) <= len(guarded.violations):
            raw, guarded = retry_raw, retry_guarded
            ttft = retry_ttft
    latency_ms = int((time.perf_counter() - started) * 1000)

    usage_recorded = False
    if record_telemetry:
        prompt_chars = sum(len(message.content) for message in context.messages)
        usage_recorded = await _record_turn_usage(
            session,
            prompt_chars=prompt_chars,
            completion_chars=len(raw),
            latency_ms=latency_ms,
            ttft_ms=ttft,
            db=db,
        )

    session.history.append(Turn("assistant", guarded.text))
    _update_correction_state(session, guarded)
    if ending:
        session.ending_generated = True
        session.report = guarded.text
    return TurnResult(
        session_id=session.session_id,
        turn_index=session.turn_index,
        text=guarded.text,
        raw_text=raw,
        violations=guarded.violations,
        profile=session.profile,
        prefix_sha256=context.prefix_sha256,
        ending=ending,
        latency_ms=latency_ms,
        ttft_ms=ttft,
        usage_recorded=usage_recorded,
    )


# --------------------------------------------------------------------------- #
# Ending a session
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class SessionEnd:
    """The ENDING report plus everything the ``session.ended`` event carried."""

    session_id: str
    report: str
    transcript: tuple[dict[str, Any], ...]
    payload: dict[str, Any]
    published_id: str
    ended_at: str
    profile: str
    prefix_sha256: str = ""

    @property
    def turns(self) -> int:
        return len(self.transcript)


def utterance_transcript(session: TutorSession) -> tuple[dict[str, Any], ...]:
    """Per-utterance transcript of the session (``ep.utterances``-shaped).

    Ids are deterministic (``uuid5`` of session + index + speaker) so a consumer
    can deduplicate the event and later reconcile it with the persisted row the
    audit track writes (T4.2).
    """
    rows: list[dict[str, Any]] = []
    for index, turn in enumerate(session.history, start=1):
        speaker = "learner" if turn.role == "user" else "tutor"
        rows.append(
            {
                "utterance_id": str(
                    uuid.uuid5(_UTTERANCE_NAMESPACE, f"{session.session_id}:{index}:{speaker}")
                ),
                "turn_index": index,
                "speaker": speaker,
                "chars": len(turn.text),
                "text": turn.text,
            }
        )
    return tuple(rows)


def session_ended_payload(
    session: TutorSession, *, report: str, reason: str, ended_at: datetime
) -> dict[str, Any]:
    """Payload of ``session.ended`` (§3.7 + the transcript the task requires)."""
    transcript = utterance_transcript(session)
    return {
        "session_id": session.session_id,
        "kind": session.kind,
        "engine": session.engine,
        "profile": session.profile,
        "persona": session.persona.id,
        "scenario": session.scenario.id if session.scenario is not None else None,
        "turns": len(transcript),
        "transcript": list(transcript),
        "report": report,
        "reason": reason,
        "ended_at": ended_at.isoformat().replace("+00:00", "Z"),
        "prefix_sha256": session.prefix_sha256(),
    }


async def end_session(
    session_id: str,
    *,
    reason: str = "manual",
    registry: SessionRegistry | None = None,
    router: LLMRouter | None = None,
    bus: EventBus | None = None,
    db: AsyncSession | None = None,
    policy: ReplyPolicy | None = None,
    now: datetime | None = None,
    publish_event: bool = True,
    record_telemetry: bool = True,
) -> SessionEnd:
    """Ask for the ENDING report (exactly once) and publish ``session.ended``.

    Idempotent: a second call returns the cached :class:`SessionEnd` without
    calling the model or publishing again.  When the learner already said
    ``END SESSION`` the report exists and the model is not asked twice.
    """
    session = (registry or get_registry()).get(session_id)
    if session.end_result is not None:
        return session.end_result

    instant = session.ended_at or now or utcnow()
    session.ended_at = instant
    context = session.context(now=instant)
    report = session.report
    if not session.ending_generated:
        client = router or get_router()
        messages = (*context.messages, Message("user", ENDING_REQUEST))
        active_policy = policy or default_policy()
        started = time.perf_counter()
        raw, ttft = await _stream(client, session.profile, messages, session.session_id)
        guarded = enforce_reply_policy(raw, active_policy, sentence_cap=False)
        latency_ms = int((time.perf_counter() - started) * 1000)
        if record_telemetry:
            await _record_turn_usage(
                session,
                prompt_chars=sum(len(message.content) for message in messages),
                completion_chars=len(raw),
                latency_ms=latency_ms,
                ttft_ms=ttft,
                db=db,
            )
        report = guarded.text
        session.report = report
        session.ending_generated = True

    payload = session_ended_payload(
        session, report=report, reason=reason, ended_at=instant
    )
    published = ""
    if publish_event:
        published = await (bus or get_bus()).publish(
            SESSION_ENDED_EVENT, session.session_id, payload
        )
    session.ended = True
    result = SessionEnd(
        session_id=session.session_id,
        report=report,
        transcript=utterance_transcript(session),
        payload=payload,
        published_id=published,
        ended_at=str(payload["ended_at"]),
        profile=session.profile,
        prefix_sha256=str(payload["prefix_sha256"]),
    )
    session.end_result = result
    logger.info(
        "tutor session %s ended (reason=%s turns=%s published=%s)",
        session.session_id,
        reason,
        len(result.transcript),
        published or "no",
    )
    return result


__all__ = [
    "CHARS_PER_TOKEN",
    "ENDING_REQUEST",
    "ENDING_TRIGGER",
    "ENGINES",
    "REALTIME_PROFILE",
    "SESSION_ENDED_EVENT",
    "SessionEnd",
    "SessionEndedError",
    "SessionRegistry",
    "TurnResult",
    "TutorError",
    "TutorSession",
    "UnknownSessionError",
    "end_session",
    "get_registry",
    "is_ending_request",
    "reset_registry",
    "resolve_profile",
    "run_turn",
    "scenario_targets",
    "session_ended_payload",
    "set_registry",
    "start_session",
    "tutor_system_prompt",
    "utterance_transcript",
]

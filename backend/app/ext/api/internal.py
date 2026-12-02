"""``/internal/*`` — voice-engine to backend contract (ROADMAP T3.3, T4.2, T2.3).

The worker (``services/voice-engine``) runs in ``us-east`` and never touches the
database or the prompts directly: it asks the backend, over HTTPS, with the
``X-Service-Token`` header (§3.7, §3.9).  This module owns that contract.

* ``GET  /sessions/{id}/context`` — static prefix + dynamic tail + provider
  profile + feature flags (§3.4 step 2).  The **prefix** is byte-for-byte
  ``content/prompts/tutor_core.txt`` and nothing else: it never depends on the
  session, because it is the KV-cache key of every call (T2.1).  Persona,
  scenario, goal, hidden targets and acoustic evidence live in the **tail**,
  which is always last (Appendix A.2).  Both halves are rendered by the single
  canonical engine of :mod:`app.ext.tutor.prompting` (T3.1/T2.4) — this module
  owns no template substitution of its own and accepts every token spelling that
  engine accepts (``{{session_type}}``/``{{attempt}}``/``{{clues_given}}``/
  ``{{acoustic_evidence_json_or_none}}`` and the older ones).
* ``POST /sessions/{id}/turns`` — dialogue STT text and per-turn timings.  This
  is **display and telemetry only**: ``transcript_stream`` is never evidence,
  ``transcript_verbatim`` (T4.2, AssemblyAI) is.  The spans feed the p50/p95 of
  §R4.1.
* ``POST /utterances`` — the WAV of one learner turn (T4.2): stored under the
  §3.9 key, attached to the turn's ``ep.utterances`` row (creating it when the
  audio arrives before the dialogue text) and announced with
  ``utterance.recorded``.  The two calls are interchangeable in order because
  each one fills only its own columns.
* ``POST /sessions/{id}/end`` — ends the session and emits ``session.ended``.
* ``POST /usage`` — records the worker's paid calls through
  :func:`app.ext.telemetry.usage.record_usage` (T2.3); prices come from
  ``config/providers.yaml``, never from the payload.
* ``GET  /sessions/{id}/utterances/{turn_index}`` — reads the T4.2 verbatim of one
  recorded turn back into the worker (T5.3): the literal transcript, its word
  timestamps and the canonical metrics recomputed from them.  The traffic is
  *evidence* travelling to the 4/3/2 protocol; it never writes a row.

No route here calls a provider: they write rows and publish events.
"""

from __future__ import annotations

import hashlib
import logging
import os
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Path, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.ext.api.deps import require_service_token
from app.ext.api.sessions import (
    UNPROCESSABLE_STATUS,
    count_turns,
    load_session,
    mark_session_ended,
)
from app.ext.core import config as ext_config
from app.ext.core.clock import utcnow
from app.ext.core.settings import ExtSettings, get_settings
from app.ext.db.models import Utterance, VoiceSession
from app.ext.db.session import session_scope
from app.ext.providers.keys import keys_snapshot
from app.ext.reinjection import (
    InjectionError,
    assert_targets_only_in_tail,
    detect_after_turn,
    session_targets,
    wire_targets,
)
from app.ext.telemetry.spans import SPAN_KINDS, record_turn
from app.ext.telemetry.usage import (
    PriceNotFoundError,
    TelemetryError,
    estimate_cost_usd,
    record_usage,
)
from app.ext.verbatim.errors import (
    VerbatimAudioError,
    VerbatimAudioTooLargeError,
    VerbatimNotFoundError,
    VerbatimStorageError,
)
from app.ext.verbatim.metrics import Word, compute_metrics
from app.ext.verbatim.storage import get_audio_store
from app.ext.verbatim.uploads import (
    SPEAKER_LEARNER,
    UtteranceRecord,
    UtteranceUpload,
    publish_utterance_recorded,
    record_utterance,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["ext:internal"], dependencies=[Depends(require_service_token)])

#: Session kinds that can drive a tutor turn (``ep.voice_sessions.kind``).
KIND_CONVERSATION = "conversation"
KIND_ROLEPLAY = "roleplay"
KIND_FOUR_THREE_TWO = "four_three_two"
SESSION_KINDS: tuple[str, ...] = (KIND_CONVERSATION, KIND_ROLEPLAY, KIND_FOUR_THREE_TWO)

#: Placeholder values of the tutor counters the voice worker does not track yet:
#: ``tutor_core.txt`` reads them from ``[SESSION_CONTEXT]`` and T3.1 owns the real
#: self-repair counter (``app.ext.tutor.service``); a voice turn always starts at
#: attempt 1 with no clue given.
INITIAL_ATTEMPT = 1
INITIAL_CLUES_GIVEN = 0

#: Rendered when the session did not choose a persona (the tail still needs a value).
NO_PERSONA = "none"

_MODE_BY_ENGINE: dict[str, Literal["A", "B"]] = {"cascade": "A", "realtime": "B"}

#: Provider profiles the cascade mode needs beside the LLM (§2.3).
STT_PROFILE = "stt_stream"
TTS_PROFILE = "tts_reference"

#: Profile used by Mode B (T4.1); the LLM of the session is not a cascade profile.
REALTIME_PROFILE = "realtime"


class ContextAssemblyError(RuntimeError):
    """The canonical prompts cannot be assembled into a session context."""


# --------------------------------------------------------------------------- #
# Canonical template engine (T3.1 / T2.4) — imported lazily, never duplicated
# --------------------------------------------------------------------------- #
def _prompting() -> Any:
    """Return :mod:`app.ext.tutor.prompting`, the only template engine we use.

    The import is lazy on purpose: that module imports ``llm_router`` at module
    level, which the upstream backend image installs but a bare development venv
    may not have — importing this router must not depend on it (§3.1, rule 1).
    """
    try:
        from app.ext.tutor import prompting
    except ImportError as error:  # pragma: no cover - depends on the checkout
        raise ContextAssemblyError(
            "app.ext.tutor.prompting is unavailable (it needs the llm_router package); "
            "install it with `pip install -e packages/llm_router`"
        ) from error
    return prompting


def _tutor_content() -> Any:
    """Return :mod:`app.ext.tutor.personas` (persona/scenario catalogs)."""
    try:
        from app.ext.tutor import personas
    except ImportError as error:  # pragma: no cover - depends on the checkout
        raise ContextAssemblyError(
            "app.ext.tutor.personas is unavailable (it needs the llm_router package)"
        ) from error
    return personas


def _tutor_targets(hidden_targets: Sequence[HiddenTarget]) -> list[Any]:
    """Convert the wire DTOs into the canonical ``HiddenTarget`` of T3.1.

    A target without a ``(taxonomy, pattern_key)`` coordinate renders as
    ``pattern: none/none``: the reinjection seam of T4.5 always sends a real
    coordinate, and inventing one here would point the insight at the wrong
    ``ep.error_nodes`` row.
    """
    prompting = _prompting()
    return [
        prompting.HiddenTarget(
            text=target.target_sentence,
            taxonomy=target.taxonomy or "none",
            pattern_key=target.pattern_key or "none",
        )
        for target in hidden_targets
    ]


def render_tail(
    *,
    template: str | None = None,
    kind: str = KIND_CONVERSATION,
    engine: str = "cascade",
    persona_id: str | None = None,
    scenario_id: str | None = None,
    goal: str = "",
    hidden_targets: Sequence[HiddenTarget] = (),
    acoustic_evidence: str | None = None,
    now: datetime | None = None,
    attempt: int = INITIAL_ATTEMPT,
    clues_given: int = INITIAL_CLUES_GIVEN,
    persona_block: str = "",
    scenario_block: str = "",
) -> str:
    """Render Appendix A.2 through :func:`app.ext.tutor.prompting.render_tail`.

    Every template spelling of the canonical block is accepted, and an unknown
    ``{{token}}`` raises :class:`ContextAssemblyError` before a literal could
    reach a paid model.  The wrapper exists only to translate the T3.1 exceptions
    into this module's error and to default the template to the canonical file.
    """
    prompting = _prompting()
    try:
        text = prompting.render_tail(
            template=template if template is not None else prompting.read_prompt_file(
                prompting.TAIL_PROMPT
            ),
            engine=engine,
            persona_id=persona_id or NO_PERSONA,
            scenario_id=scenario_id,
            goal=goal,
            kind=kind,
            targets=_tutor_targets(hidden_targets),
            evidence=acoustic_evidence,
            now=now,
            attempt=attempt,
            clues_given=clues_given,
            persona_block=persona_block,
            scenario_block=scenario_block,
        )
    except prompting.PromptError as error:
        raise ContextAssemblyError(str(error)) from error
    return text


def render_prefix() -> str:
    """The static prefix: ``content/prompts/tutor_core.txt`` and nothing else."""
    prompting = _prompting()
    try:
        return prompting.read_prompt_file(prompting.CORE_PROMPT)
    except prompting.PromptError as error:  # pragma: no cover - missing checkout
        raise ContextAssemblyError(str(error)) from error


def learner_goal() -> str:
    """Learner goal line of the tail (``EP_LEARNER_GOAL``, §3.9).

    ``ep.voice_sessions`` has no column for the goal yet, so it comes from the
    environment; when it is unset the canonical renderer writes ``not provided``.
    """
    return os.environ.get("EP_LEARNER_GOAL", "").strip()


def sha256_text(text: str) -> str:
    """SHA-256 of the UTF-8 bytes of ``text`` (prefix identity)."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# DTOs of the context route
# --------------------------------------------------------------------------- #
class ProviderRef(BaseModel):
    """One resolved provider profile; the ids come from ``config/providers.yaml``."""

    profile: str
    provider: str
    model: str


class SessionContextProfile(BaseModel):
    """Which engine the worker must build, and with which profiles (§2.3)."""

    mode: Literal["A", "B"]
    llm: ProviderRef
    stt: ProviderRef | None = None
    tts: ProviderRef | None = None


class SessionContextFlags(BaseModel):
    """The flags the worker needs; every value is read from ``config/flags.yaml``."""

    active_profile: str
    voice_profile: str
    realtime: bool
    capt_primary: bool
    capt_cefr: bool
    capt_local: bool
    azure_tier: str
    session_audit_timeout_s: int
    audio_retention_days: int


class HiddenTarget(BaseModel):
    """One expression the tutor must steer the learner into producing (§3.4)."""

    target_sentence: str = Field(min_length=1, max_length=400)
    taxonomy: str = Field(default="", max_length=64)
    pattern_key: str = Field(default="", max_length=128)


class SessionContextResponse(BaseModel):
    """Answer of ``GET /internal/sessions/{id}/context`` (§3.4 step 2)."""

    session_id: uuid.UUID
    user_id: int
    kind: str
    engine: str
    mode: Literal["A", "B"]
    persona: str | None = None
    scenario: str | None = None
    started_at: datetime
    ended_at: datetime | None = None
    #: ``content/prompts/tutor_core.txt``, byte for byte (KV-cache key).
    prefix: str
    #: SHA-256 of ``prefix``: the worker asserts it never changes (T2.1).
    prefix_sha256: str
    #: ``content/prompts/tutor_tail.txt`` rendered for this session, at the end.
    tail: str
    profile: SessionContextProfile
    flags: SessionContextFlags
    hidden_targets: list[HiddenTarget] = Field(default_factory=list)
    acoustic_evidence: str | None = None


# --------------------------------------------------------------------------- #
# Context assembly
# --------------------------------------------------------------------------- #
def _provider_ref(profile_name: str) -> ProviderRef:
    spec = ext_config.profile(profile_name)
    return ProviderRef(
        profile=profile_name,
        provider=str(spec.get("provider", "")),
        model=str(spec.get("model", "")),
    )


def _as_bool(value: Any, default: bool = False) -> bool:
    return bool(default if value is None else value)


def session_flags(
    *, mode: Literal["A", "B"], settings: ExtSettings | None = None
) -> SessionContextFlags:
    """Flags of the active budget profile (§2.5) plus the operational limits."""
    cfg = settings or get_settings()
    active = ext_config.active_profile()
    profile_flags = ext_config.profile_flags(active)
    root = ext_config.flags()
    audit = root.get("audit") or {}
    return SessionContextFlags(
        active_profile=active,
        voice_profile=str(profile_flags.get("voice_profile", "voice_fast")),
        realtime=_as_bool(profile_flags.get("realtime")),
        capt_primary=_as_bool(profile_flags.get("capt_primary")),
        capt_cefr=_as_bool(profile_flags.get("capt_cefr")),
        capt_local=_as_bool(profile_flags.get("capt_local")),
        azure_tier=str(profile_flags.get("azure_tier", "F0")),
        session_audit_timeout_s=int(
            audit.get("session_audit_timeout_s", cfg.EP_SESSION_AUDIT_TIMEOUT_S)
        ),
        audio_retention_days=int(
            root.get("audio_retention_days", cfg.EP_AUDIO_RETENTION_DAYS)
        ),
    )


def session_profile(*, mode: str, voice_profile: str) -> SessionContextProfile:
    """Resolve the profiles of one mode from ``config/providers.yaml``."""
    if mode == "B":
        return SessionContextProfile(mode="B", llm=_provider_ref(REALTIME_PROFILE))
    return SessionContextProfile(
        mode="A",
        llm=_provider_ref(voice_profile),
        stt=_provider_ref(STT_PROFILE),
        tts=_provider_ref(TTS_PROFILE),
    )


def _persona_block(persona_id: str | None) -> str:
    """``[PERSONA]`` block of the tail, or empty when the session has none."""
    if not persona_id:
        return ""
    personas = _tutor_content()
    try:
        persona = personas.default_personas().get(persona_id)
    except personas.TutorContentError:
        logger.warning("persona %r is not in content/personas.yaml", persona_id)
        return ""
    return personas.render_persona_block(persona)


def _scenario_block(scenario_id: str | None) -> str:
    """``[SCENARIO]`` block of the tail, or empty when the session has none."""
    if not scenario_id:
        return ""
    personas = _tutor_content()
    try:
        scenario = personas.default_scenarios().get(scenario_id)
        speech_act = personas.default_scenarios().speech_act(scenario.speech_act)
    except personas.TutorContentError:
        logger.warning("scenario %r is not in content/scenarios/pragmatics.yaml", scenario_id)
        return ""
    return personas.render_scenario_block(scenario, speech_act=speech_act)


def build_session_context(
    row: VoiceSession,
    *,
    now: datetime | None = None,
    settings: ExtSettings | None = None,
    hidden_targets: Sequence[HiddenTarget] = (),
    acoustic_evidence: str | None = None,
) -> SessionContextResponse:
    """Assemble prefix + tail + profile + flags for one session (§3.4 step 2).

    The prefix is read from disk on every call (it is small and the file is the
    single source of truth); it is *never* composed from session data, so its
    hash is stable for the whole conversation — which is what keeps the
    provider's prompt cache warm across turns.
    """
    moment = now or utcnow()
    if row.kind not in SESSION_KINDS:
        raise ContextAssemblyError(
            f"voice session kind {row.kind!r} cannot drive a tutor turn; "
            f"expected one of {SESSION_KINDS}"
        )
    mode = _MODE_BY_ENGINE.get(row.engine, "A")
    flags = session_flags(mode=mode, settings=settings)
    prefix = render_prefix()
    tail = render_tail(
        kind=row.kind,
        engine=row.engine,
        persona_id=row.persona,
        scenario_id=row.scenario,
        goal=learner_goal(),
        hidden_targets=hidden_targets,
        acoustic_evidence=acoustic_evidence,
        now=moment,
        persona_block=_persona_block(row.persona),
        scenario_block=_scenario_block(row.scenario),
    )
    return SessionContextResponse(
        session_id=row.id,
        user_id=row.user_id,
        kind=row.kind,
        engine=row.engine,
        mode=mode,
        persona=row.persona,
        scenario=row.scenario,
        started_at=row.started_at,
        ended_at=row.ended_at,
        prefix=prefix,
        prefix_sha256=sha256_text(prefix),
        tail=tail,
        profile=session_profile(mode=mode, voice_profile=flags.voice_profile),
        flags=flags,
        hidden_targets=list(hidden_targets),
        acoustic_evidence=acoustic_evidence,
    )


# --------------------------------------------------------------------------- #
# DTOs of the turn route
# --------------------------------------------------------------------------- #
class TurnTimings(BaseModel):
    """Per-turn spans of T2.3, keyed with the span kinds of that contract."""

    stt: float | None = Field(default=None, ge=0)
    eot: float | None = Field(default=None, ge=0)
    llm_ttft: float | None = Field(default=None, ge=0)
    tts_ttfb: float | None = Field(default=None, ge=0)
    network: float | None = Field(default=None, ge=0)
    total: float | None = Field(default=None, ge=0)


class TurnIn(BaseModel):
    """One side of one turn, as the worker measured it."""

    turn_index: int = Field(ge=0, le=100_000)
    speaker: Literal["learner", "tutor", "other"]
    #: Dialogue STT text: display only, never evidence (P4).
    text: str = Field(default="", max_length=4000)
    duration_ms: int | None = Field(default=None, ge=0, le=3_600_000)
    barge_in: bool = False
    timings: TurnTimings = Field(default_factory=TurnTimings)


class TurnsRequest(BaseModel):
    """Both sides of a turn, in one round trip (latency matters, T3.3)."""

    turns: list[TurnIn] = Field(min_length=1, max_length=8)


class TurnCreated(BaseModel):
    turn_index: int
    speaker: str
    utterance_id: uuid.UUID
    created: bool


class TurnsResponse(BaseModel):
    session_id: uuid.UUID
    turns: list[TurnCreated]


class UtteranceUploaded(BaseModel):
    """Answer of ``POST /internal/utterances`` (T4.2, §3.4 steps 3–4)."""

    utterance_id: uuid.UUID
    session_id: uuid.UUID
    turn_index: int
    speaker: str
    audio_s3_uri: str
    duration_ms: int | None = None
    #: True when this call created the ``ep.utterances`` row (audio-first order).
    created: bool
    #: True when the audio was attached to a row that only had the dialogue text.
    attached: bool


# --------------------------------------------------------------------------- #
# DTOs of the turn-verbatim route (T4.2 evidence read back by T5.3)
# --------------------------------------------------------------------------- #
class VerbatimWord(BaseModel):
    """One transcribed word with its timestamps, in milliseconds (``words_json``)."""

    text: str
    #: Milliseconds from the start of the turn's WAV (the T4.2 payload unit).
    start: float = Field(ge=0)
    end: float = Field(ge=0)
    confidence: float | None = None


class VerbatimMetrics(BaseModel):
    """The canonical T4.2 metrics, recomputed from the stored word timeline."""

    words: int = Field(ge=0)
    fillers: int = Field(ge=0)
    pb_fillers: int = Field(ge=0)
    fillers_per_100_words: float
    wpm: float | None = None
    articulation_rate: float | None = None
    mean_length_run: float | None = None
    long_pause_count: int = Field(ge=0)


class TurnVerbatimResponse(BaseModel):
    """Answer of ``GET /internal/sessions/{id}/utterances/{turn_index}`` (T5.3)."""

    utterance_id: uuid.UUID
    turn_index: int
    #: Literal transcript (disfluencies kept); ``None`` while the worker has not
    #: transcribed the turn yet — never the dialogue STT (principle P4).
    transcript_verbatim: str | None = None
    duration_ms: int | None = None
    words: list[VerbatimWord] = Field(default_factory=list)
    #: Recomputed with ``app.ext.verbatim.metrics.compute_metrics``; ``None`` when
    #: there is no verbatim yet, so a caller can never read invented numbers.
    metrics: VerbatimMetrics | None = None
    #: True while the T4.2 worker has not written the verbatim of this turn.
    verbatim_pending: bool = True


class InternalSessionEndResponse(BaseModel):
    session_id: uuid.UUID
    ended_at: datetime
    already_ended: bool
    turns: int


# --------------------------------------------------------------------------- #
# DTOs of the usage route
# --------------------------------------------------------------------------- #
class UsageRecordIn(BaseModel):
    """One paid call of the worker; the price is resolved by the backend."""

    provider: str = Field(min_length=1, max_length=64)
    model: str = Field(min_length=1, max_length=160)
    unit: str = Field(min_length=1, max_length=32)
    qty: float = Field(ge=0)
    profile: str = Field(default="", max_length=64)
    #: When omitted the backend prices ``(profile, unit, qty)`` from providers.yaml.
    cost_usd: float | None = Field(default=None, ge=0)
    latency_ms: int | None = Field(default=None, ge=0)
    meta: dict[str, Any] = Field(default_factory=dict)


class UsageRequest(BaseModel):
    """Telemetry of one turn (or of a batch of calls)."""

    session_id: uuid.UUID | None = None
    mode: Literal["A", "B"] = "A"
    turn_index: int | None = Field(default=None, ge=0)
    records: list[UsageRecordIn] = Field(default_factory=list, max_length=32)
    #: ``{"stt": 120.0, "eot": 45.0, ...}`` — keys must be T2.3 span kinds.
    spans: dict[str, float] = Field(default_factory=dict)


class UsageResponse(BaseModel):
    recorded: int
    span_count: int
    usage_ids: list[int] = Field(default_factory=list)
    cost_usd: float = 0.0


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
@router.get("/health")
async def internal_health() -> dict[str, str]:
    """Liveness probe used by the voice-engine before it opens a session."""
    return {"status": "ok"}


@router.get("/providers/keys")
async def get_provider_keys() -> dict[str, dict[str, str]]:
    """Effective BYOK keys of the configured providers (plan §1).

    The voice-engine reads its provider keys here when its own environment has
    none: the backend is the single owner of the encrypted store.  The body
    travels over the authenticated ``/internal`` channel only and is never
    exposed to the browser.
    """
    async with session_scope() as session:
        snapshot = await keys_snapshot(session=session)
    return {"keys": snapshot}


@router.get("/sessions/{session_id}/context", response_model=SessionContextResponse)
async def get_session_context(session_id: uuid.UUID) -> SessionContextResponse:
    """Prefix + tail + provider profile + flags (§3.4 step 2).

    T4.5: the ``[HIDDEN_TARGETS]`` block of the tail carries the targets selected
    for this session (``app.ext.reinjection``).  They are checked to be in the tail
    and *only* there before the payload leaves the process; a leak or a missing
    bullet falls back to a target-less tail instead of sending a corrupted context
    to a paid model.
    """
    async with session_scope() as session:
        row = await load_session(session, session_id)
        targets = await session_targets(session, row)
        if not targets:
            return build_session_context(row)
        payload = build_session_context(
            row,
            hidden_targets=[HiddenTarget(**wire) for wire in wire_targets(targets)],
        )
        try:
            assert_targets_only_in_tail(targets, prefix=payload.prefix, tail=payload.tail)
        except InjectionError as error:  # pragma: no cover - guarded by the suite
            logger.error("reinjection: refusing the tail of %s: %s", session_id, error)
            return build_session_context(row)
        return payload


@router.post("/sessions/{session_id}/turns", response_model=TurnsResponse)
async def post_turns(session_id: uuid.UUID, payload: TurnsRequest) -> TurnsResponse:
    """Persist the dialogue text and timings of one turn (display + telemetry).

    Idempotent on ``(session_id, turn_index, speaker)`` — the table has that
    unique constraint and the worker may retry after a timeout.  Ending the
    session closes the door: a turn that arrives afterwards is a 409.

    T4.5: after the turns are committed, every learner turn of this request goes
    through the spontaneous-use detector (``app.ext.reinjection.detect_after_turn``),
    which writes at most one ``spontaneous_live`` review per target.  Detection runs
    in its own transaction and never fails the request: the turns are the evidence,
    the review is an enhancement.
    """
    learner_turns: list[Utterance] = []
    async with session_scope() as session:
        row = await load_session(session, session_id)
        if row.ended_at is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"voice session {session_id} already ended",
            )
        created: list[TurnCreated] = []
        for turn in payload.turns:
            existing = await session.scalar(
                select(Utterance).where(
                    Utterance.session_id == session_id,
                    Utterance.turn_index == turn.turn_index,
                    Utterance.speaker == turn.speaker,
                )
            )
            if existing is not None:
                # The audio of this turn may have arrived first (POST /utterances,
                # T4.2): the dialogue text is *attached* to the same row, and the
                # verbatim columns stay untouched — the dialogue STT is never
                # evidence (P4).
                if existing.transcript_stream is None and turn.text:
                    existing.transcript_stream = turn.text
                if existing.duration_ms is None and turn.duration_ms is not None:
                    existing.duration_ms = turn.duration_ms
                await session.flush()
                if turn.speaker == "learner":
                    learner_turns.append(existing)
                created.append(
                    TurnCreated(
                        turn_index=existing.turn_index,
                        speaker=existing.speaker,
                        utterance_id=existing.id,
                        created=False,
                    )
                )
                continue
            utterance = Utterance(
                session_id=session_id,
                user_id=row.user_id,
                turn_index=turn.turn_index,
                speaker=turn.speaker,
                duration_ms=turn.duration_ms,
                transcript_stream=turn.text or None,
            )
            session.add(utterance)
            await session.flush()
            created.append(
                TurnCreated(
                    turn_index=utterance.turn_index,
                    speaker=utterance.speaker,
                    utterance_id=utterance.id,
                    created=True,
                )
            )
            if turn.speaker == "learner":
                learner_turns.append(utterance)
                record_turn(
                    mode=_MODE_BY_ENGINE.get(row.engine, "A"),
                    session_id=str(session_id),
                    turn_index=turn.turn_index,
                    stt_ms=turn.timings.stt,
                    eot_ms=turn.timings.eot,
                    llm_ttft_ms=turn.timings.llm_ttft,
                    tts_ttfb_ms=turn.timings.tts_ttfb,
                    network_ms=turn.timings.network,
                )
            logger.info(
                "turn %s/%s recorded (speaker=%s chars=%d barge_in=%s)",
                session_id,
                turn.turn_index,
                turn.speaker,
                len(turn.text),
                turn.barge_in,
            )
        response = TurnsResponse(session_id=session_id, turns=created)
    for utterance in learner_turns:
        async with session_scope() as detection:
            await detect_after_turn(detection, row, utterance)
    return response


def _uploaded(record: UtteranceRecord) -> UtteranceUploaded:
    return UtteranceUploaded(
        utterance_id=record.utterance_id,
        session_id=record.session_id,
        turn_index=record.turn_index,
        speaker=record.speaker,
        audio_s3_uri=record.audio_s3_uri,
        duration_ms=record.duration_ms,
        created=record.created,
        attached=record.attached,
    )


@router.post("/utterances", response_model=UtteranceUploaded)
async def post_utterance(
    session_id: Annotated[uuid.UUID, Form()],
    turn_index: Annotated[int, Form(ge=0, le=100_000)],
    file: Annotated[UploadFile, File()],
    speaker: Annotated[Literal["learner", "tutor", "other"], Form()] = SPEAKER_LEARNER,
) -> UtteranceUploaded:
    """Store one learner turn's WAV and publish ``utterance.recorded`` (T4.2).

    This is the backend half of the audio fork: the voice-engine sends the WAV of
    a finished turn as ``multipart/form-data`` (``session_id``, ``turn_index``,
    ``speaker``, ``file``) and gets back the row it belongs to.  The endpoint:

    * requires the service token (the whole ``/internal`` router does);
    * accepts only WAV PCM16 16 kHz mono (ADR-006) and refuses more than
      :data:`~app.ext.verbatim.storage.MAX_WAV_BYTES` (413);
    * is idempotent on ``(session_id, turn_index, speaker)``: a retried upload
      finds the row with audio and reports ``created=False``;
    * never writes ``transcript_stream`` — audio is not a transcript — and never
      overwrites ``transcript_verbatim`` (that is the worker's, T4.2).
    """
    wav = await file.read()
    if not wav:
        raise HTTPException(
            status_code=UNPROCESSABLE_STATUS, detail="the uploaded WAV is empty"
        )
    upload = UtteranceUpload(
        session_id=session_id,
        turn_index=turn_index,
        speaker=speaker,
        wav=wav,
    )
    try:
        async with session_scope() as session:
            record = await record_utterance(session, upload, store=get_audio_store())
    except VerbatimNotFoundError as error:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(error)
        ) from error
    except VerbatimAudioTooLargeError as error:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail=str(error)
        ) from error
    except VerbatimAudioError as error:
        raise HTTPException(
            status_code=UNPROCESSABLE_STATUS,
            detail=str(error),
        ) from error
    except VerbatimStorageError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(error)
        ) from error
    # Only after the row is committed: a consumer is another process (T4.2).
    await publish_utterance_recorded(record)
    logger.info(
        "utterance %s for turn %s/%s (%d ms, created=%s attached=%s)",
        record.utterance_id,
        record.session_id,
        record.turn_index,
        record.duration_ms,
        record.created,
        record.attached,
    )
    return _uploaded(record)


def _stored_timeline(words_json: Mapping[str, Any] | None) -> list[Word]:
    """Rebuild the ``Word`` timeline stored in ``ep.utterances.words_json``.

    The payload is the T4.2 ``words_payload`` shape, whose timestamps are
    milliseconds from the start of the WAV.  A malformed timeline yields an empty
    list: the route then reports the metrics as unavailable instead of computing
    them from half a transcript.
    """
    if not isinstance(words_json, Mapping):
        return []
    raw = words_json.get("words")
    if not isinstance(raw, list):
        return []
    timeline: list[Word] = []
    for item in raw:
        if not isinstance(item, Mapping):
            return []
        if item.get("text") is None or item.get("start") is None or item.get("end") is None:
            return []
        try:
            confidence = item.get("confidence")
            timeline.append(
                Word(
                    text=str(item["text"]),
                    start_ms=float(item["start"]),
                    end_ms=float(item["end"]),
                    confidence=float(confidence) if confidence is not None else None,
                )
            )
        except (TypeError, ValueError):
            return []
    return timeline


def _stored_duration_ms(row: Utterance) -> int | None:
    """The turn duration: the WAV length when known, else the payload's value."""
    if row.duration_ms is not None:
        return int(row.duration_ms)
    payload = row.words_json if isinstance(row.words_json, Mapping) else {}
    raw = payload.get("audio_duration_ms")
    if raw is None:
        return None
    try:
        return int(round(float(raw)))
    except (TypeError, ValueError):
        return None


def _turn_metrics(timeline: Sequence[Word], duration_ms: int | None) -> VerbatimMetrics | None:
    """Apply the canonical T4.2 formulas to the stored timeline (pure)."""
    if not timeline:
        return None
    computed = compute_metrics(timeline, duration_ms=duration_ms)
    return VerbatimMetrics(
        words=computed.words,
        fillers=computed.fillers,
        pb_fillers=computed.pb_fillers,
        fillers_per_100_words=computed.fillers_per_100_words,
        wpm=computed.wpm,
        articulation_rate=computed.articulation_rate,
        mean_length_run=computed.mean_length_run,
        # The timeline exists here, so the count was measured; the coalesce only
        # satisfies the type of the unmeasured (``None``) branch of the metrics.
        long_pause_count=int(computed.long_pause_count or 0),
    )


@router.get(
    "/sessions/{session_id}/utterances/{turn_index}",
    response_model=TurnVerbatimResponse,
)
async def get_turn_verbatim(
    session_id: uuid.UUID,
    turn_index: Annotated[int, Path(ge=0, le=100_000)],
    speaker: Literal["learner", "tutor", "other"] = "learner",
) -> TurnVerbatimResponse:
    """Read back the T4.2 verbatim of one recorded turn (T5.3, §3.7).

    The 4/3/2 protocol records one delivery per round through the audio fork and
    needs the literal transcript of that turn back in the worker to compute its
    per-round metrics and its self-repair prompts.  The route:

    * requires the service token (the whole ``/internal`` router does);
    * answers **404** when the turn does not exist (wrong session, index or
      speaker) — a turn creation is asynchronous, so a missing turn is not an
      error of the worker;
    * answers **200 with** ``verbatim_pending: true`` when the row exists but the
      T4.2 worker has not transcribed it yet: the callers move on and never see a
      fabricated metric;
    * recomputes ``metrics`` with :func:`app.ext.verbatim.metrics.compute_metrics`
      from the stored word timeline, so the numbers are the canonical ones even if
      an older row carried a different payload;
    * never returns ``transcript_stream``: the dialogue STT is display only and
      never evidence (principle P4).
    """
    async with session_scope() as session:
        row = await session.scalar(
            select(Utterance).where(
                Utterance.session_id == session_id,
                Utterance.turn_index == turn_index,
                Utterance.speaker == speaker,
            )
        )
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=(
                    f"utterance {turn_index!r} ({speaker}) of session {session_id} "
                    "does not exist"
                ),
            )
        timeline = _stored_timeline(row.words_json)
        duration_ms = _stored_duration_ms(row)
        if row.transcript_verbatim is None:
            return TurnVerbatimResponse(
                utterance_id=row.id,
                turn_index=row.turn_index,
                duration_ms=duration_ms,
            )
        return TurnVerbatimResponse(
            utterance_id=row.id,
            turn_index=row.turn_index,
            transcript_verbatim=row.transcript_verbatim,
            duration_ms=duration_ms,
            words=[
                VerbatimWord(
                    text=word.text,
                    start=word.start_ms,
                    end=word.end_ms,
                    confidence=word.confidence,
                )
                for word in timeline
            ],
            metrics=_turn_metrics(timeline, duration_ms),
            verbatim_pending=False,
        )


@router.post("/sessions/{session_id}/end", response_model=InternalSessionEndResponse)
async def end_session(session_id: uuid.UUID) -> InternalSessionEndResponse:
    """End the session from the worker side and emit ``session.ended`` (§3.4 step 7)."""
    async with session_scope() as session:
        row = await load_session(session, session_id)
        state = await mark_session_ended(session, row)
        turns = await count_turns(session, session_id)
    return InternalSessionEndResponse(
        session_id=session_id,
        ended_at=state.ended_at,
        already_ended=state.already_ended,
        turns=turns,
    )


def _resolve_cost(record: UsageRecordIn) -> float:
    """Price a record: explicit ``cost_usd`` wins, otherwise providers.yaml."""
    if record.cost_usd is not None:
        return float(record.cost_usd)
    if not record.profile:
        raise HTTPException(
            status_code=UNPROCESSABLE_STATUS,
            detail=(
                "cost_usd is required when no provider profile is given: the backend "
                "cannot price a call without a config/providers.yaml profile"
            ),
        )
    try:
        return float(estimate_cost_usd(record.profile, record.unit, record.qty))
    except PriceNotFoundError as error:
        raise HTTPException(
            status_code=UNPROCESSABLE_STATUS, detail=str(error)
        ) from error


@router.post("/usage", response_model=UsageResponse)
async def post_usage(payload: UsageRequest) -> UsageResponse:
    """Record the worker's paid calls and spans (T2.3, ``ep.provider_usage``).

    Delegates to :func:`app.ext.telemetry.usage.record_usage`, so the monthly cap
    and the metrics-only rule of T2.3 apply unchanged.  Spans are not provider
    rows: they go to the in-process ring that feeds ``GET /api/ext/usage``.
    """
    unknown = sorted(set(payload.spans) - set(SPAN_KINDS))
    if unknown:
        raise HTTPException(
            status_code=UNPROCESSABLE_STATUS,
            detail=f"unknown span kinds {unknown}; T2.3 defines {list(SPAN_KINDS)}",
        )
    negative = sorted(name for name, value in payload.spans.items() if value < 0)
    if negative:
        raise HTTPException(
            status_code=UNPROCESSABLE_STATUS,
            detail=f"span values cannot be negative: {negative}",
        )
    costs = [_resolve_cost(record) for record in payload.records]
    usage_ids: list[int] = []
    async with session_scope() as session:
        if payload.session_id is not None:
            await load_session(session, payload.session_id)
        for record, cost in zip(payload.records, costs, strict=True):
            try:
                usage_ids.append(
                    await record_usage(
                        provider=record.provider,
                        model=record.model,
                        unit=record.unit,
                        qty=record.qty,
                        cost_usd=cost,
                        latency_ms=record.latency_ms,
                        session_id=payload.session_id,
                        profile=record.profile,
                        meta=record.meta,
                        session=session,
                    )
                )
            except TelemetryError as error:
                raise HTTPException(
                    status_code=UNPROCESSABLE_STATUS, detail=str(error)
                ) from error
        span_count = 0
        if payload.spans:
            span_count = len(
                record_turn(
                    mode=payload.mode,
                    session_id=str(payload.session_id) if payload.session_id else None,
                    turn_index=payload.turn_index,
                    stt_ms=payload.spans.get("stt"),
                    eot_ms=payload.spans.get("eot"),
                    llm_ttft_ms=payload.spans.get("llm_ttft"),
                    tts_ttfb_ms=payload.spans.get("tts_ttfb"),
                    network_ms=payload.spans.get("network"),
                )
            )
    return UsageResponse(
        recorded=len(usage_ids),
        span_count=span_count,
        usage_ids=usage_ids,
        cost_usd=round(sum(costs), 6),
    )


# TODO(T5.1): the acoustic-evidence block of the tail is updated from LiveKit data
#             (§3.4 step 6); today ``build_session_context`` renders ``none``.
# T4.5: done — the hidden targets come from ``app.ext.reinjection`` (selected at
# session creation and reused by ``GET /sessions/{id}/context``); the endpoint still
# renders ``- none`` when the learner has no due, non-mastered card.


__all__ = [
    "ContextAssemblyError",
    "HiddenTarget",
    "INITIAL_ATTEMPT",
    "INITIAL_CLUES_GIVEN",
    "KIND_CONVERSATION",
    "KIND_FOUR_THREE_TWO",
    "KIND_ROLEPLAY",
    "NO_PERSONA",
    "ProviderRef",
    "SESSION_KINDS",
    "SessionContextFlags",
    "SessionContextProfile",
    "SessionContextResponse",
    "TurnIn",
    "TurnTimings",
    "TurnVerbatimResponse",
    "TurnsRequest",
    "TurnsResponse",
    "UtteranceUploaded",
    "UsageRecordIn",
    "UsageRequest",
    "UsageResponse",
    "VerbatimMetrics",
    "VerbatimWord",
    "build_session_context",
    "get_provider_keys",
    "get_turn_verbatim",
    "learner_goal",
    "post_turns",
    "post_utterance",
    "post_usage",
    "render_prefix",
    "render_tail",
    "router",
    "session_flags",
    "session_profile",
    "sha256_text",
]

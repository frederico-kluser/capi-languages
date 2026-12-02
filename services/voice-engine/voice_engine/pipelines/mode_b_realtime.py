"""Mode B: the server-side full-duplex bridge of ROADMAP §3.4 / T4.1 (ADR-009).

The learner's audio keeps entering through LiveKit (São Paulo edge → worker in
``us-east``); what changes in Mode B is step 3 of §3.4: instead of the cascade the
worker opens a **server-side** WebSocket to ``{OPENAI_BASE_URL}/realtime`` and
bridges the room to ``gpt-realtime-2.1``.  The provider key stays in the worker
(ADR-009, §3.1 rule 6): nothing in this module is ever shipped to a browser.

What this module guarantees, and its tests assert:

* **the session handshake is the one §R1 verified** — ``semantic_vad`` with
  ``eagerness: auto`` lives in ``session.audio.input.turn_detection`` (not in
  ``session.turn_detection``), and ``conversation: "none"`` is *only* sent inside
  ``response.create`` (out-of-band responses), never in ``session.update``;
* **the prompt is Appendix A.1b** — ``content/prompts/realtime_variant.txt`` plus
  the rendered A.2 tail, so the persona and the correction/pronunciation rules
  are the same ones Mode A uses;
* **the transcript is display-only** — both sides of a turn go to
  ``/internal/sessions/{id}/turns`` as dialogue text (``transcript_stream``); the
  verbatim evidence is T4.2's, and this module has no field, payload key or route
  that could write ``transcript_verbatim``;
* **out-of-band responses never pollute the conversation** — they are requested
  with ``response.conversation: "none"``, their transcript is kept apart
  (:attr:`ModeBRealtimePipeline.diagnoses`) and their audio never reaches the room
  nor :attr:`ModeBRealtimePipeline.history`;
* **the fork hook is the Mode A one** — every learner turn is handed, once, as
  ``LearnerTurnAudio`` (the exact PCM16 the Realtime socket received) to the
  injected :class:`LearnerTurnFork`, which is the seam ``pipelines/fork.py``
  (T4.2) plugs into so the turn becomes ``ep.utterances`` + ``utterance.recorded``;
  ``close()`` drains it *before* ``/internal/sessions/{id}/end``, so the last turn
  still lands before ``session.ended``;
* **the engine is selectable per session** — :func:`select_engine` reads the
  ``engine`` the backend put in the session context, so A↔B switching is a new
  session, never a page reload; when the direct OpenAI key is absent the worker
  degrades to Mode A with a reason instead of failing the learner's session.
  Since the BYOK release the ``realtime`` profile of ``config/providers.yaml``
  may declare ``api: live``: the same selection then prefers
  :class:`voice_engine.pipelines.live.LiveVoicePipeline` (``gpt-live-1.1`` via
  ``v1/live/sessions``) and keeps this Realtime bridge as the runtime fallback
  when the GPT-Live handshake does not complete.

Latency instrumentation (T2.3, §R4.1): :class:`RealtimeSpans` carries
``realtime_connect`` (WebSocket open → ``session.created``), ``first_audio_delta``
(``input_audio_buffer.speech_stopped`` → first in-band audio delta) and the last
turn's ``total``.  The fields a human must measure from São Paulo are left empty
with :data:`MEASURED_FROM_TODO`: the worker cannot know the learner's location and
must never invent the p50/p95 of the acceptance criterion.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import time
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from voice_engine.adapters import VAD, AudioChunk, AudioFrame, Transport
from voice_engine.backend_client import VoiceBackend
from voice_engine.config import DEFAULT_SAMPLE_RATE, Settings, repo_root
from voice_engine.context import Message, SessionContext
from voice_engine.errors import (
    BackendError,
    EngineDependencyError,
    PipelineError,
    SessionEnded,
    VoiceEngineError,
)
from voice_engine.pipelines.mode_a_cascade import (
    LEARNER,
    TUTOR,
    PipelineResult,
    TurnOutcome,
)
from voice_engine.telemetry import TurnSpans
from voice_engine.turn import VADGate

logger = logging.getLogger(__name__)

#: Provider profile of ``config/providers.yaml`` that Mode B must use (§3.6).
REALTIME_PROFILE = "realtime"

#: Mirrors ``llm_router.openai_adapter.DEFAULT_BASE_URL``; used only when
#: ``OPENAI_BASE_URL`` is empty in the worker's environment.
DEFAULT_BASE_URL = "https://api.openai.com/v1"

#: Appendix A.1b — the canonical Realtime variant of the tutor prompt.
REALTIME_PROMPT = Path("content") / "prompts" / "realtime_variant.txt"

#: The p50/p95 of §R4.1 come from a human run in São Paulo; the worker leaves the
#: field empty on purpose and carries this marker instead of a made-up number.
MEASURED_FROM_TODO = (
    "TODO(human run): measured_from and the §R4.1 p50/p95 stay empty until "
    "latency is measured from São Paulo with a real key (T4.1 acceptance)"
)

#: Event spellings accepted for one concept: the GA Realtime API renamed
#: ``response.audio.*`` to ``response.output_audio.*`` and the worker must not
#: break on either (confirm the live spelling with a real key, .work/roadmap/T4.1.md).
AUDIO_DELTA_EVENTS = frozenset({"response.audio.delta", "response.output_audio.delta"})
AUDIO_DONE_EVENTS = frozenset({"response.audio.done", "response.output_audio.done"})
TRANSCRIPT_DELTA_EVENTS = frozenset(
    {"response.audio_transcript.delta", "response.output_audio_transcript.delta"}
)
TRANSCRIPT_DONE_EVENTS = frozenset(
    {"response.audio_transcript.done", "response.output_audio_transcript.done"}
)
TEXT_DELTA_EVENTS = frozenset({"response.text.delta", "response.output_text.delta"})

class RealtimeError(VoiceEngineError):
    """The Realtime bridge could not keep the contract of §3.4 / T4.1.

    Raised for a protocol violation (an audio delta with no turn, a malformed
    envelope) that the worker must not paper over, and for a handshake that never
    completed.  Provider ``error`` events are logged, not raised: the session must
    survive a rejected optional parameter.
    """


# --------------------------------------------------------------------------- #
# Engine selection (A↔B without a page reload)
# --------------------------------------------------------------------------- #
class Engine(StrEnum):
    """The conversation engines of §3.5 (``ep.voice_sessions.engine``)."""

    CASCADE = "cascade"
    REALTIME = "realtime"
    LIVE = "live"

    @property
    def mode(self) -> str:
        """The §3.5 ``mode`` letter of this engine."""
        return "A" if self is Engine.CASCADE else "B"

    @classmethod
    def from_context(cls, context: SessionContext) -> Engine:
        """Which engine the backend asked for (§3.4 step 1 → step 2).

        ``engine`` is authoritative — it is the column the browser wrote through
        ``POST /api/ext/sessions``; ``mode`` is the derived letter the context
        also carries, and it is only used when ``engine`` is empty (older
        backend).  A session that is not a voice conversation cannot be run by
        this worker at all (``text``/``none`` are legal column values).
        """
        raw = str(context.engine or "").strip().lower()
        if raw in {"realtime", "mode_b"}:
            return Engine.REALTIME
        if raw in {"live", "gpt_live", "gpt-live"}:
            return Engine.LIVE
        if raw in {"cascade", "mode_a"}:
            return Engine.CASCADE
        if not raw:
            if str(context.profile.mode or context.mode).strip().upper() == "B":
                return Engine.REALTIME
            return Engine.CASCADE
        raise PipelineError(
            f"session {context.session_id} asks for engine {raw!r}, which is not a voice "
            "conversation this worker can run (expected 'cascade', 'realtime' or 'live')"
        )


@dataclass(frozen=True)
class EngineSelection:
    """``requested`` versus ``engine`` (the effective one) and why they differ."""

    requested: Engine
    engine: Engine
    reason: str = ""

    @property
    def fallback(self) -> bool:
        return self.engine is not self.requested

    @property
    def degraded(self) -> bool:
        """True when the learner gets the cascade instead of a full-duplex engine."""
        return self.engine is Engine.CASCADE and self.requested is not Engine.CASCADE


class EngineMode(StrEnum):
    """The ``EP_VOICE_ENGINE`` deployment knob (BYOK plan §4)."""

    AUTO = "auto"
    LIVE = "live"
    REALTIME = "realtime"
    CASCADE = "cascade"


def engine_mode(settings: Settings) -> EngineMode:
    """``EP_VOICE_ENGINE`` as an enum; an unknown value falls back to ``auto``."""
    raw = str(getattr(settings, "voice_engine", "") or EngineMode.AUTO.value).strip().lower()
    try:
        return EngineMode(raw)
    except ValueError:
        logger.warning("EP_VOICE_ENGINE=%r is not one of %s: using 'auto'", raw, list(EngineMode))
        return EngineMode.AUTO


def profile_api(settings: Settings, *, profile: str = REALTIME_PROFILE) -> str:
    """The ``api`` field of a ``providers.yaml`` profile (``realtime`` when absent).

    ``config/providers.yaml`` is the contract (§3.6) and the BYOK release declares
    ``realtime.api: live``; a checkout that predates that field (or a worker image
    without the catalogue) keeps the pre-BYOK behaviour: the profile is a
    ``/v1/realtime`` profile.  The value is read here and never hardcoded in the
    selection, so flipping the canonical block flips the preferred engine without
    a code change.
    """
    try:
        catalog = load_catalog(settings)
    except EngineDependencyError:
        return "realtime"
    profiles = catalog.get("profiles")
    spec = profiles.get(profile) if isinstance(profiles, Mapping) else None
    if not isinstance(spec, Mapping):
        return "realtime"
    api = str(spec.get("api") or "realtime").strip().lower()
    return api or "realtime"


def select_engine(
    context: SessionContext, *, settings: Settings, api: str | None = None
) -> EngineSelection:
    """Effective engine of one session, with a *graceful* full-duplex fallback.

    Two providers of full-duplex voice live behind one profile (§3.6): when the
    ``realtime`` profile declares ``api: live`` the worker prefers
    :class:`~voice_engine.pipelines.live.LiveVoicePipeline` (``gpt-live-1.1`` via
    ``v1/live/sessions``); with ``api: realtime`` (the pre-BYOK block, or no
    catalogue at all) it keeps the already-shipped
    :class:`ModeBRealtimePipeline` (``gpt-realtime-2.1`` via ``/v1/realtime``).
    The switch is per session, never a page reload.

    ``EP_VOICE_ENGINE=auto|live|realtime|cascade`` moves the preference: ``auto``
    (the default) follows the profile, the three explicit values force one engine
    (an operator escape hatch to stop selecting the cascade or the Realtime
    bridge).  On a pre-BYOK catalogue an explicit cascade session still gets the
    cascade — the legacy A↔B switching of T4.1 and its suite stay meaningful — but
    once the profile declares ``api: live`` the cascade is **not selected any
    more** (BYOK plan §0 decision 2): the session runs on the full-duplex engine
    and the reason says so.

    Both full-duplex engines need the direct OpenAI key (ADR-009) and a budget
    profile that enables realtime (§2.5: only ``elite``/``ultra`` do).  If either
    is missing the learner still gets a working conversation: the worker runs the
    cascade and reports the reason instead of failing the session.  A
    configuration error that Mode A cannot work around is not swallowed here —
    :func:`build_realtime_pipeline` / ``build_live_pipeline`` raises it.

    ``api`` is the test seam: production resolves the field from
    ``config/providers.yaml`` (:func:`profile_api`), while the suite can pin the
    new BYOK contract without editing the canonical block owned by another agent.
    """
    requested = Engine.from_context(context)
    mode = engine_mode(settings)
    resolved_api = (api if api is not None else profile_api(settings)).strip().lower()
    live_config = resolved_api == "live"
    if mode is EngineMode.CASCADE:
        return EngineSelection(
            requested=requested,
            engine=Engine.CASCADE,
            reason="EP_VOICE_ENGINE=cascade forces the cascade (legacy engine of §3.2)",
        )
    if mode is EngineMode.LIVE:
        target = Engine.LIVE
        reason = "EP_VOICE_ENGINE=live forces the GPT-Live engine"
    elif mode is EngineMode.REALTIME:
        target = Engine.REALTIME
        reason = "EP_VOICE_ENGINE=realtime forces the gpt-realtime-2.1 bridge"
    elif requested is Engine.CASCADE:
        if not live_config:
            # Pre-BYOK catalogue: the session (not the deployment) asked for the
            # cascade; honour it exactly as T4.1 did.
            return EngineSelection(requested=requested, engine=Engine.CASCADE)
        target = Engine.LIVE
        reason = (
            f"the {REALTIME_PROFILE!r} profile declares api: live (§3.6); the cascade is "
            "not selected any more (BYOK plan §0 decision 2)"
        )
    elif live_config:
        target = Engine.LIVE
        reason = f"the {REALTIME_PROFILE!r} profile declares api: live (§3.6)"
    else:
        target = Engine.REALTIME
        reason = ""
    if requested is Engine.CASCADE:
        # EP_VOICE_ENGINE forced a full-duplex engine over a cascade session.
        reason = f"{reason}; the session asked for the cascade"
    if not settings.has_realtime:
        return EngineSelection(
            requested=requested,
            engine=Engine.CASCADE,
            reason="OPENAI_API_KEY is not configured in the worker (ADR-009 keeps it server-side)",
        )
    if not context.flags.realtime:
        return EngineSelection(
            requested=requested,
            engine=Engine.CASCADE,
            reason=(
                f"budget profile {context.flags.active_profile or 'unknown'!r} does not enable "
                "realtime (ROADMAP §2.5: elite/ultra)"
            ),
        )
    if target is Engine.LIVE and not live_config and mode is EngineMode.AUTO:
        return EngineSelection(
            requested=requested,
            engine=Engine.REALTIME,
            reason=f"the {REALTIME_PROFILE!r} profile api is {resolved_api!r}, not 'live'",
        )
    return EngineSelection(requested=requested, engine=target, reason=reason)


# --------------------------------------------------------------------------- #
# The `realtime` profile of config/providers.yaml
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class RealtimeProfile:
    """Resolved settings of one Realtime session (ids from ``providers.yaml``).

    Nothing here is a constant of the code: the model comes from the profile the
    backend put in the session context (``profile.llm.model``, generated from
    ``config/providers.yaml`` §3.6) and the turn detection is the profile's
    ``params.turn_detection`` — the exact mapping §R1 verified, so a change in the
    canonical block changes the handshake without a code change.
    """

    profile: str = REALTIME_PROFILE
    provider: str = "openai"
    model: str = ""
    turn_detection: Mapping[str, Any] = field(default_factory=dict)
    voice: str = ""
    transcription_model: str = ""

    @classmethod
    def from_catalog(
        cls,
        catalog: Mapping[str, Any],
        *,
        profile: str = REALTIME_PROFILE,
        model: str = "",
        voice: str = "",
        transcription_model: str = "",
    ) -> RealtimeProfile:
        """Read the ``realtime`` profile; fail fast when the contract is missing."""
        profiles = catalog.get("profiles")
        spec = profiles.get(profile) if isinstance(profiles, Mapping) else None
        if not isinstance(spec, Mapping):
            raise EngineDependencyError(
                f"config/providers.yaml has no {profile!r} profile (ROADMAP §3.6); "
                "the worker cannot open a Realtime session without it"
            )
        catalog_model = str(spec.get("model") or "").strip()
        if model and catalog_model and model != catalog_model:
            logger.warning(
                "the backend context says model %r but providers.yaml says %r; the "
                "context wins (it is the value generated from the canonical block)",
                model,
                catalog_model,
            )
        resolved_model = model or catalog_model
        if not resolved_model:
            raise EngineDependencyError(
                f"the {profile!r} profile has no model: set it in config/providers.yaml §3.6"
            )
        params = spec.get("params")
        params = params if isinstance(params, Mapping) else {}
        turn_detection = params.get("turn_detection")
        if not isinstance(turn_detection, Mapping) or not str(turn_detection.get("type") or ""):
            raise EngineDependencyError(
                f"the {profile!r} profile has no params.turn_detection: Mode B cannot "
                "invent its VAD (ROADMAP §3.6, §R1 row 'semantic_vad com eagerness')"
            )
        transcription = params.get("transcription")
        transcription = transcription if isinstance(transcription, Mapping) else {}
        return cls(
            profile=profile,
            provider=str(spec.get("provider") or "openai"),
            model=resolved_model,
            turn_detection=dict(turn_detection),
            voice=str(voice or params.get("voice") or ""),
            transcription_model=str(
                transcription_model or transcription.get("model") or ""
            ).strip(),
        )


def load_catalog(settings: Settings) -> Mapping[str, Any]:
    """``config/providers.yaml`` as a mapping (read-only, never copied into code)."""
    path = settings.providers_path()
    if path is None:
        raise EngineDependencyError(
            "config/providers.yaml is not available in the worker: mount it or set "
            "EP_PROVIDERS_CONFIG (Mode B reads the realtime profile from there)"
        )
    import yaml  # local import: only the real builder needs it

    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, Mapping) or not isinstance(data.get("profiles"), Mapping):
        raise EngineDependencyError(
            f"{path} has no 'profiles' block: it is not the canonical providers.yaml"
        )
    return data


# --------------------------------------------------------------------------- #
# URL and prompt (Appendix A.1b)
# --------------------------------------------------------------------------- #
def realtime_url(base_url: str, model: str) -> str:
    """``{OPENAI_BASE_URL}/realtime?model=…`` with the WebSocket scheme.

    ``https://`` becomes ``wss://`` and ``http://`` becomes ``ws://`` so a local
    gateway or a mock server works the same way as the provider (§R1: the
    Realtime endpoint is ``/v1/realtime``; the model is a query parameter).
    """
    base = (base_url or DEFAULT_BASE_URL).strip().rstrip("/")
    if not base:
        raise EngineDependencyError("OPENAI_BASE_URL is empty: cannot build the Realtime URL")
    if base.startswith("https://"):
        websocket = "wss://" + base[len("https://") :]
    elif base.startswith("http://"):
        websocket = "ws://" + base[len("http://") :]
    elif base.startswith(("wss://", "ws://")):
        websocket = base
    else:
        raise EngineDependencyError(
            f"OPENAI_BASE_URL must be an http(s) URL, got {base!r}"
        )
    if not model.strip():
        raise EngineDependencyError("the realtime profile has no model to open a session with")
    return f"{websocket}/realtime?model={model.strip()}"


def resolve_realtime_prompt(settings: Settings | None = None) -> Path | None:
    """Path of ``content/prompts/realtime_variant.txt`` (Appendix A.1b)."""
    if settings is not None and settings.realtime_prompt:
        candidate = Path(settings.realtime_prompt)
        return candidate if candidate.is_file() else None
    root = repo_root()
    if root is None:
        return None
    candidate = root / REALTIME_PROMPT
    return candidate if candidate.is_file() else None


def load_realtime_instructions(settings: Settings | None = None) -> str:
    """Appendix A.1b verbatim; never inlined in this module (single source)."""
    path = resolve_realtime_prompt(settings)
    if path is None:
        raise EngineDependencyError(
            "content/prompts/realtime_variant.txt (Appendix A.1b) is not in this image: "
            "mount content/ or set EP_REALTIME_PROMPT"
        )
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise EngineDependencyError(f"{path} is empty: A.1b is the tutor's only prompt in Mode B")
    return text


def build_instructions(variant: str, tail: str) -> str:
    """``A.1b`` + the rendered A.2 tail, the Mode A layout in one string.

    Mode A sends ``[system(A.1)] + history + [user(tail)]`` (§3.4 step 3).  The
    Realtime API has a single ``instructions`` field and its own server-side
    history, so the static variant goes first and the session tail stays a
    separate, complete block at the end — the same information, same order.
    """
    body = variant.strip()
    if not body:
        raise EngineDependencyError("Appendix A.1b is empty: refusing to open a session with no prompt")
    if not tail.strip():
        return body + "\n"
    return f"{body}\n\n{tail}"


# --------------------------------------------------------------------------- #
# WebSocket transport (the only networking in this module)
# --------------------------------------------------------------------------- #
@runtime_checkable
class RealtimeSocket(Protocol):
    """One Realtime session socket (real: WSS; test: scripted events)."""

    async def send(self, payload: Mapping[str, Any]) -> None:
        """Send one client event (``session.update``, ``input_audio_buffer.append``…)."""
        ...

    def events(self) -> AsyncIterator[Mapping[str, Any]]:
        """Yield the server events in order, until the session closes."""
        ...

    async def close(self) -> None:
        """Close the socket; idempotent."""
        ...


@runtime_checkable
class RealtimeConnector(Protocol):
    """Opens a :class:`RealtimeSocket` (injectable, so the suite never dials out)."""

    async def connect(self, *, url: str, api_key: str) -> RealtimeSocket: ...


class WebSocketRealtimeSocket:
    """The real socket: ``websockets`` is imported lazily (worker image only).

    The key travels in the ``Authorization`` header of the WebSocket upgrade and
    lives only in the worker process (ADR-009): it is never logged, never put in a
    payload and never handed to the LiveKit room.
    """

    def __init__(self, connection: Any) -> None:
        self._connection = connection

    @classmethod
    async def open(
        cls, *, url: str, api_key: str, timeout_s: float = 8.0
    ) -> WebSocketRealtimeSocket:
        try:
            from websockets.asyncio.client import connect
        except ImportError as error:  # pragma: no cover - depends on the image
            raise EngineDependencyError(
                "websockets is required for Mode B: "
                "`pip install -r services/voice-engine/requirements.txt`"
            ) from error
        connection = await connect(
            url,
            additional_headers={"Authorization": f"Bearer {api_key}"},
            open_timeout=timeout_s,
            close_timeout=timeout_s,
            max_size=None,
        )
        return cls(connection)

    async def send(self, payload: Mapping[str, Any]) -> None:
        await self._connection.send(json.dumps(dict(payload)))

    async def events(self) -> AsyncIterator[Mapping[str, Any]]:
        async for raw in self._connection:
            try:
                event = json.loads(raw)
            except (ValueError, TypeError):
                logger.warning("realtime: non-JSON frame dropped (%d bytes)", len(raw))
                continue
            if isinstance(event, Mapping):
                yield event

    async def close(self) -> None:
        await self._connection.close()


@dataclass
class WebSocketConnector:
    """Default connector: the provider's WebSocket, timeouts from the settings."""

    timeout_s: float = 8.0

    async def connect(self, *, url: str, api_key: str) -> RealtimeSocket:
        return await WebSocketRealtimeSocket.open(url=url, api_key=api_key, timeout_s=self.timeout_s)


# --------------------------------------------------------------------------- #
# The audio fork (shared seam with T4.2 `pipelines/fork.py`)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class LearnerTurnAudio:
    """The learner's side of one turn, exactly as it was sent to Realtime.

    ``frames`` are the raw PCM16 frames of the turn (onset with the VAD's bounded
    pre-roll up to ``input_audio_buffer.speech_stopped``), so ``pcm16`` is the
    payload T4.2 turns into a WAV PCM16 16 kHz mono file (ADR-006) before
    ``POST /internal/utterances`` and ``utterance.recorded``.
    """

    session_id: str
    turn_index: int
    frames: tuple[AudioFrame, ...]
    sample_rate: int = DEFAULT_SAMPLE_RATE
    num_channels: int = 1
    transcript: str = ""
    barge_in: bool = False

    @property
    def pcm16(self) -> bytes:
        """The turn's audio, concatenated in order (WAV payload of ADR-006)."""
        return b"".join(frame.data for frame in self.frames)

    @property
    def duration_ms(self) -> float:
        return sum(frame.duration_ms for frame in self.frames)


@runtime_checkable
class LearnerTurnFork(Protocol):
    """The fork hook of T4.2: one completed learner turn in, one WAV out.

    ``AudioFork`` (``pipelines/fork.py``) satisfies this protocol structurally;
    :meth:`ModeBRealtimePipeline.close` calls :meth:`drain` before
    ``POST /internal/sessions/{id}/end`` so the last turn's evidence lands before
    ``session.ended`` (T4.2's contract).
    """

    async def on_learner_turn(self, turn: LearnerTurnAudio) -> None: ...

    async def drain(self) -> None: ...


class NullFork:
    """Default fork: nothing is persisted until ``pipelines/fork.py`` is wired."""

    async def on_learner_turn(self, turn: LearnerTurnAudio) -> None:
        logger.debug("learner turn %s forked without a sink (T4.2 not wired)", turn.turn_index)

    async def drain(self) -> None:
        return None


# --------------------------------------------------------------------------- #
# Latency instrumentation (T2.3 / §R4.1)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class RealtimeSpans:
    """Mode B latencies, measured by the worker on its monotonic clock.

    ``realtime_connect`` is the WebSocket handshake (open → ``session.created``),
    ``first_audio_delta`` the model's first audio after ``speech_stopped`` (the
    Mode B analogue of ``llm_ttft`` + ``tts_ttfb``) and ``total`` the last turn
    end-to-end.  ``measured_from`` is intentionally empty: only a human run in
    São Paulo can fill §R4.1, so the field carries :data:`MEASURED_FROM_TODO`.
    """

    realtime_connect: float | None = None
    first_audio_delta: float | None = None
    total: float | None = None
    measured_from: str = ""
    measured_from_todo: str = MEASURED_FROM_TODO


@dataclass(frozen=True)
class Diagnosis:
    """One out-of-band response (``response.conversation: "none"``).

    It is telemetry, not conversation: it never becomes a turn, never reaches the
    room and never enters :attr:`ModeBRealtimePipeline.history`.
    """

    response_id: str
    text: str = ""
    usage: Mapping[str, Any] = field(default_factory=dict)


@dataclass
class _Turn:
    """Mutable ledger of the turn in flight (one at a time)."""

    index: int
    started_at: float
    frames: list[AudioFrame] = field(default_factory=list)
    learner_text: str = ""
    tutor_text: str = ""
    audio_ms: float = 0.0
    silence_ms: float = 0.0
    speech_stopped_at: float | None = None
    first_audio_ms: float | None = None
    barge_in: bool = False
    audio_closed: bool = False


# --------------------------------------------------------------------------- #
# The pipeline
# --------------------------------------------------------------------------- #
class ModeBRealtimePipeline:
    """LiveKit room ⇄ server-side Realtime session, for one learner.

    The pipeline is deliberately free of SDK calls: the room is a
    :class:`voice_engine.adapters.Transport`, the provider is a
    :class:`RealtimeSocket` created by an injected :class:`RealtimeConnector`, so
    the whole turn loop runs offline against a scripted socket (``tests/``) while
    the real connector is wired in :func:`build_realtime_pipeline`.
    """

    def __init__(
        self,
        *,
        transport: Transport,
        context: SessionContext,
        settings: Settings,
        backend: VoiceBackend,
        profile: RealtimeProfile,
        instructions: str,
        url: str,
        api_key: str,
        connector: RealtimeConnector,
        vad: VAD,
        fork: LearnerTurnFork | None = None,
        diagnostic: Callable[[TurnOutcome], Mapping[str, Any] | None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._transport = transport
        self._context = context
        self._settings = settings
        self._backend = backend
        self._profile = profile
        self._instructions = instructions
        self._url = url
        self._api_key = api_key
        self._connector = connector
        self._fork = fork or NullFork()
        self._diagnostic = diagnostic
        self._gate = VADGate(
            vad,
            threshold=settings.vad_threshold,
            preroll_frames=settings.vad_preroll_frames,
            min_speech_frames=settings.vad_min_speech_frames,
        )
        self._clock = clock

        self._socket: RealtimeSocket | None = None
        self._events: AsyncIterator[Mapping[str, Any]] | None = None
        self._pump_task: asyncio.Task[None] | None = None
        self._watchdog: asyncio.Task[None] | None = None
        self._connect_started: float | None = None
        self._spans = RealtimeSpans()
        self._turn: _Turn | None = None
        self._turns: list[TurnOutcome] = []
        self._history: list[Message] = []
        self._diagnoses: list[Diagnosis] = []
        self._errors: list[str] = []
        self._turn_index = 0
        self._silence_ms = 0.0
        self._streaming = False
        self._response_id: str | None = None
        self._diagnostic_ids: set[str] = set()
        self._ignored_responses: set[str] = set()
        self._diagnostic_pending = 0
        self._diagnosis_text = ""
        self._pending_learner_text = ""
        self._input_closed = False
        self._stop = False
        self._closed = False
        self._end_state: dict[str, Any] = {}

    # -- public API ----------------------------------------------------------
    @property
    def session_id(self) -> str:
        return self._context.session_id

    @property
    def engine(self) -> Engine:
        return Engine.REALTIME

    @property
    def turns(self) -> tuple[TurnOutcome, ...]:
        return tuple(self._turns)

    @property
    def history(self) -> tuple[Message, ...]:
        """Display transcript of the in-band conversation (never out-of-band)."""
        return tuple(self._history)

    @property
    def diagnoses(self) -> tuple[Diagnosis, ...]:
        """Out-of-band responses: telemetry, kept out of the conversation."""
        return tuple(self._diagnoses)

    @property
    def errors(self) -> tuple[str, ...]:
        """Bounded messages of the provider ``error`` events (never content)."""
        return tuple(self._errors)

    @property
    def spans(self) -> RealtimeSpans:
        return self._spans

    @property
    def profile(self) -> RealtimeProfile:
        return self._profile

    async def run(self) -> PipelineResult:
        """Connect, bridge the room until the socket closes; always ends the session."""
        try:
            await self._connect()
        except Exception:
            # A handshake that never completed is not a silent downgrade: the
            # session ends (``session.ended``) and the failure propagates.
            await self.close()
            raise
        pump = asyncio.create_task(self._pump(), name=f"realtime-input-{self.session_id}")
        self._pump_task = pump
        self._watchdog = asyncio.create_task(
            self._idle_watchdog(), name=f"realtime-idle-{self.session_id}"
        )
        try:
            events = self._events
            if events is None:
                raise RealtimeError("the realtime session produced no event stream")
            async for event in events:
                await self._handle(event)
                if self._stop:
                    break
        finally:
            await self._stop_tasks()
            await self.close()
        return PipelineResult(
            session_id=self.session_id,
            turns=tuple(self._turns),
            closed=self._closed,
            end_state=dict(self._end_state),
        )

    async def close(self) -> Mapping[str, Any]:
        """End the session exactly once and release the socket, backend and room."""
        if self._closed:
            return self._end_state
        self._closed = True
        self._stop = True
        # T4.2's fork uploads off the dialogue path: let the last turn land before
        # the backend closes the session, or its evidence is lost.
        try:
            await self._fork.drain()
        except Exception:  # noqa: BLE001 - a stuck upload must not hide session end
            logger.warning("the audio fork did not drain before the session ended", exc_info=True)
        try:
            if self._streaming and self._socket is not None:
                await self._socket.send({"type": "response.cancel"})
        except Exception:  # noqa: BLE001 - teardown must not mask the first error
            logger.debug("could not cancel the response while closing", exc_info=True)
        try:
            self._end_state = dict(await self._backend.end_session(self.session_id))
            logger.info("session %s ended: %s", self.session_id, self._end_state)
        except SessionEnded:
            logger.info("session %s was already ended", self.session_id)
            self._end_state = {"already_ended": True}
        except BackendError as error:
            logger.warning("could not end session %s: %s", self.session_id, error)
            self._end_state = {"error": str(error)}
        for name, closer in (
            ("socket", self._close_socket()),
            ("backend", self._backend.aclose()),
            ("transport", self._transport.close()),
        ):
            try:
                await closer
            except Exception:  # noqa: BLE001 - teardown must not mask the first error
                logger.warning("error closing %s", name, exc_info=True)
        return self._end_state

    async def request_diagnosis(self, *, instructions: str = "", text: str = "") -> None:
        """Ask for one **out-of-band** response: telemetry, never conversation.

        The payload carries ``response.conversation: "none"`` — the shape §R1
        verified — so the answer is not appended to the conversation the tutor is
        having, cannot change the next turn and never reaches the room.  Only one
        diagnostic response may be in flight (attribution of its events must be
        unambiguous); its text lands in :attr:`diagnoses`.
        """
        if self._socket is None:
            raise PipelineError("the realtime session is not connected yet")
        if self._diagnostic_pending:
            raise PipelineError(
                "a diagnostic response is already in flight: wait for its response.done"
            )
        response: dict[str, Any] = {"conversation": "none", "modalities": ["text"]}
        if instructions:
            response["instructions"] = instructions
        if text:
            response["input"] = [
                {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": text}],
                }
            ]
        self._diagnostic_pending += 1
        await self._socket.send({"type": "response.create", "response": response})
        logger.info("out-of-band diagnostic response requested (conversation: none)")

    # -- connection ----------------------------------------------------------
    def session_update(self) -> Mapping[str, Any]:
        """The handshake of §R1/§3.6, built from the profile (never hardcoded).

        ``turn_detection`` goes to ``session.audio.input.turn_detection``;
        ``conversation: "none"`` is **not** a session parameter and never appears
        here (it belongs to ``response.create``, see :meth:`request_diagnosis`).
        """
        audio_input: dict[str, Any] = {
            "format": {"type": "audio/pcm", "rate": self._settings.sample_rate},
            "turn_detection": dict(self._profile.turn_detection),
        }
        if self._profile.transcription_model:
            audio_input["transcription"] = {"model": self._profile.transcription_model}
        audio_output: dict[str, Any] = {
            "format": {"type": "audio/pcm", "rate": self._settings.sample_rate}
        }
        if self._profile.voice:
            audio_output["voice"] = self._profile.voice
        session: dict[str, Any] = {
            "type": "realtime",
            "model": self._profile.model,
            "instructions": self._instructions,
            "audio": {"input": audio_input, "output": audio_output},
        }
        return {"type": "session.update", "session": session}

    async def _connect(self) -> None:
        if not self._api_key:
            raise EngineDependencyError(
                "OPENAI_API_KEY is empty: Mode B talks to the provider server-side (ADR-009)"
            )
        self._connect_started = self._clock()
        self._socket = await self._connector.connect(url=self._url, api_key=self._api_key)
        self._events = self._socket.events()
        await self._socket.send(self.session_update())
        logger.info(
            "realtime session %s opening: model=%s turn_detection=%s",
            self.session_id,
            self._profile.model,
            dict(self._profile.turn_detection),
        )

    async def _close_socket(self) -> None:
        if self._socket is not None:
            await self._socket.close()
            self._socket = None
            self._events = None

    async def _stop_tasks(self) -> None:
        for task in (self._pump_task, self._watchdog):
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception:  # noqa: BLE001 - a dead reader still ends the session
                    logger.warning("a realtime task failed", exc_info=True)
        self._pump_task = None
        self._watchdog = None

    # -- microphone → Realtime ----------------------------------------------
    async def _pump(self) -> None:
        """Append every room frame to the Realtime input buffer (continuous audio).

        Realtime's server-side VAD needs a continuous stream: unlike Mode A, the
        local gate does **not** save provider cost here (it delimits the learner's
        turn for the fork and measures the silence the server VAD waited), so this
        loop sends what the room produces and never blocks on the model.
        """
        try:
            async for frame in self._transport.frames():
                await self._on_frame(frame)
                if self._stop:
                    break
        finally:
            self._input_closed = True

    async def _on_frame(self, frame: AudioFrame) -> None:
        decision = await self._gate.process(frame)
        if decision.speech:
            self._silence_ms = 0.0
        elif self._turn is not None and not self._turn.audio_closed:
            self._silence_ms += frame.duration_ms
        if self._turn is None and decision.forwarding:
            # A learner turn starts on confirmed speech; the VAD's bounded
            # pre-roll keeps the first phoneme in the fork (§3.4, T4.2).
            self._turn = _Turn(
                index=self._turn_index,
                started_at=self._clock(),
                frames=list(decision.frames),
            )
        elif self._turn is not None and not self._turn.audio_closed:
            self._turn.frames.append(frame)
        await self._append_audio(frame)

    async def _append_audio(self, frame: AudioFrame) -> None:
        if self._socket is None:
            return
        payload = base64.b64encode(frame.data).decode("ascii")
        await self._socket.send({"type": "input_audio_buffer.append", "audio": payload})

    # -- server events -------------------------------------------------------
    async def _handle(self, event: Mapping[str, Any]) -> None:
        kind = str(event.get("type") or "")
        if kind in {"session.created", "session.updated"}:
            self._on_session_ready(kind)
        elif kind == "input_audio_buffer.speech_started":
            await self._on_speech_started()
        elif kind == "input_audio_buffer.speech_stopped":
            self._on_speech_stopped()
        elif kind == "conversation.item.input_audio_transcription.completed":
            self._on_learner_transcript(event)
        elif kind == "response.created":
            self._on_response_created(event)
        elif kind in AUDIO_DELTA_EVENTS:
            await self._on_audio_delta(event)
        elif kind in AUDIO_DONE_EVENTS or kind in TRANSCRIPT_DONE_EVENTS:
            self._on_transcript_done(event)
        elif kind in TRANSCRIPT_DELTA_EVENTS:
            self._on_transcript_delta(event)
        elif kind in TEXT_DELTA_EVENTS:
            self._on_diagnosis_delta(event)
        elif kind == "response.done":
            await self._on_response_done(event)
        elif kind == "error":
            self._on_error(event)
        else:
            logger.debug("realtime event ignored: %s", kind)

    def _on_session_ready(self, kind: str) -> None:
        if kind != "session.created" or self._connect_started is None:
            return
        connect_ms = (self._clock() - self._connect_started) * 1000.0
        self._spans = replace(self._spans, realtime_connect=connect_ms)
        self._connect_started = None
        logger.info(
            "realtime connected in %.0f ms (model=%s, measured_from=%r %s)",
            connect_ms,
            self._profile.model,
            self._spans.measured_from,
            MEASURED_FROM_TODO,
        )

    async def _on_speech_started(self) -> None:
        if not self._streaming:
            return
        # Barge-in: the learner speaks over the tutor.  The server stops producing
        # audio; the room has to drop what it already buffered, and the turn that
        # was interrupted is closed and recorded as such.
        if self._turn is not None:
            self._turn.barge_in = True
        if self._response_id is not None:
            self._ignored_responses.add(self._response_id)
        try:
            await self._transport.clear_audio()
        except Exception:  # noqa: BLE001 - a failing room must not stop the turn
            logger.warning("could not flush the room during barge-in", exc_info=True)
        if self._socket is not None:
            await self._socket.send({"type": "response.cancel"})
        logger.info("barge-in: tutor response cancelled, room flushed")
        await self._finish_turn("barge_in")

    def _on_speech_stopped(self) -> None:
        if self._turn is None:
            return
        self._turn.audio_closed = True
        self._turn.speech_stopped_at = self._clock()
        self._turn.silence_ms = self._silence_ms

    def _on_learner_transcript(self, event: Mapping[str, Any]) -> None:
        text = str(event.get("transcript") or "").strip()
        if self._turn is None:
            # The transcription may land after the turn closed (it is a separate
            # provider call): keep it for the next open turn, never as evidence.
            self._pending_learner_text = text
            return
        self._turn.learner_text = text

    def _on_response_created(self, event: Mapping[str, Any]) -> None:
        response = event.get("response")
        response = response if isinstance(response, Mapping) else {}
        response_id = str(response.get("id") or "")
        in_conversation = response.get("conversation_id") is not None
        if not in_conversation and self._diagnostic_pending:
            self._diagnostic_pending -= 1
            if response_id:
                self._diagnostic_ids.add(response_id)
            return
        self._response_id = response_id or None
        self._streaming = True

    async def _on_audio_delta(self, event: Mapping[str, Any]) -> None:
        response_id = str(event.get("response_id") or "")
        if response_id in self._diagnostic_ids:
            return  # out-of-band audio never reaches the learner
        if response_id in self._ignored_responses:
            return  # late audio of a response we already cut
        turn = self._turn
        if turn is None:
            logger.debug("audio delta with no open turn dropped")
            return
        try:
            data = base64.b64decode(str(event.get("delta") or ""), validate=True)
        except (binascii.Error, ValueError):
            logger.warning("realtime: undecodable audio delta dropped")
            return
        if not data:
            return
        if turn.first_audio_ms is None:
            reference = (
                turn.speech_stopped_at
                if turn.speech_stopped_at is not None
                else turn.started_at
            )
            turn.first_audio_ms = (self._clock() - reference) * 1000.0
            logger.debug("turn %d: first audio delta after %.0f ms", turn.index, turn.first_audio_ms)
        chunk = AudioChunk(data=data, sample_rate=self._settings.sample_rate)
        turn.audio_ms += chunk.duration_ms
        await self._transport.write_audio(chunk)

    def _on_transcript_delta(self, event: Mapping[str, Any]) -> None:
        response_id = str(event.get("response_id") or "")
        if response_id in self._diagnostic_ids:
            self._diagnosis_text += str(event.get("delta") or "")
            return
        if response_id in self._ignored_responses or self._turn is None:
            return
        self._turn.tutor_text += str(event.get("delta") or "")

    def _on_transcript_done(self, event: Mapping[str, Any]) -> None:
        response_id = str(event.get("response_id") or "")
        transcript = event.get("transcript")
        if response_id in self._diagnostic_ids:
            if isinstance(transcript, str) and transcript.strip():
                self._diagnosis_text = transcript.strip()
            return
        if response_id in self._ignored_responses or self._turn is None:
            return
        if isinstance(transcript, str) and transcript.strip():
            self._turn.tutor_text = transcript.strip()

    def _on_diagnosis_delta(self, event: Mapping[str, Any]) -> None:
        response_id = str(event.get("response_id") or "")
        if response_id in self._diagnostic_ids:
            self._diagnosis_text += str(event.get("delta") or "")

    async def _on_response_done(self, event: Mapping[str, Any]) -> None:
        response = event.get("response")
        response = response if isinstance(response, Mapping) else {}
        response_id = str(response.get("id") or "")
        if response_id in self._diagnostic_ids:
            self._diagnostic_ids.discard(response_id)
            usage = response.get("usage")
            self._diagnoses.append(
                Diagnosis(
                    response_id=response_id,
                    text=self._diagnosis_text.strip(),
                    usage=dict(usage) if isinstance(usage, Mapping) else {},
                )
            )
            logger.info(
                "out-of-band diagnostic finished (%d chars, not in the conversation)",
                len(self._diagnosis_text),
            )
            self._diagnosis_text = ""
            return
        if response_id in self._ignored_responses:
            self._ignored_responses.discard(response_id)
            return
        await self._finish_turn("semantic")

    def _on_error(self, event: Mapping[str, Any]) -> None:
        payload = event.get("error")
        payload = payload if isinstance(payload, Mapping) else {}
        message = str(payload.get("message") or payload.get("code") or "unknown error")
        self._errors.append(message[:200])
        self._diagnostic_pending = 0
        logger.warning("realtime error event: %s", message[:200])

    # -- one turn ------------------------------------------------------------
    async def _finish_turn(self, reason: str) -> TurnOutcome | None:
        turn = self._turn
        self._turn = None
        self._streaming = False
        self._response_id = None
        self._gate.close_turn()
        if turn is None:
            return None
        if not turn.learner_text and self._pending_learner_text:
            turn.learner_text = self._pending_learner_text
        self._pending_learner_text = ""
        total_ms = (self._clock() - turn.started_at) * 1000.0
        spans = TurnSpans(
            eot=turn.silence_ms if turn.audio_closed else None,
            llm_ttft=turn.first_audio_ms,
            total=total_ms,
        )
        recorded = await self._record(turn=turn, spans=spans)
        await self._fork_turn(turn)
        if turn.learner_text:
            self._history.append(Message("user", turn.learner_text))
        if turn.tutor_text:
            self._history.append(Message("assistant", turn.tutor_text))
        outcome = TurnOutcome(
            turn_index=turn.index,
            transcript=turn.learner_text,
            answer=turn.tutor_text,
            recorded=recorded,
            barge_in=turn.barge_in,
            spans=spans,
            stt_audio_ms=sum(frame.duration_ms for frame in turn.frames),
            tts_characters=len(turn.tutor_text),
            tts_audio_ms=turn.audio_ms,
            end_reason=reason,
        )
        self._turns.append(outcome)
        self._turn_index += 1
        self._spans = replace(
            self._spans,
            first_audio_delta=turn.first_audio_ms,
            total=total_ms,
        )
        logger.info(
            "realtime turn %d done: first_audio=%s eot=%.0f total=%.0f barge_in=%s reason=%s",
            turn.index,
            f"{turn.first_audio_ms:.0f}ms" if turn.first_audio_ms is not None else "?",
            turn.silence_ms,
            total_ms,
            turn.barge_in,
            reason,
        )
        if self._settings.max_turns and self._turn_index >= self._settings.max_turns:
            logger.info("stopping after %s turns (EP_MAX_TURNS)", self._turn_index)
            self._stop = True
        if self._diagnostic is not None:
            await self._run_diagnostic(outcome)
        return outcome

    async def _record(self, *, turn: _Turn, spans: TurnSpans) -> bool:
        """Persist the turn as dialogue text + spans; a dead backend never breaks voice."""
        try:
            await self._backend.post_turns(
                self.session_id,
                [
                    {
                        "turn_index": turn.index,
                        "speaker": LEARNER,
                        "text": turn.learner_text,
                        "duration_ms": int(sum(frame.duration_ms for frame in turn.frames)),
                        "barge_in": turn.barge_in,
                        "timings": {
                            "eot": spans.eot,
                            "llm_ttft": spans.llm_ttft,
                        },
                    },
                    {
                        "turn_index": turn.index,
                        "speaker": TUTOR,
                        "text": turn.tutor_text,
                        "duration_ms": int(turn.audio_ms),
                    },
                ],
            )
            if spans.as_wire():
                # Mode B has no separate STT/TTS rows to price (see .work/roadmap/T4.1.md):
                # the ledger gets the spans of the turn and no provider record.
                await self._backend.post_usage(
                    session_id=self.session_id,
                    mode=self.engine.mode,
                    records=(),
                    spans=spans,
                    turn_index=turn.index,
                )
            return True
        except SessionEnded:
            logger.info("session %s ended while recording turn %s", self.session_id, turn.index)
            return False
        except BackendError as error:
            logger.warning("turn %s not recorded: %s", turn.index, error)
            return False

    async def _fork_turn(self, turn: _Turn) -> None:
        if not turn.frames:
            return
        audio = LearnerTurnAudio(
            session_id=self.session_id,
            turn_index=turn.index,
            frames=tuple(turn.frames),
            sample_rate=self._settings.sample_rate,
            num_channels=self._settings.num_channels,
            transcript=turn.learner_text,
            barge_in=turn.barge_in,
        )
        try:
            await self._fork.on_learner_turn(audio)
        except Exception:  # noqa: BLE001 - the fork is an audit path, never the dialogue
            logger.warning("the learner-turn fork failed for turn %s", turn.index, exc_info=True)

    async def _run_diagnostic(self, outcome: TurnOutcome) -> None:
        """Ask for the out-of-band response the injected callback prepared."""
        prepare = self._diagnostic
        if prepare is None:
            return
        request = prepare(outcome)
        if not request:
            return
        try:
            await self.request_diagnosis(
                instructions=str(request.get("instructions") or ""),
                text=str(request.get("text") or ""),
            )
        except (PipelineError, RealtimeError) as error:
            logger.warning("diagnostic response not requested: %s", error)

    # -- lifecycle -----------------------------------------------------------
    async def _idle_watchdog(self) -> None:
        """End the session when the room is gone and the conversation is idle.

        Disabled by default (``EP_REALTIME_IDLE_TIMEOUT_S=0``): a deployment sets
        it so a worker whose room closed does not wait for the job timeout.  The
        watchdog only ever closes our own socket — it never invents a turn.
        """
        timeout = self._settings.realtime_idle_timeout_s
        if timeout <= 0:
            return
        while not self._stop:
            await asyncio.sleep(min(timeout, 0.5))
            if self._input_closed and self._turn is None and not self._streaming:
                logger.info("room idle for %.0f ms: ending the realtime session", timeout * 1000)
                self._stop = True
                await self._close_socket()
                return


def build_realtime_pipeline(
    *,
    context: SessionContext,
    transport: Transport,
    settings: Settings,
    backend: VoiceBackend,
    profile: RealtimeProfile | None = None,
    instructions: str | None = None,
    connector: RealtimeConnector | None = None,
    vad: VAD | None = None,
    fork: LearnerTurnFork | None = None,
    diagnostic: Callable[[TurnOutcome], Mapping[str, Any] | None] | None = None,
    clock: Callable[[], float] | None = None,
) -> ModeBRealtimePipeline:
    """Wire Mode B from the session context and ``config/providers.yaml``.

    The key is read from the worker's environment and handed only to the
    connector; every model id, VAD parameter, voice and transcription model comes
    from the config or from the backend's context.  A missing transcription model
    degrades the *display* (learner text stays empty) and is logged, because
    ``audio.input.transcription`` is the only way to get the learner's words in
    Mode B — evidence is T4.2's verbatim pass either way.
    """
    if not settings.has_realtime:
        raise EngineDependencyError(
            "OPENAI_API_KEY is required for Mode B (ADR-009: the key lives in the worker)"
        )
    catalog = load_catalog(settings)
    resolved = profile or RealtimeProfile.from_catalog(
        catalog,
        model=context.profile.llm.model,
        voice=settings.realtime_voice,
        transcription_model=settings.realtime_transcription_model,
    )
    if not resolved.transcription_model:
        logger.warning(
            "no Realtime transcription model configured: learner turns will be recorded "
            "without display text (add params.transcription.model to the realtime profile)"
        )
    resolved_instructions = (
        instructions
        if instructions is not None
        else build_instructions(load_realtime_instructions(settings), context.tail)
    )
    resolved_vad = vad
    if resolved_vad is None:
        from voice_engine.pipecat_adapters import SileroVAD  # lazy: pipecat only in the image

        resolved_vad = SileroVAD(
            sample_rate=settings.sample_rate, confidence=settings.vad_threshold
        )
    kwargs: dict[str, Any] = {}
    if clock is not None:
        kwargs["clock"] = clock
    return ModeBRealtimePipeline(
        transport=transport,
        context=context,
        settings=settings,
        backend=backend,
        profile=resolved,
        instructions=resolved_instructions,
        url=realtime_url(settings.openai_base_url or DEFAULT_BASE_URL, resolved.model),
        api_key=settings.openai_api_key,
        connector=connector
        or WebSocketConnector(timeout_s=settings.realtime_connect_timeout_s),
        vad=resolved_vad,
        fork=fork,
        diagnostic=diagnostic,
        **kwargs,
    )


__all__ = [
    "AUDIO_DELTA_EVENTS",
    "DEFAULT_BASE_URL",
    "Diagnosis",
    "Engine",
    "EngineMode",
    "EngineSelection",
    "LearnerTurnAudio",
    "LearnerTurnFork",
    "MEASURED_FROM_TODO",
    "ModeBRealtimePipeline",
    "NullFork",
    "REALTIME_PROFILE",
    "RealtimeConnector",
    "RealtimeError",
    "RealtimeProfile",
    "RealtimeSocket",
    "RealtimeSpans",
    "WebSocketConnector",
    "WebSocketRealtimeSocket",
    "build_instructions",
    "build_realtime_pipeline",
    "engine_mode",
    "load_catalog",
    "load_realtime_instructions",
    "profile_api",
    "realtime_url",
    "resolve_realtime_prompt",
    "select_engine",
]

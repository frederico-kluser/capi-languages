"""LiveKit Agent worker entrypoint (ROADMAP T3.3, §2.4, §3.3).

The worker is deployed as a LiveKit Cloud Agent in **us-east** (the only agent
compute regions are ``us-east`` and ``eu-central``, §R1); the learner enters
through the São Paulo edge.  Nothing in the ROADMAP gives a measured number for
a worker placed elsewhere, so the topology is a decision to *measure*, not a
latency claim (see §R4.1 and ``.work/roadmap/T3.3.md``).

Launch (the agent name must match ``infra/livekit/agent.yaml`` and the backend's
``LIVEKIT_AGENT_NAME``, which is how ``POST /api/ext/sessions`` dispatches it)::

    python -m voice_engine.app start

``main`` imports ``livekit.agents`` lazily: the module (and the whole test suite)
imports fine without the SDK, and a missing wheel produces
:class:`EngineDependencyError` with the install hint.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any

from voice_engine.adapters import STT, TTS, VAD, Transport, TurnDetector
from voice_engine.backend_client import BackendClient, VoiceBackend
from voice_engine.config import Settings
from voice_engine.context import SessionContext
from voice_engine.errors import (
    BackendError,
    EngineDependencyError,
    PipelineError,
    VoiceEngineError,
)
from voice_engine.flows.corrections import LLMCorrections
from voice_engine.flows.four_three_two import KIND as FOUR_THREE_TWO_KIND
from voice_engine.flows.runtime import FourThreeTwoSession, ProtocolPlan
from voice_engine.flows.verbatim import BackendRoundVerbatim
from voice_engine.llm import LLM, build_llm
from voice_engine.pipecat_adapters import (
    CartesiaTTS,
    DeepgramFluxSTT,
    SileroVAD,
    build_detector,
)
from voice_engine.pipelines.fork import AudioFork, ForkSettings, build_fork
from voice_engine.pipelines.live import (
    LiveFallback,
    LiveVoicePipeline,
    build_live_pipeline,
    realtime_fallback_profile,
)
from voice_engine.pipelines.mode_a_cascade import ModeACascadePipeline, PipelineResult
from voice_engine.pipelines.mode_b_realtime import (
    Engine,
    ModeBRealtimePipeline,
    build_realtime_pipeline,
    profile_api,
    select_engine,
)
from voice_engine.turn import SpeechOutput, TurnPolicy

logger = logging.getLogger(__name__)


def session_from_metadata(metadata: str | None) -> str:
    """Read ``session_id`` from the LiveKit job metadata set by the backend.

    ``POST /api/ext/sessions`` dispatches the agent with
    ``{"session_id": "...", "engine": "...", "kind": "..."}``; the worker must
    refuse to start a room it cannot map to ``ep.voice_sessions``.
    """
    raw = (metadata or "").strip()
    if not raw:
        raise PipelineError("the LiveKit job carries no metadata: no session_id to run")
    try:
        payload = json.loads(raw)
    except ValueError as error:
        raise PipelineError(f"the LiveKit job metadata is not JSON: {raw[:80]!r}") from error
    if not isinstance(payload, Mapping):
        raise PipelineError("the LiveKit job metadata must be a JSON object")
    session_id = str(payload.get("session_id", "")).strip()
    if not session_id:
        raise PipelineError("the LiveKit job metadata has no session_id")
    return session_id


def job_metadata(ctx: Any) -> str:
    """Best-effort read of ``ctx.job.metadata`` (a JobContext, not unit-tested)."""
    job = getattr(ctx, "job", None)
    return str(getattr(job, "metadata", "") or "")


async def _one_delta(text: str) -> AsyncIterator[str]:
    """One-delta stream: the shape :meth:`SpeechOutput.speak` consumes."""
    yield text


class SpeechOutputTutor:
    """``TutorVoice`` over the pipeline's own ``SpeechOutput`` (T5.3, §3.4).

    The 4/3/2 protocol speaks only through :class:`~voice_engine.flows.runtime.TutorVoice`;
    this adapter reuses the exact speech path of a normal tutor turn, so the
    sentence chunker, the barge-in and the T3.3 output accounting apply unchanged.
    """

    def __init__(self, output: SpeechOutput) -> None:
        self._output = output

    async def say(self, text: str, *, kind: str = "") -> None:
        """Speak one protocol line (round start, time signal, corrections…)."""
        words = " ".join(str(text or "").split())
        if not words:
            return
        outcome = await self._output.speak(_one_delta(words))
        logger.info(
            "4/3/2 tutor line (%s): %d chars, %.0f ms of audio",
            kind or "cue",
            len(words),
            outcome.audio_ms,
        )


def _build_protocol_session(
    *,
    context: SessionContext,
    transport: Transport,
    settings: Settings,
    backend: VoiceBackend,
    fork: AudioFork | None,
    tts: TTS,
    llm: LLM,
    clock: Callable[[], float],
) -> tuple[FourThreeTwoSession, SpeechOutput]:
    """Wire the 4/3/2 session from the real objects of this worker (T5.3).

    * the **T4.2 fork** cuts one recorded turn per delivery;
    * the **backend client** writes the end of the session and reads the verbatim
      of each delivery back (``BackendRoundVerbatim``);
    * the **tutor's voice** is the pipeline's own ``SpeechOutput`` behind
      :class:`SpeechOutputTutor`; the **LiveKit data channel** is the transport
      (``publish_data``) behind ``CueSink``;
    * the 2–3 self-repair prompts come from the session's LLM (``LLMCorrections``),
      the same ``llm_router`` profile the tutor uses;
    * the clock is the one the pipeline uses, so the round timer and the tick
      never disagree.
    """
    output = SpeechOutput(
        tts,
        transport,
        clock=clock,
        buffer_chunks=settings.tts_buffer_chunks,
        sentence_max_chars=settings.tts_sentence_max_chars,
    )
    protocol = FourThreeTwoSession(
        context=context,
        backend=backend,
        fork=fork,
        verbatim=BackendRoundVerbatim(client=backend),
        tutor=SpeechOutputTutor(output),
        cues=transport,
        corrections=LLMCorrections(llm),
        settings=settings,
        clock=clock,
    )
    return protocol, output


def _realtime_fallback_factory(
    *,
    context: SessionContext,
    transport: Transport,
    settings: Settings,
    backend: VoiceBackend,
    vad: VAD | None,
    fork: AudioFork | None,
    clock: Callable[[], float] | None,
) -> Callable[[], LiveFallback]:
    """Lazy builder of the ``gpt-realtime-2.1`` engine (GPT-Live handshake fallback).

    Built as a closure on purpose: the profile and the adapters are only resolved
    when the Live handshake has actually failed, so a healthy deployment never
    reads the fallback model nor imports the Realtime path's dependencies.
    """

    def build() -> LiveFallback:
        profile = realtime_fallback_profile(settings)
        logger.warning(
            "session %s: running the gpt-realtime-2.1 fallback (model=%s)",
            context.session_id,
            profile.model,
        )
        return build_realtime_pipeline(
            context=context,
            transport=transport,
            settings=settings,
            backend=backend,
            profile=profile,
            vad=vad,
            fork=fork,
            clock=clock,
        )

    return build


def build_pipeline(
    *,
    context: SessionContext,
    transport: Transport,
    settings: Settings,
    backend: VoiceBackend,
    vad: VAD | None = None,
    barge_in_vad: VAD | None = None,
    stt: STT | None = None,
    tts: TTS | None = None,
    llm: LLM | None = None,
    detector: TurnDetector | None = None,
    policy: TurnPolicy | None = None,
    fork: AudioFork | None = None,
    enable_fork: bool = True,
    clock: Callable[[], float] | None = None,
    protocol: FourThreeTwoSession | None = None,
    protocol_plan: ProtocolPlan | None = None,
    realtime_api: str | None = None,
) -> ModeACascadePipeline | ModeBRealtimePipeline | LiveVoicePipeline:
    """Wire the engine the session asked for (A or B) — one builder, no reload.

    Every injected argument is an override for the tests; production passes only
    ``context``/``transport``/``settings``/``backend`` and the adapters are built
    here.  The engine comes from the session context (``engine`` →
    ``mode_b_realtime.select_engine``): Mode B is a *server-side* session, either
    the GPT-Live bridge (``{OPENAI_BASE_URL}/live/sessions``, preferred when the
    ``realtime`` profile declares ``api: live``) or the ``gpt-realtime-2.1``
    bridge of ``{OPENAI_BASE_URL}/realtime`` (ADR-009); the cascade (Mode A) is
    the legacy/fallback engine.  When the key or the budget profile is missing the
    worker degrades to the cascade instead of failing a learner who is already in
    the room, and a GPT-Live handshake that never completes falls back to the
    Realtime bridge with the reason logged.

    T5.3: a ``four_three_two`` session gets the protocol wired into the cascade —
    ``FourThreeTwoSession`` over the same fork, backend, TTS, room data channel
    and LLM — and the flow drives the deliveries from ``ModeACascadePipeline``.
    ``protocol``/``protocol_plan`` are the injection seam of the suite: when the
    session is built here, the topic plan comes from ``protocol_plan``; while no
    plan has reached the worker the pipeline keeps the standard tutor (the plan
    transport is the remaining deployment item of ``.work/roadmap/T5.3.md``).

    ``realtime_api`` is the test seam of the engine preference: production leaves
    it ``None`` so :func:`select_engine` reads ``realtime.api`` from
    ``config/providers.yaml``.
    """
    # T4.2: one audio fork for the session, whichever engine runs it.  Mode A
    # pushes frames through it; Mode B hands it the assembled turn.
    resolved_fork = fork
    if resolved_fork is None and enable_fork:
        resolved_fork = build_fork(
            session_id=context.session_id, sink=backend, settings=ForkSettings.from_env()
        )
    selection = select_engine(context, settings=settings, api=realtime_api)
    if selection.engine is Engine.LIVE:
        if context.kind == FOUR_THREE_TWO_KIND:
            logger.warning(
                "4/3/2 session %s runs on the GPT-Live engine; the protocol drives the "
                "cascade only, so the standard full-duplex tutor handles this room",
                context.session_id,
            )
        logger.info(
            "session %s: engine live (%s)",
            context.session_id,
            selection.reason or "providers.yaml realtime profile",
        )
        return build_live_pipeline(
            context=context,
            transport=transport,
            settings=settings,
            backend=backend,
            vad=vad,
            fork=resolved_fork,
            fallback=_realtime_fallback_factory(
                context=context,
                transport=transport,
                settings=settings,
                backend=backend,
                vad=vad,
                fork=resolved_fork,
                clock=clock,
            ),
            clock=clock,
        )
    if selection.engine is Engine.REALTIME:
        # With a BYOK profile (`api: live`) the `realtime` profile no longer
        # carries the Realtime model/turn detection: forcing the Realtime bridge
        # with `EP_VOICE_ENGINE=realtime` must read its `alt` entry instead.
        realtime_profile = (
            realtime_fallback_profile(settings) if profile_api(settings) == "live" else None
        )
        if context.kind == FOUR_THREE_TWO_KIND:
            logger.warning(
                "4/3/2 session %s runs on Mode B; the protocol drives the cascade only, "
                "so the standard realtime tutor handles this room",
                context.session_id,
            )
        return build_realtime_pipeline(
            context=context,
            transport=transport,
            settings=settings,
            backend=backend,
            profile=realtime_profile,
            vad=vad,
            fork=resolved_fork,
            clock=clock,
        )
    if selection.degraded:
        logger.warning(
            "session %s asked for engine %s but runs %s: %s",
            context.session_id,
            selection.requested.value,
            selection.engine.value,
            selection.reason,
        )
    resolved_vad = vad or SileroVAD(
        sample_rate=settings.sample_rate, confidence=settings.vad_threshold
    )
    # Barge-in detection needs its own analyzer instance: the gate must see every
    # frame in order, while this one only sees the frames that arrive during
    # playback (Silero's model keeps a recurrent state).
    resolved_barge_in_vad = barge_in_vad or (
        SileroVAD(sample_rate=settings.sample_rate, confidence=settings.vad_threshold)
        if vad is None
        else resolved_vad
    )
    resolved_stt = stt or DeepgramFluxSTT(
        api_key=settings.deepgram_api_key,
        model=context.profile.stt.model,
        sample_rate=settings.sample_rate,
    )
    resolved_tts = tts or CartesiaTTS(
        api_key=settings.cartesia_api_key,
        model=context.profile.tts.model,
        sample_rate=settings.sample_rate,
    )
    resolved_llm = llm or build_llm(settings, profile=context.profile.llm.profile)
    resolved_detector = detector if detector is not None else build_detector(settings)
    resolved_clock = clock if clock is not None else time.monotonic
    resolved_protocol = protocol
    resolved_output: SpeechOutput | None = None
    if resolved_protocol is None and context.kind == FOUR_THREE_TWO_KIND:
        resolved_protocol, resolved_output = _build_protocol_session(
            context=context,
            transport=transport,
            settings=settings,
            backend=backend,
            fork=resolved_fork,
            tts=resolved_tts,
            llm=resolved_llm,
            clock=resolved_clock,
        )
        logger.info(
            "4/3/2 session %s: protocol wired (fork=%s)",
            context.session_id,
            "on" if resolved_fork is not None else "off",
        )
        if protocol_plan is not None:
            protocol_plan.apply(resolved_protocol)
    kwargs: dict[str, Any] = {}
    if clock is not None:
        kwargs["clock"] = clock
    if resolved_output is not None:
        kwargs["output"] = resolved_output
    if resolved_protocol is not None:
        kwargs["protocol"] = resolved_protocol
    return ModeACascadePipeline(
        transport=transport,
        vad=resolved_vad,
        stt=resolved_stt,
        tts=resolved_tts,
        llm=resolved_llm,
        context=context,
        settings=settings,
        backend=backend,
        barge_in_vad=resolved_barge_in_vad,
        detector=resolved_detector,
        policy=policy,
        fork=resolved_fork,
        **kwargs,
    )


async def resolve_provider_settings(settings: Settings, backend: VoiceBackend) -> Settings:
    """Fill the empty provider keys from the backend BYOK store (plan §1/§4).

    The backend owns the effective keys (database > environment, §0 decision 7) and
    exposes them to the worker through ``GET /internal/providers/keys``.  The worker
    only asks when its own environment cannot run the session, and the answer is
    cached per process by :class:`~voice_engine.backend_client.BackendClient`.
    Values are never logged: the log line names which providers became available.
    A backend that does not implement the route (older deployment) or is
    unreachable leaves the placeholder settings untouched — the same graceful
    degradation the engine selection already applies.
    """
    if settings.openai_api_key and settings.openrouter_api_key:
        return settings
    fetch = getattr(backend, "fetch_provider_keys", None)
    if fetch is None:
        logger.debug("the backend client does not expose provider keys: using the environment")
        return settings
    try:
        keys = await fetch()
    except BackendError as error:
        logger.warning("could not read the provider keys from the backend: %s", error)
        return settings
    if not isinstance(keys, Mapping):
        return settings
    openai_key = str(keys.get("openai") or "").strip()
    openrouter_key = str(keys.get("openrouter") or "").strip()
    resolved_openai = settings.openai_api_key or openai_key
    resolved_openrouter = settings.openrouter_api_key or openrouter_key
    if (
        resolved_openai == settings.openai_api_key
        and resolved_openrouter == settings.openrouter_api_key
    ):
        return settings
    logger.info(
        "provider keys resolved from the backend: openai=%s openrouter=%s",
        "backend" if resolved_openai != settings.openai_api_key else "worker",
        "backend" if resolved_openrouter != settings.openrouter_api_key else "worker",
    )
    return replace(
        settings,
        openai_api_key=resolved_openai,
        openrouter_api_key=resolved_openrouter,
    )


async def run_session(
    session_id: str,
    *,
    settings: Settings,
    transport: Transport,
    backend: VoiceBackend,
    **overrides: Any,
) -> PipelineResult:
    """Fetch the context, verify the prefix and run one session to its end.

    The provider keys are resolved first (environment or backend BYOK store), so
    the engine selection already sees a key a BYOK deployment never put in the
    worker's environment.
    """
    settings = await resolve_provider_settings(settings, backend)
    context = await backend.get_context(session_id)
    context.verify_prefix()
    logger.info(
        "session %s: mode %s persona=%s scenario=%s profile=%s",
        session_id,
        context.mode,
        context.persona or "-",
        context.scenario or "-",
        context.profile.llm.profile,
    )
    pipeline = build_pipeline(
        context=context, transport=transport, settings=settings, backend=backend, **overrides
    )
    return await pipeline.run()


def configure_logging(level: str = "INFO") -> None:
    """Plain ``logging`` to stderr; never prints audio, transcripts or keys."""
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )


async def entrypoint(ctx: Any) -> None:
    """LiveKit Agents entrypoint: one room, one session, one pipeline run."""
    settings = Settings.from_env()
    settings.validate()
    configure_logging(settings.log_level)
    if not settings.has_backend:
        raise EngineDependencyError("EP_BACKEND_INTERNAL_URL and EP_SERVICE_TOKEN are required")
    session_id = session_from_metadata(job_metadata(ctx))
    from voice_engine.livekit_transport import LiveKitTransport  # lazy: livekit import

    room = getattr(ctx, "room", None)
    if room is None:
        raise EngineDependencyError(
            "the job carries no LiveKit room: the agent must run inside a LiveKit job"
        )
    # Inside a job the SDK has already connected the room: attach, never rejoin.
    transport = await LiveKitTransport.attach(room, sample_rate=settings.sample_rate)
    backend = BackendClient(
        base_url=settings.backend_url,
        service_token=settings.service_token,
        timeout_s=settings.http_timeout_s,
    )
    try:
        result = await run_session(
            session_id, settings=settings, transport=transport, backend=backend
        )
        logger.info(
            "session %s finished: %d turns, %d barge-in(s), end=%s",
            session_id,
            len(result.turns),
            result.barge_ins,
            result.end_state,
        )
    except VoiceEngineError:
        logger.exception("session %s failed", session_id)
        raise
    finally:
        await backend.aclose()
        await transport.close()


def main(argv: Sequence[str] | None = None) -> None:
    """``python -m voice_engine.app start`` — the LiveKit Agents CLI."""
    settings = Settings.from_env()
    configure_logging(settings.log_level)
    try:
        from livekit import agents
    except ImportError as error:  # pragma: no cover - depends on the image
        raise EngineDependencyError(
            "LiveKit Agents is not installed in this image: "
            "`pip install -r services/voice-engine/requirements.txt`"
        ) from error
    options = agents.WorkerOptions(
        entrypoint_fnc=entrypoint,
        agent_name=settings.livekit_agent_name,
    )
    agents.cli.run_app(options)


if __name__ == "__main__":  # pragma: no cover - process entrypoint
    main()

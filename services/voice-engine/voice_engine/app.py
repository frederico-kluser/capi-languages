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
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from voice_engine.adapters import STT, TTS, VAD, Transport, TurnDetector
from voice_engine.backend_client import BackendClient, VoiceBackend
from voice_engine.config import Settings
from voice_engine.context import SessionContext
from voice_engine.errors import EngineDependencyError, PipelineError, VoiceEngineError
from voice_engine.llm import LLM, build_llm
from voice_engine.pipecat_adapters import (
    CartesiaTTS,
    DeepgramFluxSTT,
    SileroVAD,
    build_detector,
)
from voice_engine.pipelines.fork import AudioFork, ForkSettings, build_fork
from voice_engine.pipelines.mode_a_cascade import ModeACascadePipeline, PipelineResult
from voice_engine.pipelines.mode_b_realtime import (
    Engine,
    ModeBRealtimePipeline,
    build_realtime_pipeline,
    select_engine,
)
from voice_engine.turn import TurnPolicy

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
) -> ModeACascadePipeline | ModeBRealtimePipeline:
    """Wire the engine the session asked for (A or B) — one builder, no reload.

    Every injected argument is an override for the tests; production passes only
    ``context``/``transport``/``settings``/``backend`` and the adapters are built
    here.  The engine comes from the session context (``engine`` →
    ``mode_b_realtime.select_engine``): Mode B is a *server-side* session with
    ``{OPENAI_BASE_URL}/realtime`` (ADR-009), and when its key or its budget
    profile is missing the worker degrades to the cascade of Mode A instead of
    failing a learner who is already in the room.
    """
    # T4.2: one audio fork for the session, whichever engine runs it.  Mode A
    # pushes frames through it; Mode B hands it the assembled turn.
    resolved_fork = fork
    if resolved_fork is None and enable_fork:
        resolved_fork = build_fork(
            session_id=context.session_id, sink=backend, settings=ForkSettings.from_env()
        )
    selection = select_engine(context, settings=settings)
    if selection.engine is Engine.REALTIME:
        return build_realtime_pipeline(
            context=context,
            transport=transport,
            settings=settings,
            backend=backend,
            vad=vad,
            fork=resolved_fork,
            clock=clock,
        )
    if selection.fallback:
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
    kwargs: dict[str, Any] = {}
    if clock is not None:
        kwargs["clock"] = clock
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


async def run_session(
    session_id: str,
    *,
    settings: Settings,
    transport: Transport,
    backend: VoiceBackend,
    **overrides: Any,
) -> PipelineResult:
    """Fetch the context, verify the prefix and run one session to its end."""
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

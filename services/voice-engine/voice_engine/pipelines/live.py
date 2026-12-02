"""Mode B, second engine: the GPT-Live full-duplex bridge (BYOK plan §4).

The learner's audio keeps entering through LiveKit (São Paulo edge → worker in
``us-east``); what changes in this engine is step 3 of §3.4: the worker opens a
**server-side** WebSocket to the GPT-Live endpoint and bridges the room to
``gpt-live-1.1``.  The provider key stays in the worker (ADR-009): nothing in this
module is ever shipped to a browser, and the value is never logged, never put in a
frame and never sent to the room.

Protocol, as the research dossier §1/Q1 states it
-------------------------------------------------
GPT-Live is **not** compatible with ``/v1/realtime``: it is a separate adapter
(this module), and the Realtime bridge of :mod:`voice_engine.pipelines.mode_b_realtime`
stays as the runtime fallback.  The concrete wire contract (confirmed by the
dossier, field spellings to re-check on the first real-key run):

* endpoint ``wss://api.openai.com/v1/live/sessions`` — derived from
  ``OPENAI_BASE_URL`` (``https://`` → ``wss://``, ``http://`` → ``ws://``), so the
  same image works against the provider and a local gateway;
* ``Authorization: Bearer <key>`` on the WebSocket upgrade (server-side only);
* client frames: the **first** is ``session.start`` (``model`` from the
  ``realtime`` profile of ``config/providers.yaml``, ``instructions`` = Appendix
  A.1b + the rendered A.2 tail, PCM16 input/output format, voice); then
  ``session.input_audio.append`` (one base64 PCM16 frame per room frame) and
  ``session.close`` at the end;
* server events: ``session.started``/``session.updated``,
  ``session.input_transcript.delta``, ``session.output_transcript.delta``,
  ``session.output_audio.delta`` (base64 PCM16), ``session.paused``/
  ``session.resumed`` and ``session.closed``.  The reader also tolerates
  ``…transcript.done``/``…audio.done``/``session.turn.done`` spellings (the API
  renamed equivalent events before) and a provider ``error`` event (logged, never
  fatal).

What this module guarantees, and its tests assert
-------------------------------------------------
* the handshake is exactly the one above and the first client frame is
  ``session.start`` with the A.1b+A.2 instructions (same assembly as Mode B);
* the learner's frames are appended as base64 PCM16, in order, byte-for-byte the
  audio the T4.2 fork later turns into a WAV;
* ``session.output_audio.delta`` reaches the transport; a new learner utterance
  while the tutor is speaking flushes the room (local barge-in analogue: the
  protocol has no documented client cancel event, so this module never invents
  one);
* the transcripts are **display-only**: both sides are accumulated from the
  server deltas and persisted to ``/internal/sessions/{id}/turns`` as dialogue
  text (``transcript_stream``); this module has no field, payload key or route
  that could write ``transcript_verbatim`` (that evidence is T4.2's);
* the fork hook is the Mode A one: one completed learner turn is handed **once**
  to the injected :class:`LearnerTurnFork`, and :meth:`LiveVoicePipeline.close`
  drains it **before** ``POST /internal/sessions/{id}/end`` / ``session.ended``;
* a handshake that never completes does not fail the learner's session: the
  pipeline logs the reason and delegates to the injected Realtime fallback
  (:class:`LiveFallback`, built by :func:`build_live_pipeline`'s caller).  The
  fallback owns the session then — this pipeline does not end it twice;
* latency instrumentation (:attr:`LiveSpans`): ``realtime_connect`` (handshake),
  ``first_audio_delta`` (learner's end of speech → first output audio) and the
  last turn's ``total``; the São Paulo fields stay empty with
  ``MEASURED_FROM_TODO`` because only a human run with a real key can fill them.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any, Protocol, runtime_checkable

from voice_engine.adapters import VAD, AudioChunk, AudioFrame, Transport
from voice_engine.backend_client import VoiceBackend
from voice_engine.config import Settings
from voice_engine.context import Message, SessionContext
from voice_engine.errors import (
    BackendError,
    EngineDependencyError,
    SessionEnded,
    VoiceEngineError,
)
from voice_engine.pipelines.mode_a_cascade import (
    LEARNER,
    TUTOR,
    PipelineResult,
    TurnOutcome,
)
from voice_engine.pipelines.mode_b_realtime import (
    DEFAULT_BASE_URL,
    MEASURED_FROM_TODO,
    REALTIME_PROFILE,
    Engine,
    LearnerTurnAudio,
    LearnerTurnFork,
    NullFork,
    RealtimeConnector,
    RealtimeProfile,
    RealtimeSocket,
    RealtimeSpans,
    WebSocketConnector,
    build_instructions,
    load_catalog,
    load_realtime_instructions,
)
from voice_engine.telemetry import TurnSpans
from voice_engine.turn import VADGate

logger = logging.getLogger(__name__)

#: The endpoint of the GPT-Live WebSocket (research dossier §1/Q1).
LIVE_PATH = "live/sessions"

#: Client frames.
SESSION_START = "session.start"
INPUT_AUDIO_APPEND = "session.input_audio.append"
SESSION_CLOSE = "session.close"

#: Server events (the documented spelling first, the renamed one tolerated after).
SESSION_STARTED = "session.started"
INPUT_TRANSCRIPT_DELTA_EVENTS = frozenset({"session.input_transcript.delta"})
INPUT_TRANSCRIPT_DONE_EVENTS = frozenset({"session.input_transcript.done"})
OUTPUT_TRANSCRIPT_DELTA_EVENTS = frozenset({"session.output_transcript.delta"})
OUTPUT_TRANSCRIPT_DONE_EVENTS = frozenset({"session.output_transcript.done"})
OUTPUT_AUDIO_DELTA_EVENTS = frozenset({"session.output_audio.delta"})
OUTPUT_AUDIO_DONE_EVENTS = frozenset({"session.output_audio.done"})
TURN_DONE_EVENTS = frozenset({"session.turn.done", "session.response.done"})
SESSION_CLOSED_EVENTS = frozenset({"session.closed"})
SESSION_IDLE_EVENTS = frozenset({"session.updated", "session.paused", "session.resumed"})

#: The `realtime` turn detection §R1 verified: used by the Realtime fallback when
#: the BYOK profile stops declaring it (the live profile has no server-side VAD).
DEFAULT_FALLBACK_TURN_DETECTION: Mapping[str, Any] = MappingProxyType(
    {"type": "semantic_vad", "eagerness": "auto"}
)


class LiveError(VoiceEngineError):
    """The GPT-Live bridge could not keep the contract of BYOK plan §4.

    Raised for a handshake that never completed or a protocol violation the worker
    must not paper over.  Provider ``error`` events are logged, not raised: the
    session must survive a rejected optional parameter (same policy as Mode B).
    """


@dataclass(frozen=True)
class LiveProfile:
    """Resolved settings of one GPT-Live session (ids from ``providers.yaml``).

    The model comes from the ``realtime`` profile the backend also uses (its
    primary model is ``gpt-live-1.1`` when the profile declares ``api: live``), and
    the voice is the profile's ``params.voices.tutor`` (``halo`` in the canonical
    block) unless the deployment overrides it with ``EP_REALTIME_VOICE``.  Nothing
    here is a constant of the code.
    """

    profile: str = REALTIME_PROFILE
    provider: str = "openai"
    model: str = ""
    api: str = "live"
    voice: str = ""

    @classmethod
    def from_catalog(
        cls,
        catalog: Mapping[str, Any],
        *,
        profile: str = REALTIME_PROFILE,
        model: str = "",
        voice: str = "",
    ) -> LiveProfile:
        """Read the ``realtime`` profile; fail fast when the contract is missing."""
        profiles = catalog.get("profiles")
        spec = profiles.get(profile) if isinstance(profiles, Mapping) else None
        if not isinstance(spec, Mapping):
            raise EngineDependencyError(
                f"config/providers.yaml has no {profile!r} profile (ROADMAP §3.6); "
                "the worker cannot open a GPT-Live session without it"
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
        voices = params.get("voices")
        voices = voices if isinstance(voices, Mapping) else {}
        return cls(
            profile=profile,
            provider=str(spec.get("provider") or "openai"),
            model=resolved_model,
            api=str(spec.get("api") or "realtime").strip().lower() or "realtime",
            voice=str(voice or params.get("voice") or voices.get("tutor") or "").strip(),
        )


def live_url(base_url: str) -> str:
    """``{OPENAI_BASE_URL}/live/sessions`` with the WebSocket scheme.

    ``https://`` becomes ``wss://`` and ``http://`` becomes ``ws://`` so a local
    gateway or a mock server works the same way as the provider.  A base that
    already ends in ``/live/sessions`` is returned unchanged (idempotent).
    """
    base = (base_url or DEFAULT_BASE_URL).strip().rstrip("/")
    if base.startswith("https://"):
        websocket = "wss://" + base[len("https://") :]
    elif base.startswith("http://"):
        websocket = "ws://" + base[len("http://") :]
    elif base.startswith(("wss://", "ws://")):
        websocket = base
    else:
        raise EngineDependencyError(f"OPENAI_BASE_URL must be an http(s) URL, got {base!r}")
    if websocket.endswith(f"/{LIVE_PATH}"):
        return websocket
    return f"{websocket}/{LIVE_PATH}"


def realtime_fallback_profile(settings: Settings) -> RealtimeProfile:
    """The ``gpt-realtime-2.1`` profile used when the GPT-Live handshake fails.

    The BYOK ``realtime`` profile is a *live* profile: it may no longer carry the
    Realtime turn detection or a Realtime model.  The fallback therefore reads the
    documented ``alt`` entry (``{model: gpt-realtime-2.1, api: realtime}``) and
    keeps the §R1 turn detection (``semantic_vad``/``eagerness: auto``) that T4.1
    verified.  On a pre-BYOK catalogue the profile itself is the fallback and both
    values come from it unchanged.
    """
    catalog = load_catalog(settings)
    profiles = catalog.get("profiles")
    raw_spec = profiles.get(REALTIME_PROFILE) if isinstance(profiles, Mapping) else None
    spec: Mapping[str, Any] = raw_spec if isinstance(raw_spec, Mapping) else {}
    raw_params = spec.get("params")
    params: Mapping[str, Any] = raw_params if isinstance(raw_params, Mapping) else {}
    raw_detection = params.get("turn_detection")
    turn_detection: Mapping[str, Any] = (
        raw_detection if isinstance(raw_detection, Mapping) else {}
    )
    if not str(turn_detection.get("type") or ""):
        turn_detection = DEFAULT_FALLBACK_TURN_DETECTION
    api = str(spec.get("api") or "realtime").strip().lower()
    model = ""
    alt = spec.get("alt")
    if isinstance(alt, Sequence):
        for entry in alt:
            if isinstance(entry, Mapping) and str(entry.get("api") or "").lower() == "realtime":
                model = str(entry.get("model") or "").strip()
                if model:
                    break
    if not model and api != "live":
        model = str(spec.get("model") or "").strip()
    if not model:
        raise EngineDependencyError(
            "no gpt-realtime model for the fallback: declare "
            "`alt: [{model: gpt-realtime-2.1, api: realtime}]` in the realtime profile "
            "of config/providers.yaml, or set EP_VOICE_ENGINE=realtime"
        )
    raw_transcription = params.get("transcription")
    transcription: Mapping[str, Any] = (
        raw_transcription if isinstance(raw_transcription, Mapping) else {}
    )
    raw_voices = params.get("voices")
    voices: Mapping[str, Any] = raw_voices if isinstance(raw_voices, Mapping) else {}
    return RealtimeProfile(
        profile=REALTIME_PROFILE,
        provider="openai",
        model=model,
        turn_detection=dict(turn_detection),
        voice=str(settings.realtime_voice or params.get("voice") or voices.get("tutor") or ""),
        transcription_model=str(
            settings.realtime_transcription_model or transcription.get("model") or ""
        ).strip(),
    )


@runtime_checkable
class LiveFallback(Protocol):
    """The engine that takes over when the GPT-Live handshake fails."""

    async def run(self) -> PipelineResult: ...


#: The socket/connector protocols are the Mode B ones: one WebSocket that the
#: worker sends JSON frames on and reads JSON events from.  Reusing them keeps the
#: networking code single-sourced (and the suite can drive either engine with the
#: same scripted socket).
LiveSocket = RealtimeSocket
LiveConnector = RealtimeConnector


@dataclass
class _LiveTurn:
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


class LiveVoicePipeline:
    """LiveKit room ⇄ server-side GPT-Live session, for one learner.

    The pipeline is deliberately free of SDK calls: the room is a
    :class:`voice_engine.adapters.Transport`, the provider is a
    :class:`voice_engine.pipelines.mode_b_realtime.RealtimeSocket` created by an
    injected connector, so the whole turn loop runs offline against a scripted
    socket (``tests/test_live.py``) while the real connector is wired in
    :func:`build_live_pipeline`.

    Turn boundaries are local: the learner's utterance opens on the VAD gate's
    confirmed speech and closes after ``EP_ENDPOINT_MIN_SILENCE_MS`` of silence;
    the server transcript deltas are accumulated for the display turn, and a
    pending turn is flushed when the next utterance starts and when the session
    ends (never losing the last turn's text or fork).
    """

    def __init__(
        self,
        *,
        transport: Transport,
        context: SessionContext,
        settings: Settings,
        backend: VoiceBackend,
        profile: LiveProfile,
        instructions: str,
        url: str,
        api_key: str,
        connector: LiveConnector,
        vad: VAD,
        fork: LearnerTurnFork | None = None,
        fallback: Callable[[], LiveFallback] | None = None,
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
        self._fallback = fallback
        self._gate = VADGate(
            vad,
            threshold=settings.vad_threshold,
            preroll_frames=settings.vad_preroll_frames,
            min_speech_frames=settings.vad_min_speech_frames,
        )
        self._clock = clock

        self._socket: LiveSocket | None = None
        self._events: AsyncIterator[Mapping[str, Any]] | None = None
        self._pump_task: asyncio.Task[None] | None = None
        self._connect_started: float | None = None
        self._spans = RealtimeSpans()
        self._turn: _LiveTurn | None = None
        self._turns: list[TurnOutcome] = []
        self._history: list[Message] = []
        self._errors: list[str] = []
        self._turn_index = 0
        self._streaming = False
        self._input_closed = False
        self._barge_ins = 0
        self._pending_learner_text = ""
        self._stop = False
        self._closed = False
        self._degraded = ""
        self._end_state: dict[str, Any] = {}

    # -- public API ----------------------------------------------------------
    @property
    def session_id(self) -> str:
        return self._context.session_id

    @property
    def engine(self) -> Engine:
        """The §3.5 ``ep.voice_sessions.engine`` value this pipeline runs."""
        return Engine.LIVE

    @property
    def turns(self) -> tuple[TurnOutcome, ...]:
        return tuple(self._turns)

    @property
    def history(self) -> tuple[Message, ...]:
        """Display transcript of the conversation (never evidence)."""
        return tuple(self._history)

    @property
    def errors(self) -> tuple[str, ...]:
        """Bounded messages of the provider ``error`` events (never content)."""
        return tuple(self._errors)

    @property
    def spans(self) -> RealtimeSpans:
        """Same shape as Mode B's spans, so §R4.1 can compare both engines."""
        return self._spans

    @property
    def profile(self) -> LiveProfile:
        return self._profile

    @property
    def barge_ins(self) -> int:
        return self._barge_ins

    @property
    def degraded(self) -> str:
        """The handshake reason when the Realtime fallback took over (else "")."""
        return self._degraded

    async def run(self) -> PipelineResult:
        """Connect, bridge the room until the session closes; always ends the session."""
        try:
            await self._connect()
        except Exception as error:  # noqa: BLE001 - any handshake failure is a fallback
            self._degraded = f"{type(error).__name__}: {error}"
            logger.warning(
                "GPT-Live handshake failed for session %s (%s); falling back to the "
                "gpt-realtime-2.1 bridge",
                self.session_id,
                self._degraded,
            )
            await self._release_socket()
            if self._fallback is None:
                # No fallback is a deployment error: close the session properly so
                # the backend does not keep it open, then propagate the failure.
                await self.close()
                raise
            try:
                engine = self._fallback()
            except Exception:  # noqa: BLE001 - a broken fallback must still end the session
                logger.warning(
                    "the gpt-realtime-2.1 fallback could not be built: ending the session",
                    exc_info=True,
                )
                await self.close()
                raise
            # The fallback owns the session from here on: it ends it and closes the
            # room, so this pipeline must not do either.
            self._closed = True
            self._stop = True
            return await engine.run()
        pump = asyncio.create_task(self._pump(), name=f"live-input-{self.session_id}")
        self._pump_task = pump
        try:
            events = self._events
            if events is None:
                raise LiveError("the GPT-Live session produced no event stream")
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
        """End the session exactly once and release the socket, backend and room.

        Order matters: the pending display turn is flushed, then the T4.2 fork is
        drained, and only then the backend gets ``POST /internal/sessions/{id}/end``
        (``session.ended``) — the same contract Mode B keeps.
        """
        if self._closed:
            return self._end_state
        self._closed = True
        self._stop = True
        try:
            await self._flush_turn()
        except Exception:  # noqa: BLE001 - teardown must not mask the first error
            logger.warning("could not flush the pending turn while closing", exc_info=True)
        try:
            await self._fork.drain()
        except Exception:  # noqa: BLE001 - a stuck upload must not hide session end
            logger.warning("the audio fork did not drain before the session ended", exc_info=True)
        if self._socket is not None:
            try:
                await self._socket.send({"type": SESSION_CLOSE})
            except Exception:  # noqa: BLE001 - teardown must not mask the first error
                logger.debug("could not send session.close", exc_info=True)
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
            ("socket", self._release_socket()),
            ("backend", self._backend.aclose()),
            ("transport", self._transport.close()),
        ):
            try:
                await closer
            except Exception:  # noqa: BLE001 - teardown must not mask the first error
                logger.warning("error closing %s", name, exc_info=True)
        return self._end_state

    # -- connection ----------------------------------------------------------
    def session_start(self) -> Mapping[str, Any]:
        """The first client frame of the GPT-Live handshake (BYOK plan §4)."""
        audio_input: dict[str, Any] = {
            "format": {"type": "audio/pcm", "rate": self._settings.sample_rate}
        }
        audio_output: dict[str, Any] = {
            "format": {"type": "audio/pcm", "rate": self._settings.sample_rate}
        }
        if self._profile.voice:
            audio_output["voice"] = self._profile.voice
        return {
            "type": SESSION_START,
            "session": {
                "model": self._profile.model,
                "instructions": self._instructions,
                "audio": {"input": audio_input, "output": audio_output},
            },
        }

    async def _connect(self) -> None:
        if not self._api_key:
            raise EngineDependencyError(
                "OPENAI_API_KEY is empty: the GPT-Live engine talks to the provider "
                "server-side (ADR-009 keeps the key in the worker)"
            )
        self._connect_started = self._clock()
        self._socket = await self._connector.connect(url=self._url, api_key=self._api_key)
        self._events = self._socket.events()
        await self._socket.send(self.session_start())
        logger.info(
            "GPT-Live session %s opening: model=%s voice=%s url=%s",
            self.session_id,
            self._profile.model,
            self._profile.voice or "-",
            self._url.split("?", 1)[0],
        )
        try:
            await asyncio.wait_for(
                self._await_started(), timeout=self._settings.realtime_connect_timeout_s
            )
        except TimeoutError as error:
            raise LiveError(
                "the provider did not confirm session.start within "
                f"{self._settings.realtime_connect_timeout_s:.0f} s"
            ) from error

    async def _await_started(self) -> None:
        """Consume events until ``session.started`` (the handshake confirmation)."""
        while True:
            event = await self._next_event()
            kind = str(event.get("type") or "")
            if kind == SESSION_STARTED:
                self._on_started()
                return
            if kind in SESSION_CLOSED_EVENTS:
                raise LiveError("the provider closed the socket before session.started")
            if kind == "error":
                self._on_error(event)
                message = self._errors[-1] if self._errors else "unknown error"
                raise LiveError(f"the provider rejected session.start: {message}")
            logger.debug("GPT-Live event before session.started ignored: %s", kind)

    async def _next_event(self) -> Mapping[str, Any]:
        events = self._events
        if events is None:
            raise LiveError("the GPT-Live session produced no event stream")
        try:
            return await events.__anext__()
        except StopAsyncIteration as error:
            raise LiveError("the GPT-Live socket closed before session.started") from error

    def _on_started(self) -> None:
        if self._connect_started is None:
            return
        connect_ms = (self._clock() - self._connect_started) * 1000.0
        self._spans = replace(self._spans, realtime_connect=connect_ms)
        self._connect_started = None
        logger.info(
            "GPT-Live connected in %.0f ms (model=%s, measured_from=%r %s)",
            connect_ms,
            self._profile.model,
            self._spans.measured_from,
            MEASURED_FROM_TODO,
        )

    async def _release_socket(self) -> None:
        if self._socket is not None:
            await self._socket.close()
            self._socket = None
            self._events = None

    async def _stop_tasks(self) -> None:
        task = self._pump_task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001 - a dead reader still ends the session
                logger.warning("the GPT-Live input reader failed", exc_info=True)
        self._pump_task = None

    # -- microphone → GPT-Live ----------------------------------------------
    async def _pump(self) -> None:
        """Append every room frame to the live input buffer (continuous audio)."""
        try:
            async for frame in self._transport.frames():
                await self._on_frame(frame)
                if self._stop:
                    break
        finally:
            self._input_closed = True

    async def _on_frame(self, frame: AudioFrame) -> None:
        decision = await self._gate.process(frame)
        streaming = self._streaming
        new_utterance = decision.speech and (
            self._turn is None or self._turn.audio_closed
        )
        if new_utterance and self._turn is not None:
            # The learner started speaking again: the previous turn is complete
            # (its tutor audio is what a barge-in interrupts).
            self._turn.barge_in = streaming
            await self._finish_turn("next_turn")
            self._gate.close_turn()
        if decision.speech:
            if self._turn is not None:
                self._turn.silence_ms = 0.0
        elif self._turn is not None and not self._turn.audio_closed:
            self._turn.silence_ms += frame.duration_ms
        if self._turn is None and decision.forwarding:
            # A learner turn starts on confirmed speech; the VAD's bounded
            # pre-roll keeps the first phoneme in the fork (§3.4, T4.2).
            self._turn = _LiveTurn(
                index=self._turn_index,
                started_at=self._clock(),
                frames=list(decision.frames),
            )
        elif self._turn is not None and not self._turn.audio_closed:
            self._turn.frames.append(frame)
        if new_utterance and streaming:
            await self._flush_output()
        if (
            not decision.speech
            and self._turn is not None
            and not self._turn.audio_closed
            and self._turn.silence_ms >= self._settings.endpoint_min_silence_ms
        ):
            self._turn.audio_closed = True
            self._turn.speech_stopped_at = self._clock()
        await self._append_audio(frame)

    async def _flush_output(self) -> None:
        """Barge-in: drop the audio the room already buffered, never a cancel frame.

        The GPT-Live protocol has no documented client cancel event (dossier §1/Q1
        lists only ``session.input_audio.append`` and ``session.close``), so the
        server stops the response itself; flushing the room is what the worker can
        own.  An invented cancel frame would be worse than the server's latency.
        """
        self._barge_ins += 1
        try:
            await self._transport.clear_audio()
        except Exception:  # noqa: BLE001 - a failing room must not stop the turn
            logger.warning("could not flush the room during barge-in", exc_info=True)
        logger.info("barge-in: the room was flushed while the tutor was speaking")

    async def _append_audio(self, frame: AudioFrame) -> None:
        if self._socket is None:
            return
        payload = base64.b64encode(frame.data).decode("ascii")
        await self._socket.send({"type": INPUT_AUDIO_APPEND, "audio": payload})

    # -- server events -------------------------------------------------------
    async def _handle(self, event: Mapping[str, Any]) -> None:
        kind = str(event.get("type") or "")
        if kind == SESSION_STARTED:
            self._on_started()
        elif kind in SESSION_IDLE_EVENTS:
            logger.debug("GPT-Live session event %s", kind)
        elif kind in INPUT_TRANSCRIPT_DELTA_EVENTS:
            self._on_input_transcript_delta(event)
        elif kind in INPUT_TRANSCRIPT_DONE_EVENTS:
            self._on_input_transcript_done(event)
        elif kind in OUTPUT_TRANSCRIPT_DELTA_EVENTS:
            self._on_output_transcript_delta(event)
        elif kind in OUTPUT_TRANSCRIPT_DONE_EVENTS:
            await self._on_output_transcript_done(event)
        elif kind in OUTPUT_AUDIO_DELTA_EVENTS:
            await self._on_audio_delta(event)
        elif kind in OUTPUT_AUDIO_DONE_EVENTS or kind in TURN_DONE_EVENTS:
            await self._on_turn_done()
        elif kind in SESSION_CLOSED_EVENTS:
            logger.debug("GPT-Live session %s closed by the provider", self.session_id)
            self._stop = True
        elif kind == "error":
            self._on_error(event)
        else:
            logger.debug("GPT-Live event ignored: %s", kind)

    def _on_input_transcript_delta(self, event: Mapping[str, Any]) -> None:
        delta = str(event.get("delta") or event.get("text") or "")
        if not delta:
            return
        if self._turn is None:
            # The transcript may land after the turn closed (it is a separate
            # provider call): keep it for the next open turn, never as evidence.
            self._pending_learner_text += delta
            return
        self._turn.learner_text += delta

    def _on_input_transcript_done(self, event: Mapping[str, Any]) -> None:
        transcript = str(event.get("transcript") or event.get("text") or "").strip()
        if not transcript:
            return
        if self._turn is None:
            self._pending_learner_text = transcript
        else:
            self._turn.learner_text = transcript

    def _on_output_transcript_delta(self, event: Mapping[str, Any]) -> None:
        delta = str(event.get("delta") or event.get("text") or "")
        if not delta:
            return
        turn = self._turn
        if turn is None:
            logger.debug("GPT-Live output transcript with no open turn dropped")
            return
        turn.tutor_text += delta

    async def _on_output_transcript_done(self, event: Mapping[str, Any]) -> None:
        turn = self._turn
        if turn is None:
            return
        transcript = str(event.get("transcript") or event.get("text") or "").strip()
        if transcript:
            turn.tutor_text = transcript
        await self._finish_if_closed()

    async def _on_audio_delta(self, event: Mapping[str, Any]) -> None:
        turn = self._turn
        try:
            data = base64.b64decode(str(event.get("delta") or ""), validate=True)
        except (binascii.Error, ValueError):
            logger.warning("GPT-Live: undecodable audio delta dropped")
            return
        if not data:
            return
        chunk = AudioChunk(data=data, sample_rate=self._settings.sample_rate)
        if turn is None:
            if self._turns or self._turn_index:
                # Late audio of a turn that was already closed and recorded (the
                # barge-in case): it must not reach the room after the cut.
                logger.debug("GPT-Live late audio delta dropped")
                return
            # The tutor may greet before the learner's first utterance: that audio
            # belongs to the room, it simply has no display turn to account for.
            self._streaming = True
            await self._transport.write_audio(chunk)
            return
        if turn.first_audio_ms is None:
            reference = (
                turn.speech_stopped_at
                if turn.speech_stopped_at is not None
                else turn.started_at
            )
            turn.first_audio_ms = (self._clock() - reference) * 1000.0
            logger.debug(
                "GPT-Live turn %d: first audio delta after %.0f ms",
                turn.index,
                turn.first_audio_ms,
            )
        turn.audio_ms += chunk.duration_ms
        self._streaming = True
        await self._transport.write_audio(chunk)

    async def _on_turn_done(self) -> None:
        await self._finish_if_closed()

    async def _finish_if_closed(self) -> None:
        """Finish the turn when the server says it is done and its audio is closed."""
        turn = self._turn
        if turn is None or not turn.audio_closed:
            return
        await self._finish_turn("response_done")

    def _on_error(self, event: Mapping[str, Any]) -> None:
        payload = event.get("error")
        payload = payload if isinstance(payload, Mapping) else {}
        message = str(payload.get("message") or payload.get("code") or "unknown error")
        self._errors.append(message[:200])
        logger.warning("GPT-Live error event: %s", message[:200])

    # -- one turn ------------------------------------------------------------
    async def _flush_turn(self) -> None:
        if self._turn is not None:
            await self._finish_turn("closed")

    async def _finish_turn(self, reason: str) -> TurnOutcome | None:
        turn = self._turn
        self._turn = None
        self._streaming = False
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
            "GPT-Live turn %d done: first_audio=%s eot=%.0f total=%.0f barge_in=%s reason=%s",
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
        return outcome

    async def _record(self, *, turn: _LiveTurn, spans: TurnSpans) -> bool:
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
                # Like Mode B, there are no separate STT/TTS rows to price: the
                # ledger gets the spans of the turn and no provider record.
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

    async def _fork_turn(self, turn: _LiveTurn) -> None:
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


def build_live_pipeline(
    *,
    context: SessionContext,
    transport: Transport,
    settings: Settings,
    backend: VoiceBackend,
    profile: LiveProfile | None = None,
    instructions: str | None = None,
    connector: LiveConnector | None = None,
    vad: VAD | None = None,
    fork: LearnerTurnFork | None = None,
    fallback: Callable[[], LiveFallback] | None = None,
    clock: Callable[[], float] | None = None,
) -> LiveVoicePipeline:
    """Wire the GPT-Live engine from the session context and ``config/providers.yaml``.

    The key is read from the worker's environment (or injected from the backend's
    BYOK store by the entrypoint) and handed only to the connector; the model and
    voice come from the profile, and the instructions are the same A.1b + A.2 tail
    Mode B sends.  ``fallback`` is the lazy factory of the realtime engine
    (:func:`realtime_fallback_profile` + ``build_realtime_pipeline``): it is only
    called when the handshake does not complete.
    """
    if not settings.has_realtime:
        raise EngineDependencyError(
            "OPENAI_API_KEY is required for the GPT-Live engine (ADR-009: the key lives "
            "in the worker)"
        )
    catalog = load_catalog(settings)
    resolved = profile or LiveProfile.from_catalog(
        catalog, model=context.profile.llm.model, voice=settings.realtime_voice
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
    return LiveVoicePipeline(
        transport=transport,
        context=context,
        settings=settings,
        backend=backend,
        profile=resolved,
        instructions=resolved_instructions,
        url=live_url(settings.openai_base_url or DEFAULT_BASE_URL),
        api_key=settings.openai_api_key,
        connector=connector
        or WebSocketConnector(timeout_s=settings.realtime_connect_timeout_s),
        vad=resolved_vad,
        fork=fork,
        fallback=fallback,
        **kwargs,
    )


__all__ = [
    "DEFAULT_FALLBACK_TURN_DETECTION",
    "INPUT_AUDIO_APPEND",
    "INPUT_TRANSCRIPT_DELTA_EVENTS",
    "LIVE_PATH",
    "LiveConnector",
    "LiveError",
    "LiveFallback",
    "LiveProfile",
    "LiveSocket",
    "LiveVoicePipeline",
    "OUTPUT_AUDIO_DELTA_EVENTS",
    "OUTPUT_TRANSCRIPT_DELTA_EVENTS",
    "SESSION_CLOSE",
    "SESSION_CLOSED_EVENTS",
    "SESSION_START",
    "SESSION_STARTED",
    "build_live_pipeline",
    "live_url",
    "realtime_fallback_profile",
]

"""Mode A: the cascade of ROADMAP §3.4 (VAD → turn → LLM → TTS → LiveKit).

The pipeline is deliberately free of SDK calls: :class:`ModeACascadePipeline`
takes the five protocols of :mod:`voice_engine.adapters`, the session context
handed out by the backend and a settings object, so the whole turn loop runs
offline with fakes (``tests/``), while the real adapters are wired in
:mod:`voice_engine.app`.

What this module guarantees, and its tests assert:

* **one LLM stream per turn** — exactly one ``llm.stream`` call per completed
  turn, no retries that would double-bill (T3.3);
* **the VAD gate is in front of the STT** — the STT only ever sees frames the
  gate forwarded;
* **barge-in** — the reader task keeps pumping the microphone while the tutor
  speaks, so the learner can interrupt; the pending TTS buffer is dropped and
  the transport buffer flushed;
* **hesitation pauses do not end a turn** — the decision belongs to
  :class:`voice_engine.turn.TurnPolicy`, never to a fixed silence timer on the
  provider side;
* **the prefix is verified every turn** and the tail is always the last message
  of the prompt (Appendix A.2);
* **the learner's audio is forked** — every frame the gate forwards to the STT is
  also handed to :class:`voice_engine.pipelines.fork.AudioFork`, which uploads one
  WAV per accepted turn (T4.2); the two calls on that path are synchronous, so the
  branch adds no await and no provider latency to the conversation;
* **every turn is measured and recorded** (``/internal/turns`` and
  ``/internal/usage``) and the session is closed with ``/internal/sessions/{id}/end``
  even when the transport dies — that is what emits ``session.ended``.

The 4/3/2 protocol (T5.3) plugs into this loop as an optional ``protocol``: the
pipeline starts it before the first frame, ticks it on every frame, closes the
delivery when the round timer runs out and uses ``protocol.turn_policy`` for the
end-of-turn decision — which is what keeps a delivery open past the hard
endpoint.  Without a protocol the loop is exactly the T3.3 cascade.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from voice_engine.adapters import STT, TTS, VAD, AudioFrame, Transport, TurnDetector
from voice_engine.backend_client import VoiceBackend
from voice_engine.config import Settings
from voice_engine.context import Message, SessionContext
from voice_engine.errors import BackendError, SessionEnded
from voice_engine.flows.four_three_two import FlowError
from voice_engine.llm import LLM
from voice_engine.pipelines.fork import AudioFork
from voice_engine.telemetry import Stopwatch, TurnSpans, UsageRecord, stt_usage, tts_usage
from voice_engine.turn import OutputStats, SpeechOutput, TurnDecision, TurnPolicy, VADGate

if TYPE_CHECKING:  # pragma: no cover - the runtime imports this module back
    from voice_engine.flows.runtime import FourThreeTwoSession

logger = logging.getLogger(__name__)

#: ``SentenceChunker``/``SpeechOutput`` need a cache key per turn; the backend
#: stores at most ``max_length`` turns in one request, so batching is trivial.
LEARNER = "learner"
TUTOR = "tutor"


class TurnDecider(Protocol):
    """End-of-turn decision: the T3.3 :class:`TurnPolicy` or the 4/3/2's wrapper."""

    def decide(
        self,
        *,
        silence_ms: float,
        semantic_score: float | None = None,
        turn_ms: float = 0.0,
        heard_speech: bool = True,
    ) -> TurnDecision: ...


@dataclass(frozen=True)
class TurnOutcome:
    """One completed voice turn, exactly as it was measured and recorded."""

    turn_index: int
    transcript: str
    answer: str
    recorded: bool
    barge_in: bool
    spans: TurnSpans
    usage: tuple[UsageRecord, ...] = ()
    stt_audio_ms: float = 0.0
    tts_characters: int = 0
    tts_audio_ms: float = 0.0
    end_reason: str = "semantic"


@dataclass(frozen=True)
class PipelineResult:
    """What one session produced (used by the entrypoint log and by the tests)."""

    session_id: str
    turns: tuple[TurnOutcome, ...] = ()
    closed: bool = False
    end_state: Mapping[str, Any] = field(default_factory=dict)

    @property
    def barge_ins(self) -> int:
        return sum(1 for turn in self.turns if turn.barge_in)


class ModeACascadePipeline:
    """The cascade of §3.4 for one LiveKit room."""

    def __init__(
        self,
        *,
        transport: Transport,
        vad: VAD,
        stt: STT,
        tts: TTS,
        llm: LLM,
        context: SessionContext,
        settings: Settings,
        backend: VoiceBackend,
        barge_in_vad: VAD | None = None,
        detector: TurnDetector | None = None,
        policy: TurnPolicy | None = None,
        output: SpeechOutput | None = None,
        fork: AudioFork | None = None,
        protocol: FourThreeTwoSession | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._transport = transport
        self._vad = vad
        self._stt = stt
        self._tts = tts
        self._llm = llm
        self._context = context
        self._settings = settings
        self._backend = backend
        #: A second VAD instance for barge-in: the gate's detector has to see every
        #: frame in order (Silero's model is recurrent), and the reader consumes
        #: frames ahead of the gate while the tutor is speaking.
        self._barge_in_vad = barge_in_vad or vad
        self._detector = detector
        #: T5.3 — when present, the 4/3/2 decides when a delivery ends (silence
        #: never does); an explicit ``policy`` still wins over the protocol's.
        self._protocol = protocol
        self._protocol_running = False
        self._policy: TurnDecider = policy or (
            protocol.turn_policy
            if protocol is not None
            else TurnPolicy(
                min_silence_ms=settings.endpoint_min_silence_ms,
                hesitation_ms=settings.hesitation_ms,
                hard_endpoint_ms=settings.hard_endpoint_ms,
                semantic_threshold=settings.semantic_turn_threshold,
                max_turn_ms=settings.max_turn_ms,
            )
        )
        self._gate = VADGate(
            vad,
            threshold=settings.vad_threshold,
            preroll_frames=settings.vad_preroll_frames,
            min_speech_frames=settings.vad_min_speech_frames,
        )
        self._output = output or SpeechOutput(
            tts,
            transport,
            clock=clock,
            buffer_chunks=settings.tts_buffer_chunks,
            sentence_max_chars=settings.tts_sentence_max_chars,
        )
        #: T4.2 — the parallel branch of the microphone: ``None`` when disabled.
        self._fork = fork
        self._clock = clock

        self._frames: asyncio.Queue[AudioFrame | None] = asyncio.Queue()
        self._history: list[Message] = []
        self._turn_index = 0
        self._turn_open = False
        self._silence_ms = 0.0
        self._turn_ms = 0.0
        self._barge_in = False
        self._closed = False
        self._end_state: dict[str, Any] = {}
        self._turns: list[TurnOutcome] = []
        self._pump_task: asyncio.Task[None] | None = None

    # -- public API ----------------------------------------------------------
    @property
    def session_id(self) -> str:
        return self._context.session_id

    @property
    def turns(self) -> tuple[TurnOutcome, ...]:
        return tuple(self._turns)

    @property
    def fork(self) -> AudioFork | None:
        """The audio fork of this session (``None`` when ``EP_FORK_ENABLED`` is off)."""
        return self._fork

    @property
    def protocol(self) -> FourThreeTwoSession | None:
        """The 4/3/2 session driven by this loop (``None`` for a normal tutor)."""
        return self._protocol

    @property
    def policy(self) -> TurnDecider:
        """The end-of-turn policy in force (the protocol's during a 4/3/2)."""
        return self._policy

    async def run(self) -> PipelineResult:
        """Consume the room until the transport closes; always ends the session."""
        await self._begin_protocol()
        pump = asyncio.create_task(self._pump(), name=f"voice-pump-{self.session_id}")
        self._pump_task = pump
        try:
            while True:
                frame = await self._frames.get()
                if frame is None:
                    break
                await self._ingest(frame)
                await self._advance_protocol()
                if self._settings.max_turns and self._turn_index >= self._settings.max_turns:
                    logger.info(
                        "stopping after %s turns (EP_MAX_TURNS)", self._turn_index
                    )
                    break
        finally:
            pump.cancel()
            try:
                await pump
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001 - a dead microphone still ends the session
                logger.warning("the microphone reader failed", exc_info=True)
            self._pump_task = None
            await self.close()
        return PipelineResult(
            session_id=self.session_id,
            turns=tuple(self._turns),
            closed=self._closed,
            end_state=dict(self._end_state),
        )

    async def interrupt(self) -> int:
        """Barge-in: drop the buffered TTS and flush the transport."""
        if not self._output.speaking:
            return 0
        dropped = await self._output.interrupt()
        self._barge_in = True
        logger.info("barge-in: %d chunks dropped, transport flushed", dropped)
        return dropped

    async def close(self) -> Mapping[str, Any]:
        """End the session exactly once and release every adapter."""
        if self._closed:
            return self._end_state
        self._closed = True
        if self._fork is not None:
            # The last turn's audio must land before ``session.ended``: the insights
            # worker consumes that event and expects a complete session.
            try:
                await self._fork.drain()
            except Exception:  # noqa: BLE001 - a lost upload never blocks the end
                logger.warning("the audio fork could not drain", exc_info=True)
            logger.info("audio fork: %s", self._fork.stats.as_dict())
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
            ("output", self._output.aclose()),
            ("stt", self._stt.aclose()),
            ("tts", self._tts.aclose()),
            ("backend", self._backend.aclose()),
            ("transport", self._transport.close()),
        ):
            try:
                await closer
            except Exception:  # noqa: BLE001 - teardown must not mask the first error
                logger.warning("error closing %s", name, exc_info=True)
        return self._end_state

    # -- 4/3/2 driver (T5.3) -------------------------------------------------
    async def _begin_protocol(self) -> None:
        """Start the protocol before the first frame (round 1 + its spoken cue).

        The 4/3/2 needs the learner's topic plan before round 1.  When that plan
        has not reached the worker yet the session keeps running the standard
        tutor instead of failing a learner who is already in the room: the plan
        transport is the remaining deployment item of ``.work/roadmap/T5.3.md``.
        """
        protocol = self._protocol
        if protocol is None:
            return
        try:
            await protocol.begin(now=self._clock())
        except FlowError as error:
            logger.warning(
                "4/3/2 session %s cannot start yet (%s); the standard tutor answers until "
                "the setup reaches the worker",
                self.session_id,
                error,
            )
            return
        except Exception:  # noqa: BLE001 - a broken protocol must not fail the room
            logger.warning("the 4/3/2 protocol failed to start", exc_info=True)
            return
        self._protocol_running = True
        logger.info("4/3/2 session %s: protocol started", self.session_id)

    async def _advance_protocol(self) -> None:
        """Tick the protocol and close the delivery when its round timer ends.

        The loop calls this once per microphone frame (20 ms of wall time in the
        room), which is the granularity of the time signals.  The turn policy
        decides the end-of-turn: ``protocol.turn_policy`` never closes it while a
        delivery is open, so only ``end_round`` can, exactly when the timer of the
        protocol says the round is over.
        """
        protocol = self._protocol
        if protocol is None or not self._protocol_running:
            return
        now = self._clock()
        try:
            await protocol.on_tick(now=now)
            if self._round_is_over(protocol, now):
                await protocol.end_round(now=now)
        except FlowError as error:
            logger.warning("4/3/2 session %s skipped a step: %s", self.session_id, error)
        except Exception:  # noqa: BLE001 - never let the protocol kill the room
            logger.warning("the 4/3/2 protocol failed to advance", exc_info=True)

    @staticmethod
    def _round_is_over(protocol: FourThreeTwoSession, now: float) -> bool:
        """True when the current delivery reached the round length of the protocol."""
        if not protocol.flow.speaking:
            return False
        timer = protocol.flow.timer(now)
        return timer is not None and timer.remaining_s <= 0

    # -- microphone pump -----------------------------------------------------
    async def _pump(self) -> None:
        """Queue the microphone frames and detect barge-in while the tutor speaks.

        The reader has to be a separate task: the pipeline is *awaiting* the TTS
        while the learner interrupts, so nothing else would consume the
        microphone.
        """
        try:
            async for frame in self._transport.frames():
                await self._frames.put(frame)
                if self._output.speaking:
                    probability = await self._barge_in_vad.speech_probability(frame)
                    if probability >= self._settings.vad_threshold:
                        await self.interrupt()
        finally:
            await self._frames.put(None)

    # -- per-frame state machine --------------------------------------------
    async def _ingest(self, frame: AudioFrame) -> None:
        decision = await self._gate.process(frame)
        if self._detector is not None:
            self._detector.push_audio(frame, is_speech=decision.speech)

        if decision.forwarding:
            if not self._turn_open:
                self._turn_open = True
                self._turn_ms = 0.0
                self._silence_ms = 0.0
                await self._stt.start()
            for buffered in decision.frames:
                await self._stt.push(buffered)
                if self._fork is not None:
                    self._fork.push(buffered)
            self._silence_ms = 0.0
            self._turn_ms += sum(item.duration_ms for item in decision.frames)
            return

        if not self._turn_open:
            return
        self._silence_ms += frame.duration_ms
        self._turn_ms += frame.duration_ms
        if self._silence_ms < self._settings.endpoint_min_silence_ms:
            return
        score = await self._semantic_score()
        verdict = self._policy.decide(
            silence_ms=self._silence_ms,
            semantic_score=score,
            turn_ms=self._turn_ms,
            heard_speech=True,
        )
        if verdict.ended:
            await self._finish_turn(verdict.reason)

    async def _semantic_score(self) -> float | None:
        if self._detector is None:
            return None
        try:
            return await self._detector.turn_complete(
                transcript="", silence_ms=self._silence_ms
            )
        except Exception:  # noqa: BLE001 - the detector is advisory, never fatal
            logger.warning("end-of-turn detector failed; falling back to silence", exc_info=True)
            return None

    # -- one turn ------------------------------------------------------------
    async def _finish_turn(self, reason: str) -> None:
        stopwatch = Stopwatch(self._clock)
        try:
            transcript = (await self._stt.finalize() or "").strip()
        except Exception:  # noqa: BLE001 - a dead STT must not kill the session
            logger.warning("STT finalize failed", exc_info=True)
            transcript = ""
        stt_ms = stopwatch.mark()
        stt_audio_ms = self._stt.audio_ms
        barge_in = self._barge_in
        silence_ms = self._silence_ms
        turn_ms = self._turn_ms
        self._reset_turn()

        if not transcript:
            # Silence or noise: never spend an LLM call on it and never invent a turn.
            logger.info("turn without transcript discarded (%.0f ms of audio)", turn_ms)
            if self._fork is not None:
                self._fork.discard()
            return

        turn_index = self._turn_index
        if self._fork is not None:
            # Cut before the LLM/TTS: the upload of the turn overlaps the answer.
            self._fork.cut(turn_index=turn_index)
        self._context.verify_prefix()
        started = self._clock()
        first_delta_ms: list[float | None] = [None]

        async def timed_deltas() -> AsyncIterator[str]:
            async for delta in self._llm.stream(
                self._context.turn_messages(transcript, self._history),
                session_id=self.session_id,
            ):
                if first_delta_ms[0] is None and delta.strip():
                    first_delta_ms[0] = (self._clock() - started) * 1000.0
                yield delta

        expired = False
        spoken: OutputStats | None = None
        try:
            spoken = await self._output.speak(timed_deltas())
        except SessionEnded:
            raise
        except Exception:  # noqa: BLE001 - a provider failure ends the turn, not the room
            logger.warning("the answer failed; the turn is dropped", exc_info=True)
            expired = True
        total_ms = (self._clock() - started) * 1000.0

        spans = TurnSpans(
            stt=stt_ms,
            eot=silence_ms,
            llm_ttft=first_delta_ms[0],
            tts_ttfb=spoken.first_chunk_ms if spoken else None,
            total=total_ms,
        )
        answer = spoken.text if spoken else ""
        interrupted = bool(spoken.interrupted) if spoken else False
        usage = tuple(
            record
            for record in (
                stt_usage(
                    profile=self._context.profile.stt.profile,
                    provider=self._context.profile.stt.provider,
                    model=self._context.profile.stt.model,
                    audio_ms=stt_audio_ms,
                    latency_ms=int(stt_ms),
                ),
                tts_usage(
                    profile=self._context.profile.tts.profile,
                    provider=self._context.profile.tts.provider,
                    model=self._context.profile.tts.model,
                    characters=spoken.characters if spoken else 0,
                    latency_ms=int(spoken.first_chunk_ms)
                    if spoken and spoken.first_chunk_ms is not None
                    else None,
                ),
            )
            if record is not None
        )

        recorded = await self._record(
            turn_index=turn_index,
            transcript=transcript,
            answer=answer,
            spans=spans,
            usage=usage,
            barge_in=barge_in or interrupted,
            turn_ms=turn_ms,
            answer_ms=int(spoken.audio_ms) if spoken else 0,
        )
        if answer:
            self._history.extend(
                [Message("user", transcript), Message("assistant", answer)]
            )
        else:
            self._history.append(Message("user", transcript))
        self._turn_index += 1
        # A barge-in belongs to the turn that was interrupted, never to the next.
        self._barge_in = False
        self._turns.append(
            TurnOutcome(
                turn_index=turn_index,
                transcript=transcript,
                answer=answer,
                recorded=recorded,
                barge_in=barge_in or interrupted,
                spans=spans,
                usage=usage,
                stt_audio_ms=stt_audio_ms,
                tts_characters=spoken.characters if spoken else 0,
                tts_audio_ms=spoken.audio_ms if spoken else 0.0,
                end_reason="provider_error" if expired else reason,
            )
        )
        logger.info(
            "turn %d done: stt=%.0fms eot=%.0fms llm_ttft=%s tts_ttfb=%s total=%.0fms",
            turn_index,
            stt_ms,
            silence_ms,
            f"{spans.llm_ttft:.0f}" if spans.llm_ttft is not None else "?",
            f"{spans.tts_ttfb:.0f}" if spans.tts_ttfb is not None else "?",
            total_ms,
        )

    def _reset_turn(self) -> None:
        self._gate.close_turn()
        self._turn_open = False
        self._silence_ms = 0.0
        self._turn_ms = 0.0
        self._barge_in = False

    async def _record(
        self,
        *,
        turn_index: int,
        transcript: str,
        answer: str,
        spans: TurnSpans,
        usage: Sequence[UsageRecord],
        barge_in: bool,
        turn_ms: float,
        answer_ms: int,
    ) -> bool:
        """Persist the turn; a backend failure must never break the conversation."""
        try:
            await self._backend.post_turns(
                self.session_id,
                [
                    {
                        "turn_index": turn_index,
                        "speaker": LEARNER,
                        "text": transcript,
                        "duration_ms": int(turn_ms),
                        "barge_in": barge_in,
                        "timings": {
                            "stt": spans.stt,
                            "eot": spans.eot,
                            "llm_ttft": spans.llm_ttft,
                            "tts_ttfb": spans.tts_ttfb,
                        },
                    },
                    {
                        "turn_index": turn_index,
                        "speaker": TUTOR,
                        "text": answer,
                        "duration_ms": answer_ms,
                    },
                ],
            )
            if usage:
                await self._backend.post_usage(
                    session_id=self.session_id,
                    mode=self._context.mode,
                    records=usage,
                    spans=spans,
                    turn_index=turn_index,
                )
            return True
        except SessionEnded:
            logger.info("session %s ended while recording turn %s", self.session_id, turn_index)
            return False
        except BackendError as error:
            logger.warning("turn %s not recorded: %s", turn_index, error)
            return False


__all__ = [
    "LEARNER",
    "TUTOR",
    "ModeACascadePipeline",
    "PipelineResult",
    "TurnDecider",
    "TurnOutcome",
]

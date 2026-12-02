"""Run the modified 4/3/2 on the existing voice pipeline (ROADMAP T5.3, §3.4).

The state machine of :mod:`voice_engine.flows.four_three_two` owns the pedagogy;
this module is the glue that connects it to the pieces the worker already has:

* the **T4.2 audio fork** — one recorded turn per delivery, so the backend's
  verbatim worker computes the per-round metrics of §7 T5.3 from the same WAV and
  the same definitions it already uses for every conversation;
* the **tutor's voice** (a thin adapter over ``SpeechOutput``/TTS behind
  :class:`TutorVoice`) and the **LiveKit data channel**
  (``Transport.publish_data`` behind :class:`CueSink`) —
  the timeout signals and the round state reach the browser without a polling
  route, and the silence rule is enforced here too: every word the tutor says
  while the learner is delivering is a time signal (``kind="time_signal"``);
* the **backend** — ``POST /internal/sessions/{id}/end`` is the call that publishes
  ``session.ended`` with ``kind = four_three_two`` (§3.4 step 7, §3.7), which is
  what makes the T3.5 synthesizer create the follow-up cards/activities.  The
  flow never duplicates that work: the activities are T3.5/T7.1's rows.

The protocol runs in the room through a Pipecat Flows graph
(:mod:`voice_engine.flows.pipecat_flows`); this runtime is what the graph's
handlers call.  It is transport-independent so the whole protocol can be driven
offline with a fake clock, a fake fork and a fake tutor — which is what the
offline suite does.

Round metrics and the backend
-----------------------------
``RoundVerbatim`` is the seam that feeds the word timestamps of a finished
delivery.  The backend already computes and stores them (``ep.utterances``,
``words_json``); the production adapter that reads them back into the worker is
the missing wiring, documented in ``.work/roadmap/T5.3.md``: until it exists the
runtime marks the round ``verbatim_pending`` and the screen shows the row as
"aguardando verbatim" instead of a fabricated number.  The formulas themselves
live in :mod:`voice_engine.flows.fluency_metrics` and are tested against the
canonical table cases of T4.2.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from voice_engine.config import Settings
from voice_engine.context import SessionContext
from voice_engine.errors import BackendError
from voice_engine.flows.corrections import Correction, CorrectionsProvider
from voice_engine.flows.engine import (
    FlowEngineDecision,
    FlowEngineSettings,
    plan_flow_engine,
)
from voice_engine.flows.fluency_metrics import TimedWord
from voice_engine.flows.four_three_two import (
    KIND,
    FlowCue,
    FlowError,
    FlowSettings,
    FourThreeTwoFlow,
    Phase,
    ProtocolMode,
)
from voice_engine.turn import TurnDecision, TurnPolicy

logger = logging.getLogger(__name__)

#: LiveKit data topic of the protocol (subtitle/evidence use their own topics, §3.4).
ROUND_TOPIC = "ep.432"

@runtime_checkable
class CueSink(Protocol):
    """The room data channel (real: ``Transport.publish_data``)."""

    async def publish_data(self, topic: str, payload: Mapping[str, Any]) -> None: ...


@runtime_checkable
class TutorVoice(Protocol):
    """The tutor's speech (the image adapts ``SpeechOutput``/TTS to ``say``)."""

    async def say(self, text: str, *, kind: str = "") -> None: ...


@runtime_checkable
class ForkCutter(Protocol):
    """The slice of the T4.2 fork the protocol needs (one cut per delivery)."""

    def cut(self, *, turn_index: int) -> Any | None: ...


@dataclass(frozen=True, slots=True)
class RoundTranscript:
    """The literal transcript of one delivery: the evidence of its metrics."""

    words: tuple[TimedWord, ...] = ()
    text: str = ""

    @property
    def empty(self) -> bool:
        return not self.words and not self.text.strip()


@dataclass(frozen=True, slots=True)
class ProtocolPlan:
    """The setup of one 4/3/2 session: topic, three angles and 3–5 chunks.

    The learner declares it before the first delivery (§3.4 step 2); the worker
    receives it as one value so :meth:`FourThreeTwoSession.plan` can be called by
    :func:`voice_engine.app.build_pipeline` without five loose arguments.
    """

    topic: str
    angles: tuple[str, ...]
    chunks: tuple[str, ...]

    def apply(self, session: FourThreeTwoSession) -> None:
        """Declare the plan on a session (the flow validates it)."""
        session.plan(topic=self.topic, angles=self.angles, chunks=self.chunks)


@runtime_checkable
class RoundVerbatim(Protocol):
    """Fetch the verbatim of the recorded delivery (backend's word timestamps).

    ``turn_index`` is the turn the fork cut for the round.  Returning ``None``
    means "the verbatim is not available yet": the runtime moves on and the round
    is shown as pending, never with invented numbers.
    """

    async def fetch(self, *, turn_index: int, session_id: str) -> RoundTranscript | None: ...


class RoundTurnPolicy:
    """The pipeline's end-of-turn policy while a 4/3/2 delivery is open.

    A delivery is one long turn: the learner may stop to think for more than the
    hard endpoint, and the turn must **not** close on silence — the round timer
    (and only it) closes it.  Outside the rounds this class is exactly the policy
    of T3.3, so ordinary conversation is untouched.
    """

    def __init__(self, policy: TurnPolicy, flow: FourThreeTwoFlow) -> None:
        self._policy = policy
        self._flow = flow

    @property
    def policy(self) -> TurnPolicy:
        return self._policy

    def decide(
        self,
        *,
        silence_ms: float,
        semantic_score: float | None = None,
        turn_ms: float = 0.0,
        heard_speech: bool = True,
    ) -> TurnDecision:
        """Never end a turn on silence while the flow is speaking."""
        if self._flow.speaking:
            return TurnDecision(False, "protocol_round")
        return self._policy.decide(
            silence_ms=silence_ms,
            semantic_score=semantic_score,
            turn_ms=turn_ms,
            heard_speech=heard_speech,
        )


def _corrections_text(corrections: Sequence[Correction]) -> str:
    """The spoken feedback: the self-repair prompts only, one per correction."""
    if not corrections:
        return (
            "No self-repair prompts this time: the round-1 transcript was not available. "
            "Round 2 starts now."
        )
    prompts = " ".join(correction.question for correction in corrections)
    return f"Round 1 is over. {prompts} Round 2 starts now."


class FourThreeTwoSession:
    """One 4/3/2 session: the state machine joined to fork, tutor and backend."""

    def __init__(
        self,
        *,
        context: SessionContext,
        backend: Any,
        flow: FourThreeTwoFlow | None = None,
        fork: ForkCutter | None = None,
        verbatim: RoundVerbatim | None = None,
        tutor: TutorVoice | None = None,
        cues: CueSink | None = None,
        corrections: CorrectionsProvider | None = None,
        settings: Settings | None = None,
        engine_settings: FlowEngineSettings | None = None,
        flow_settings: FlowSettings | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if context.kind != KIND:
            raise FlowError(
                f"session {context.session_id} has kind {context.kind!r}; "
                f"the 4/3/2 needs {KIND!r}"
            )
        self._context = context
        self._backend = backend
        self._clock = clock
        self._flow = flow or FourThreeTwoFlow(
            mode=ProtocolMode.FULL,
            clock=clock,
            settings=flow_settings,
        )
        self._fork = fork
        self._verbatim = verbatim
        self._tutor = tutor
        self._cues = cues
        self._corrections = corrections
        self._settings = settings
        self._engine_settings = engine_settings or FlowEngineSettings.from_env()
        self._turn_index = 0
        self._decision: FlowEngineDecision | None = None
        self._end_state: Mapping[str, Any] = {}
        self._ended = False

    # -- introspection -------------------------------------------------------
    @property
    def context(self) -> SessionContext:
        return self._context

    @property
    def flow(self) -> FourThreeTwoFlow:
        return self._flow

    @property
    def fork(self) -> ForkCutter | None:
        """The T4.2 fork the protocol cuts (one recorded turn per delivery)."""
        return self._fork

    @property
    def turn_index(self) -> int:
        """The next recorded turn index (one delivery = one fork cut)."""
        return self._turn_index

    @property
    def end_state(self) -> Mapping[str, Any]:
        return dict(self._end_state)

    @property
    def turn_policy(self) -> RoundTurnPolicy:
        """The policy the Mode A pipeline must use for this session."""
        policy = TurnPolicy()
        if self._settings is not None:
            policy = TurnPolicy(
                min_silence_ms=self._settings.endpoint_min_silence_ms,
                hesitation_ms=self._settings.hesitation_ms,
                hard_endpoint_ms=self._settings.hard_endpoint_ms,
                semantic_threshold=self._settings.semantic_turn_threshold,
                max_turn_ms=self._settings.max_turn_ms,
            )
        return RoundTurnPolicy(policy, self._flow)

    def engine_decision(self) -> FlowEngineDecision:
        """Which engine runs the session (and the reason of a degraded engine)."""
        if self._decision is None:
            if self._settings is None:
                raise FlowError("the engine needs the worker Settings to decide the fallback")
            self._decision = plan_flow_engine(
                self._context,
                settings=self._settings,
                flow_settings=self._engine_settings,
            )
        return self._decision

    # -- plan ----------------------------------------------------------------
    def plan(self, *, topic: str, angles: Sequence[str], chunks: Sequence[str]) -> None:
        """Declare the topic, its three angles and the 3–5 chunks (steps 1 of the YAML)."""
        self._flow.choose_topic(topic, angles=angles)
        self._flow.plan_chunks(chunks)

    # -- protocol steps ------------------------------------------------------
    async def begin(self, now: float | None = None) -> Mapping[str, Any]:
        """Start round 1 and announce it (the only tutor speech before a delivery)."""
        decision = self.engine_decision()
        cue = self._flow.start(now)
        logger.info(
            "4/3/2 session %s: engine=%s mode=%s topic=%s",
            self._context.session_id,
            decision.engine.value,
            self._flow.mode.value,
            self._flow.topic.topic if self._flow.topic else "-",
        )
        await self._cue(cue)
        return self._state_payload()

    async def on_tick(self, now: float | None = None) -> tuple[Mapping[str, Any], ...]:
        """Emit the time signals that are due (the only speech during a delivery)."""
        cues = self._flow.tick(now)
        payloads: list[Mapping[str, Any]] = []
        for cue in cues:
            await self._cue(cue)
            payloads.append(cue.as_payload())
        return tuple(payloads)

    async def end_round(
        self,
        *,
        transcript: RoundTranscript | None = None,
        now: float | None = None,
        duration_ms: float | None = None,
    ) -> Mapping[str, Any]:
        """Close the current delivery: cut the fork turn, read the verbatim, advance.

        ``transcript`` lets the caller inject the evidence it already has; when it
        is omitted the configured :class:`RoundVerbatim` is asked for the turn the
        fork just cut.
        """
        if not self._flow.speaking:
            raise FlowError(f"no delivery is open (phase {self._flow.phase.value})")
        turn_index = self._turn_index
        self._turn_index += 1
        if self._fork is not None:
            self._fork.cut(turn_index=turn_index)
        evidence = transcript
        if evidence is None and self._verbatim is not None:
            try:
                evidence = await self._verbatim.fetch(
                    turn_index=turn_index, session_id=self._context.session_id
                )
            except Exception:  # noqa: BLE001 - a missing verbatim never stops the protocol
                logger.warning("the verbatim of round %s failed", turn_index, exc_info=True)
                evidence = None
        words = evidence.words if evidence is not None else ()
        text = evidence.text if evidence is not None else ""
        outcome = self._flow.end_round(
            turn_index=turn_index,
            words=words,
            transcript=text,
            duration_ms=duration_ms,
            now=now,
        )
        await self._publish(
            "round",
            {
                "round": outcome.result.round,
                "metrics": outcome.result.metrics.as_payload(),
                "verbatim_pending": evidence is None or evidence.empty,
                "turn_index": turn_index,
            },
        )
        if self._flow.phase is Phase.CORRECTIONS:
            await self._feedback(text)
            for cue in outcome.cues:
                await self._cue(cue)
        elif self._flow.phase is Phase.SELF_ASSESSMENT:
            for cue in outcome.cues:
                await self._cue(cue)
        else:
            # Round 2 closes and round 3 starts in the same step (no feedback there).
            for cue in outcome.cues:
                await self._cue(cue)
        return self._state_payload()

    async def submit_self_assessment(self, scores: Mapping[str, int]) -> Mapping[str, Any]:
        """Record the rubric; the caller then calls :meth:`finish`."""
        assessment = self._flow.submit_self_assessment(scores)
        await self._publish("self_assessment", assessment.as_payload())
        return self._state_payload()

    async def finish(self) -> Mapping[str, Any]:
        """Publish the summary, drain the fork and end the session (``session.ended``).

        ``POST /internal/sessions/{id}/end`` is the backend call that emits
        ``session.ended`` with ``kind = four_three_two``; the insights worker of
        T3.5 consumes it and creates the follow-up activities.  A backend failure is
        recorded, never raised: the learner's session is already over.
        """
        if self._flow.phase is not Phase.DONE:
            raise FlowError(f"the protocol is not finished (phase {self._flow.phase.value})")
        decision = self.engine_decision()
        summary = self._flow.summary(engine=decision.engine.value, engine_reason=decision.reason)
        payload = summary.as_payload()
        await self._publish("summary", payload)
        await self._drain_fork()
        if not self._ended:
            self._ended = True
            try:
                self._end_state = dict(await self._backend.end_session(self._context.session_id))
            except BackendError as error:
                logger.warning("could not end session %s: %s", self._context.session_id, error)
                self._end_state = {"error": str(error)}
        await self._publish(
            "ended",
            {
                "kind": KIND,
                "session_id": self._context.session_id,
                "turns": self._turn_index,
                "end_state": dict(self._end_state),
            },
        )
        logger.info(
            "4/3/2 session %s finished: %d round(s), end=%s",
            self._context.session_id,
            len(self._flow.rounds),
            self._end_state,
        )
        return payload

    # -- internals -----------------------------------------------------------
    async def _feedback(self, verbatim: str) -> None:
        """Pick and speak the 2–3 corrections of round 1 (never blocks the flow)."""
        corrections: tuple[Correction, ...] = ()
        if self._corrections is not None and verbatim.strip():
            try:
                corrections = await self._corrections.pick(
                    verbatim=verbatim, session_id=self._context.session_id
                )
            except Exception:  # noqa: BLE001 - feedback is optional, the protocol is not
                logger.warning("the 4/3/2 corrections failed", exc_info=True)
                corrections = ()
        accepted = self._flow.set_corrections(corrections, verbatim=verbatim or None)
        await self._publish(
            "corrections",
            {
                "corrections": [correction.as_payload() for correction in accepted],
                "skipped": not accepted,
            },
        )
        if self._tutor is not None:
            try:
                await self._tutor.say(_corrections_text(accepted), kind="corrections")
            except Exception:  # noqa: BLE001 - a dead TTS never stops the protocol
                logger.warning("could not speak the 4/3/2 corrections", exc_info=True)
        cue = self._flow.resume()
        await self._cue(cue)

    async def _cue(self, cue: FlowCue) -> None:
        await self._publish("cue", cue.as_payload())
        if self._tutor is None or not cue.spoken_by_tutor:
            return
        try:
            await self._tutor.say(cue.text, kind=cue.kind.value)
        except Exception:  # noqa: BLE001 - a dead TTS never stops the protocol
            logger.warning("could not speak the %s cue", cue.kind.value, exc_info=True)

    async def _publish(self, event: str, payload: Mapping[str, Any]) -> None:
        if self._cues is None:
            return
        message = {
            "event": event,
            "session_id": self._context.session_id,
            "kind": KIND,
            **dict(payload),
        }
        try:
            await self._cues.publish_data(ROUND_TOPIC, message)
        except Exception:  # noqa: BLE001 - the room data channel is best-effort
            logger.warning("could not publish the 4/3/2 %s cue", event, exc_info=True)

    def _state_payload(self) -> dict[str, Any]:
        payload = self._flow.as_payload()
        payload["session_id"] = self._context.session_id
        payload["engine"] = self.engine_decision().engine.value
        payload["engine_reason"] = self.engine_decision().reason
        payload["turn_index"] = self._turn_index
        return payload

    async def _drain_fork(self) -> None:
        drain = getattr(self._fork, "drain", None)
        if drain is None:
            return
        try:
            await drain()
        except Exception:  # noqa: BLE001 - a lost upload never blocks the end
            logger.warning("the audio fork could not drain", exc_info=True)


__all__ = [
    "ROUND_TOPIC",
    "CueSink",
    "ForkCutter",
    "FourThreeTwoSession",
    "ProtocolPlan",
    "RoundTranscript",
    "RoundTurnPolicy",
    "RoundVerbatim",
    "TutorVoice",
]

"""The modified 4/3/2 protocol as a pure state machine (ROADMAP T5.3).

Canonical source: ``content/protocols/four_three_two.yaml`` (T0.4, read-only).
The protocol is: pick a topic of the learner's professional domain and declare
**three angles** (A → B → C, ``interleaving``) → rehearse **3–5 chunks** out loud →
**4 minutes** speaking → feedback with **2–3 corrections** taken from the verbatim
of round 1 → **3 minutes** → **2 minutes** → self-assessment with the four-criterion
rubric.  The ``short`` variant is the 3/2/1 of short days.

Why a pure state machine
------------------------
Pipecat is an optional extra of this image and is not installed in the offline
suite; more importantly, the rules that decide *when the tutor may speak* are
pedagogical rules, not transport rules, and must be testable without a room.  So
this module owns the phases, the clock, the time signals, the correction budget
and the per-round metrics, and two adapters drive it:

* :mod:`voice_engine.flows.runtime` — the runtime that feeds it the recorded
  turns of the T4.2 fork and the tutor's voice/cues;
* :mod:`voice_engine.flows.pipecat_flows` — the declarative Pipecat Flows graph
  (lazy optional import).

The silence rule
----------------
During a delivery the tutor stays silent: :attr:`FourThreeTwoFlow.tutor_can_speak`
is ``False`` and every cue produced by :meth:`FourThreeTwoFlow.tick` is a **time
signal** (or the end-of-round announcement).  Feedback, corrections and the
self-assessment prompt only happen between rounds.  The runtime enforces the same
rule on its ``TutorVoice`` calls, and the suite asserts it.

Per-round metrics
-----------------
Each delivery is one recorded turn of the T4.2 fork; its verbatim gives the word
timestamps and :func:`voice_engine.flows.fluency_metrics.compute_round_metrics`
applies the canonical definitions (wpm, MLR, fillers/100, long pauses).  The
denominator is the round length of the protocol, so 4 → 3 → 2 compares content
under the same task with decreasing time.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from voice_engine.config import repo_root
from voice_engine.flows.corrections import (
    CORRECTION_MAX,
    CORRECTION_TARGET,
    Correction,
    select_corrections,
)
from voice_engine.flows.fluency_metrics import (
    LONG_PAUSE_MS,
    RUN_BREAK_MS,
    RoundMetrics,
    TimedWord,
    compute_round_metrics,
)

logger = logging.getLogger(__name__)

#: ``ep.voice_sessions.kind`` of the protocol (already allowed by the schema, §3.5).
KIND = "four_three_two"

#: Relative path of the canonical protocol data (read-only, §3.2/T0.4).
PROTOCOL_PATH = Path("content") / "protocols" / "four_three_two.yaml"

#: The times of the time signal, in seconds remaining (proposal for flags.yaml).
SIGNAL_SECONDS: tuple[float, ...] = (60.0, 30.0, 10.0)

#: Mirror of the canonical YAML, used only when the file is not in the image.
ROUND_SECONDS: Mapping[str, tuple[float, float, float]] = {
    "full": (240.0, 180.0, 120.0),
    "short": (180.0, 120.0, 60.0),
}

#: Mirror of ``pre_chunks.min``/``pre_chunks.max``.
CHUNKS_MIN = 3
CHUNKS_MAX = 5

#: The four rubric criteria of ``self_assessment.criteria`` (order matters).
SELF_ASSESSMENT_CRITERIA: tuple[str, ...] = (
    "pauses_mid_clause",
    "speech_rate",
    "repair_fillers",
    "target_chunks",
)

#: The learner scores every criterion on this scale (canonical 1–4).
SCALE_MIN = 1
SCALE_MAX = 4

#: Worker knob: comma-separated remaining seconds at which the tutor signals time.
SIGNALS_ENV = "EP_FOUR_THREE_TWO_SIGNALS"

#: Worker knob: max corrections between rounds (canonical default 3).
CORRECTIONS_ENV = "EP_FOUR_THREE_TWO_CORRECTIONS"


class FlowError(ValueError):
    """The protocol cannot advance (wrong phase, invalid topic, missing data)."""


class ProtocolMode(StrEnum):
    """The two variants of the protocol (``modes`` of the canonical YAML)."""

    FULL = "full"
    SHORT = "short"

    @property
    def label_pt(self) -> str:
        return "Rodada completa 4/3/2" if self is ProtocolMode.FULL else "Modo curto 3/2/1"


class Phase(StrEnum):
    """Where the protocol is (the UI and the tutor policy read this)."""

    TOPIC = "topic"
    CHUNKS = "chunks"
    SPEAKING = "speaking"
    CORRECTIONS = "corrections"
    SELF_ASSESSMENT = "self_assessment"
    DONE = "done"


class CueKind(StrEnum):
    """What the tutor/UI must say or show at a transition."""

    ROUND_START = "round_start"
    TIME_SIGNAL = "time_signal"
    ROUND_OVER = "round_over"
    CORRECTIONS = "corrections"
    SELF_ASSESSMENT = "self_assessment"
    DONE = "done"


@dataclass(frozen=True, slots=True)
class RoundSpec:
    """One delivery of the protocol (canonical ``modes.*.rounds``)."""

    round: int
    seconds: float
    listener_pt: str = ""
    focus_pt: str = ""

    @property
    def minutes(self) -> float:
        return self.seconds / 60.0


@dataclass(frozen=True, slots=True)
class ProtocolData:
    """The canonical values the protocol needs, read from the YAML (read-only)."""

    modes: Mapping[str, tuple[RoundSpec, ...]]
    chunks_min: int = CHUNKS_MIN
    chunks_max: int = CHUNKS_MAX
    corrections_min: int = CORRECTION_TARGET
    corrections_max: int = CORRECTION_MAX
    criteria: tuple[str, ...] = SELF_ASSESSMENT_CRITERIA
    scale_min: int = SCALE_MIN
    scale_max: int = SCALE_MAX

    def rounds(self, mode: ProtocolMode) -> tuple[RoundSpec, ...]:
        try:
            return tuple(self.modes[mode.value])
        except KeyError as error:  # pragma: no cover - the loader validates it
            raise FlowError(f"the protocol has no {mode.value!r} mode") from error


def _default_protocol() -> ProtocolData:
    """The in-code mirror of the canonical YAML (used when the file is absent)."""
    modes = {
        mode: tuple(
            RoundSpec(round=index + 1, seconds=seconds)
            for index, seconds in enumerate(values)
        )
        for mode, values in ROUND_SECONDS.items()
    }
    return ProtocolData(modes=modes)


def _positive_float(value: Any, *, field_name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as error:
        raise FlowError(f"{field_name} must be a number, got {value!r}") from error
    if number <= 0:
        raise FlowError(f"{field_name} must be positive, got {number}")
    return number


def _protocol_from_yaml(data: Mapping[str, Any]) -> ProtocolData:
    """Validate the canonical YAML into :class:`ProtocolData`."""
    raw_modes = data.get("modes")
    if not isinstance(raw_modes, Mapping):
        raise FlowError("content/protocols/four_three_two.yaml has no 'modes' block")
    modes: dict[str, tuple[RoundSpec, ...]] = {}
    for mode_name in ("full", "short"):
        raw_mode = raw_modes.get(mode_name)
        if not isinstance(raw_mode, Mapping):
            raise FlowError(f"the protocol has no {mode_name!r} mode")
        raw_rounds = raw_mode.get("rounds")
        if not isinstance(raw_rounds, list) or len(raw_rounds) != 3:
            raise FlowError(f"mode {mode_name!r} must have exactly three rounds")
        rounds: list[RoundSpec] = []
        for raw_round in raw_rounds:
            if not isinstance(raw_round, Mapping):
                raise FlowError(f"mode {mode_name!r} has a malformed round")
            rounds.append(
                RoundSpec(
                    round=int(raw_round.get("round", len(rounds) + 1)),
                    seconds=_positive_float(
                        raw_round.get("seconds"), field_name=f"{mode_name}.round.seconds"
                    ),
                    listener_pt=str(raw_round.get("listener_pt", "")),
                    focus_pt=str(raw_round.get("focus_pt", "")),
                )
            )
        modes[mode_name] = tuple(rounds)
    if modes["full"][0].seconds <= modes["short"][0].seconds:
        raise FlowError("the full variant must be longer than the short one")
    pre_chunks = data.get("pre_chunks") or {}
    corrections = data.get("corrections") or {}
    assessment = data.get("self_assessment") or {}
    raw_criteria = assessment.get("criteria") or []
    criteria: list[str] = []
    for item in raw_criteria:
        if isinstance(item, Mapping) and item.get("id"):
            criteria.append(str(item["id"]))
    chunks_min = int(pre_chunks.get("min", CHUNKS_MIN))
    chunks_max = int(pre_chunks.get("max", CHUNKS_MAX))
    if chunks_min > chunks_max:
        raise FlowError("pre_chunks.min cannot be greater than pre_chunks.max")
    if not criteria:
        raise FlowError("the protocol has no self-assessment criteria")
    return ProtocolData(
        modes=modes,
        chunks_min=chunks_min,
        chunks_max=chunks_max,
        corrections_min=int(corrections.get("min", CORRECTION_TARGET)),
        corrections_max=int(corrections.get("max", CORRECTION_MAX)),
        criteria=tuple(criteria),
        scale_min=int(assessment.get("scale_min", SCALE_MIN)),
        scale_max=int(assessment.get("scale_max", SCALE_MAX)),
    )


def load_protocol(path: Path | None = None) -> ProtocolData:
    """Read the canonical protocol YAML, or the in-code mirror when it is absent.

    The voice-engine image may run without ``content/`` mounted; the mirror is
    byte-equivalent for the numbers the protocol needs (the suite asserts it
    against the YAML whenever the checkout is present).
    """
    target = path
    if target is None:
        root = repo_root()
        if root is None:
            return _default_protocol()
        target = root / PROTOCOL_PATH
    if not target.is_file():
        logger.info("content/protocols/four_three_two.yaml not found; using the mirror")
        return _default_protocol()
    try:
        import yaml  # local import: only the loader needs the parser
    except ImportError:  # pragma: no cover - PyYAML is a declared dependency
        logger.warning("PyYAML is not available; using the protocol mirror")
        return _default_protocol()
    data = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    if not isinstance(data, Mapping):
        raise FlowError(f"{target} is not a YAML mapping")
    return _protocol_from_yaml(data)


@dataclass(frozen=True, slots=True)
class TopicPlan:
    """The professional topic and its three declared angles (A/B/C)."""

    topic: str
    angles: tuple[str, ...]

    def angle(self, round_number: int) -> str:
        return self.angles[round_number - 1] if len(self.angles) >= round_number else ""


@dataclass(frozen=True, slots=True)
class FlowCue:
    """One thing the tutor says or the UI shows, with its timing context."""

    kind: CueKind
    round: int = 0
    elapsed_s: float = 0.0
    remaining_s: float = 0.0
    text: str = ""
    spoken_by_tutor: bool = False

    def as_payload(self) -> dict[str, Any]:
        return {
            "cue": self.kind.value,
            "round": self.round,
            "elapsed_s": round(self.elapsed_s, 1),
            "remaining_s": round(self.remaining_s, 1),
            "text": self.text,
        }


@dataclass(frozen=True, slots=True)
class TimerState:
    """The visible timer of one round (the screen renders it as-is)."""

    round: int
    total_s: float
    elapsed_s: float
    remaining_s: float
    overrun_s: float = 0.0
    listener_pt: str = ""
    angle: str = ""

    @property
    def progress(self) -> float:
        """``0.0..1.0``: how much of the round has been spoken."""
        if self.total_s <= 0:
            return 1.0
        return max(0.0, min(self.elapsed_s / self.total_s, 1.0))


@dataclass(frozen=True, slots=True)
class RoundResult:
    """One finished delivery: its audio turn, its verbatim and its metrics."""

    round: int
    seconds: float
    listener_pt: str
    metrics: RoundMetrics
    turn_index: int | None = None
    transcript: str = ""
    angle: str = ""

    def as_payload(self) -> dict[str, Any]:
        return {
            "round": self.round,
            "seconds": self.seconds,
            "listener_pt": self.listener_pt,
            "angle": self.angle,
            "turn_index": self.turn_index,
            **self.metrics.as_payload(),
        }


@dataclass(frozen=True, slots=True)
class RoundOutcome:
    """Result of ``end_round``: the delivery plus the cues of the new phase."""

    result: RoundResult
    cues: tuple[FlowCue, ...] = ()


@dataclass(frozen=True, slots=True)
class SelfAssessment:
    """The learner's rubric scores (1–4 on each canonical criterion)."""

    scores: Mapping[str, int]

    @property
    def mean(self) -> float:
        return sum(self.scores.values()) / len(self.scores) if self.scores else 0.0

    def as_payload(self) -> dict[str, Any]:
        return {"scores": dict(self.scores), "mean": round(self.mean, 2)}


@dataclass(frozen=True, slots=True)
class MetricComparison:
    """One row of the 4 → 3 → 2 comparison (first versus last delivery)."""

    metric: str
    first: float | None
    last: float | None
    delta: float | None
    higher_is_better: bool

    @property
    def improved(self) -> bool | None:
        if self.delta is None:
            return None
        return self.delta > 0 if self.higher_is_better else self.delta < 0

    def as_payload(self) -> dict[str, Any]:
        return {
            "metric": self.metric,
            "first": self.first,
            "last": self.last,
            "delta": self.delta,
            "higher_is_better": self.higher_is_better,
            "improved": self.improved,
        }


@dataclass(frozen=True, slots=True)
class FlowSummary:
    """What the protocol produced: the rounds, the feedback and the rubric."""

    mode: ProtocolMode
    topic: TopicPlan | None = None
    chunks: tuple[str, ...] = ()
    rounds: tuple[RoundResult, ...] = ()
    corrections: tuple[Correction, ...] = ()
    self_assessment: SelfAssessment | None = None
    comparison: tuple[MetricComparison, ...] = ()
    engine: str = ""
    engine_reason: str = ""
    details: Mapping[str, Any] = field(default_factory=dict)

    def as_payload(self) -> dict[str, Any]:
        return {
            "kind": KIND,
            "mode": self.mode.value,
            "topic": self.topic.topic if self.topic else "",
            "angles": list(self.topic.angles) if self.topic else [],
            "chunks": list(self.chunks),
            "rounds": [result.as_payload() for result in self.rounds],
            "corrections": [correction.as_payload() for correction in self.corrections],
            "self_assessment": (
                self.self_assessment.as_payload() if self.self_assessment else None
            ),
            "comparison": [row.as_payload() for row in self.comparison],
            "engine": self.engine,
            "engine_reason": self.engine_reason,
            "details": dict(self.details),
        }


#: Display order and direction of the comparison rows (the screen uses this order).
COMPARISON_METRICS: tuple[tuple[str, bool], ...] = (
    ("wpm", True),
    ("mean_length_run", True),
    ("fillers_per_100_words", False),
    ("long_pause_count", False),
)


def _metric_value(metrics: RoundMetrics, name: str) -> float | None:
    value = getattr(metrics, name, None)
    return float(value) if value is not None else None


def compare_rounds(first: RoundMetrics, last: RoundMetrics) -> tuple[MetricComparison, ...]:
    """The 4 → 3 → 2 comparison: first delivery versus last, metric by metric."""
    rows: list[MetricComparison] = []
    for name, higher_is_better in COMPARISON_METRICS:
        start = _metric_value(first, name)
        end = _metric_value(last, name)
        delta = None if start is None or end is None else round(end - start, 2)
        rows.append(
            MetricComparison(
                metric=name,
                first=start,
                last=end,
                delta=delta,
                higher_is_better=higher_is_better,
            )
        )
    return tuple(rows)


@dataclass(frozen=True, slots=True)
class FlowSettings:
    """The tunables of the flow that are not pedagogical data."""

    signal_seconds: tuple[float, ...] = SIGNAL_SECONDS
    correction_max: int = CORRECTION_MAX

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> FlowSettings:
        source: Mapping[str, str] = os.environ if env is None else env
        signals = SIGNAL_SECONDS
        raw = str(source.get(SIGNALS_ENV, "")).strip()
        if raw:
            try:
                parsed = tuple(
                    float(part) for part in raw.replace(";", ",").split(",") if part.strip()
                )
            except ValueError:
                logger.warning("%s=%r is not a list of seconds", SIGNALS_ENV, raw)
                parsed = ()
            if parsed:
                signals = tuple(sorted((value for value in parsed if value > 0), reverse=True))
        maximum = CORRECTION_MAX
        raw_max = str(source.get(CORRECTIONS_ENV, "")).strip()
        if raw_max:
            try:
                maximum = max(min(int(raw_max), CORRECTION_MAX), 1)
            except ValueError:
                logger.warning("%s=%r is not an integer", CORRECTIONS_ENV, raw_max)
        return cls(signal_seconds=signals, correction_max=maximum)


class FourThreeTwoFlow:
    """The protocol of the modified 4/3/2, independent of transport and providers."""

    def __init__(
        self,
        *,
        mode: ProtocolMode = ProtocolMode.FULL,
        clock: Callable[[], float] = time.monotonic,
        protocol: ProtocolData | None = None,
        settings: FlowSettings | None = None,
        recent_topics: Sequence[str] = (),
    ) -> None:
        self._mode = mode
        self._protocol = protocol or load_protocol()
        self._settings = settings or FlowSettings()
        self._clock = clock
        self._rounds_spec = self._protocol.rounds(mode)
        self._spec_by_round = {spec.round: spec for spec in self._rounds_spec}
        self._recent_topics = tuple(topic.strip().lower() for topic in recent_topics if topic)
        self._phase = Phase.TOPIC
        self._topic: TopicPlan | None = None
        self._chunks: tuple[str, ...] = ()
        self._round_index = 0
        self._round_started_at: float | None = None
        self._rounds: list[RoundResult] = []
        self._corrections: tuple[Correction, ...] = ()
        self._corrections_decided = False
        self._skip_reason = ""
        self._assessment: SelfAssessment | None = None
        self._signals_fired: set[tuple[int, float]] = set()
        self._round_over_fired: set[int] = set()
        self._started_at: float | None = None

    # -- introspection -------------------------------------------------------
    @property
    def mode(self) -> ProtocolMode:
        return self._mode

    @property
    def protocol(self) -> ProtocolData:
        return self._protocol

    @property
    def phase(self) -> Phase:
        return self._phase

    @property
    def topic(self) -> TopicPlan | None:
        return self._topic

    @property
    def chunks(self) -> tuple[str, ...]:
        return self._chunks

    @property
    def rounds(self) -> tuple[RoundResult, ...]:
        return tuple(self._rounds)

    @property
    def corrections(self) -> tuple[Correction, ...]:
        return self._corrections

    @property
    def self_assessment(self) -> SelfAssessment | None:
        return self._assessment

    @property
    def round_index(self) -> int:
        """The current round (1-based), 0 before the first delivery."""
        return self._round_index

    @property
    def round_spec(self) -> RoundSpec | None:
        return self._spec_by_round.get(self._round_index)

    @property
    def speaking(self) -> bool:
        return self._phase is Phase.SPEAKING

    @property
    def tutor_can_speak(self) -> bool:
        """The silence rule: ``False`` while the learner is delivering."""
        return not self.speaking

    @property
    def signals(self) -> tuple[float, ...]:
        return tuple(value for value in self._settings.signal_seconds if value > 0)

    @property
    def correction_budget(self) -> int:
        """The effective cap (never above the canonical 3)."""
        return min(self._settings.correction_max, self._protocol.corrections_max, CORRECTION_MAX)

    # -- setup ---------------------------------------------------------------
    def choose_topic(self, topic: str, *, angles: Sequence[str]) -> TopicPlan:
        """Declare the professional topic and its three angles (A/B/C).

        A topic used in one of the previous sessions is rejected: the protocol
        interleaves the themes instead of repeating the last one.
        """
        if self._phase is not Phase.TOPIC:
            raise FlowError(f"the topic is chosen in the topic phase, not in {self._phase.value}")
        name = " ".join(str(topic or "").split())
        if not name:
            raise FlowError("the topic cannot be empty")
        if name.lower() in self._recent_topics:
            raise FlowError(
                f"topic {name!r} was already used in a previous session; "
                "the protocol interleaves the themes"
            )
        cleaned = tuple(" ".join(str(angle or "").split()) for angle in angles)
        if len(cleaned) != 3 or not all(cleaned):
            raise FlowError("the protocol needs exactly three angles (A, B and C)")
        if len({angle.lower() for angle in cleaned}) != 3:
            raise FlowError("the three angles must be different")
        self._topic = TopicPlan(topic=name, angles=cleaned)
        self._phase = Phase.CHUNKS
        return self._topic

    def plan_chunks(self, chunks: Sequence[str]) -> tuple[str, ...]:
        """Validate and store the 3–5 formulaic chunks of the warm-up."""
        if self._phase is not Phase.CHUNKS:
            raise FlowError(f"the chunks are planned in the chunks phase, not {self._phase.value}")
        cleaned = tuple(" ".join(str(chunk or "").split()) for chunk in chunks)
        cleaned = tuple(chunk for chunk in cleaned if chunk)
        minimum = max(self._protocol.chunks_min, CHUNKS_MIN)
        maximum = min(self._protocol.chunks_max, CHUNKS_MAX)
        if not minimum <= len(cleaned) <= maximum:
            raise FlowError(
                f"the protocol needs {minimum} to {maximum} chunks, got {len(cleaned)}"
            )
        if len({chunk.lower() for chunk in cleaned}) != len(cleaned):
            raise FlowError("the chunks must be different")
        self._chunks = cleaned
        return self._chunks

    def start(self, now: float | None = None) -> FlowCue:
        """Start round 1 (after the topic and the chunks are ready)."""
        if self._phase is not Phase.CHUNKS:
            raise FlowError(f"the protocol starts from the chunks phase, not {self._phase.value}")
        if self._topic is None or not self._chunks:
            raise FlowError("choose the topic and the chunks before starting")
        self._started_at = self._now(now)
        return self._start_round(1, self._started_at)

    # -- timing --------------------------------------------------------------
    def timer(self, now: float | None = None) -> TimerState | None:
        """The visible timer of the current round (``None`` outside speaking)."""
        if not self.speaking:
            return None
        spec = self.round_spec
        if spec is None or self._round_started_at is None:
            return None
        elapsed = max(self._now(now) - self._round_started_at, 0.0)
        remaining = spec.seconds - elapsed
        return TimerState(
            round=spec.round,
            total_s=spec.seconds,
            elapsed_s=elapsed,
            remaining_s=remaining,
            overrun_s=max(-remaining, 0.0),
            listener_pt=spec.listener_pt,
            angle=self._topic.angle(spec.round) if self._topic else "",
        )

    def tick(self, now: float | None = None) -> tuple[FlowCue, ...]:
        """Produce the time signals crossed since the last call (idempotent).

        Only time signals are produced while the learner speaks: the tutor never
        interjects anything else during a delivery.
        """
        timer = self.timer(now)
        if timer is None or not self.speaking:
            return ()
        cues: list[FlowCue] = []
        for threshold in self.signals:
            key = (timer.round, threshold)
            if timer.remaining_s <= threshold and key not in self._signals_fired:
                self._signals_fired.add(key)
                cues.append(
                    FlowCue(
                        kind=CueKind.TIME_SIGNAL,
                        round=timer.round,
                        elapsed_s=timer.elapsed_s,
                        remaining_s=max(timer.remaining_s, 0.0),
                        text=self._signal_text(threshold, timer.round),
                        spoken_by_tutor=True,
                    )
                )
        if timer.remaining_s <= 0 and timer.round not in self._round_over_fired:
            self._round_over_fired.add(timer.round)
            cues.append(
                FlowCue(
                    kind=CueKind.ROUND_OVER,
                    round=timer.round,
                    elapsed_s=timer.elapsed_s,
                    remaining_s=0.0,
                    text=f"Time. Round {timer.round} is over.",
                    spoken_by_tutor=True,
                )
            )
        return tuple(cues)

    # -- the deliveries ------------------------------------------------------
    def end_round(
        self,
        *,
        turn_index: int | None = None,
        words: Sequence[TimedWord] = (),
        transcript: str = "",
        duration_ms: float | None = None,
        now: float | None = None,
    ) -> RoundOutcome:
        """Close the current delivery, compute its metrics and move on.

        Round 1 goes to the corrections phase (the 2–3 feedback prompts); round 2
        starts round 3 directly (no feedback there, by protocol); round 3 opens the
        self-assessment.  The metrics denominator is the round length of the
        protocol unless the caller knows the actual audio duration.
        """
        if not self.speaking:
            raise FlowError(f"there is no delivery to close in phase {self._phase.value}")
        spec = self.round_spec
        if spec is None:  # pragma: no cover - speaking implies a spec
            raise FlowError("the current round has no specification")
        moment = self._now(now)
        measured_ms = (
            float(duration_ms)
            if duration_ms is not None and duration_ms > 0
            else spec.seconds * 1000.0
        )
        metrics = compute_round_metrics(words, duration_ms=measured_ms)
        result = RoundResult(
            round=spec.round,
            seconds=spec.seconds,
            listener_pt=spec.listener_pt,
            metrics=metrics,
            turn_index=turn_index,
            transcript=transcript.strip(),
            angle=self._topic.angle(spec.round) if self._topic else "",
        )
        self._rounds.append(result)
        if spec.round == 1:
            self._phase = Phase.CORRECTIONS
            return RoundOutcome(result=result, cues=(self._corrections_cue(),))
        if spec.round == 2:
            return RoundOutcome(result=result, cues=(self._start_round(3, moment),))
        self._phase = Phase.SELF_ASSESSMENT
        return RoundOutcome(result=result, cues=(self._self_assessment_cue(),))

    def set_corrections(
        self,
        corrections: Sequence[Correction],
        *,
        verbatim: str | None = None,
    ) -> tuple[Correction, ...]:
        """Store the between-rounds feedback, capped at the protocol maximum.

        With ``verbatim`` the quotes are checked against the literal transcript of
        round 1 (the canonical source); a correction that is not in it is dropped.
        """
        if self._phase is not Phase.CORRECTIONS:
            raise FlowError(f"corrections belong between rounds, not in {self._phase.value}")
        accepted = tuple(corrections)
        if verbatim is not None:
            accepted = select_corrections(accepted, verbatim, maximum=self.correction_budget)
        else:
            accepted = accepted[: self.correction_budget]
        if len(corrections) > len(accepted):
            logger.info(
                "the protocol kept %d of %d corrections (maximum %d)",
                len(accepted),
                len(corrections),
                self.correction_budget,
            )
        self._corrections = accepted
        self._corrections_decided = True
        return accepted

    def skip_corrections(self, reason: str = "") -> None:
        """Move on without feedback (the verbatim or the model was unavailable)."""
        if self._phase is not Phase.CORRECTIONS:
            raise FlowError(f"there is no feedback to skip in {self._phase.value}")
        self._corrections = ()
        self._corrections_decided = True
        self._skip_reason = " ".join(str(reason or "").split())

    def resume(self, now: float | None = None) -> FlowCue:
        """Start round 2 once the feedback was decided (or skipped)."""
        if self._phase is not Phase.CORRECTIONS:
            raise FlowError(f"the protocol resumes from the corrections phase, not {self._phase.value}")
        if not self._corrections_decided:
            raise FlowError("decide the corrections (or skip them) before round 2")
        return self._start_round(2, self._now(now))

    def submit_self_assessment(self, scores: Mapping[str, int]) -> SelfAssessment:
        """Record the 1–4 rubric scores and close the protocol."""
        if self._phase is not Phase.SELF_ASSESSMENT:
            raise FlowError(f"the rubric belongs to the last phase, not {self._phase.value}")
        criteria = self._protocol.criteria
        unknown = set(scores) - set(criteria)
        if unknown:
            raise FlowError(f"unknown rubric criteria: {sorted(unknown)}")
        missing = [criterion for criterion in criteria if criterion not in scores]
        if missing:
            raise FlowError(f"missing rubric scores: {missing}")
        validated: dict[str, int] = {}
        for criterion in criteria:
            value = scores[criterion]
            if isinstance(value, bool) or not isinstance(value, int):
                raise FlowError(f"the score of {criterion!r} must be an integer 1–4")
            if not self._protocol.scale_min <= value <= self._protocol.scale_max:
                raise FlowError(
                    f"the score of {criterion!r} must be between "
                    f"{self._protocol.scale_min} and {self._protocol.scale_max}"
                )
            validated[criterion] = value
        self._assessment = SelfAssessment(scores=validated)
        self._phase = Phase.DONE
        return self._assessment

    # -- results -------------------------------------------------------------
    def comparison(self) -> tuple[MetricComparison, ...]:
        """First versus last delivery, in display order (empty before round 2)."""
        if len(self._rounds) < 2:
            return ()
        return compare_rounds(self._rounds[0].metrics, self._rounds[-1].metrics)

    def summary(
        self,
        *,
        engine: str = "",
        engine_reason: str = "",
        details: Mapping[str, Any] | None = None,
    ) -> FlowSummary:
        """Everything the report/screen needs (valid at any phase)."""
        return FlowSummary(
            mode=self._mode,
            topic=self._topic,
            chunks=self._chunks,
            rounds=tuple(self._rounds),
            corrections=self._corrections,
            self_assessment=self._assessment,
            comparison=self.comparison(),
            engine=engine,
            engine_reason=engine_reason,
            details=dict(details or {}),
        )

    def as_payload(self, now: float | None = None) -> dict[str, Any]:
        """The live state the room (and the screen) receives as a data message."""
        timer = self.timer(now)
        payload: dict[str, Any] = {
            "kind": KIND,
            "mode": self._mode.value,
            "phase": self._phase.value,
            "topic": self._topic.topic if self._topic else "",
            "angles": list(self._topic.angles) if self._topic else [],
            "chunks": list(self._chunks),
            "round": self._round_index,
            "rounds_total": len(self._rounds_spec),
            "corrections": [correction.as_payload() for correction in self._corrections],
            "corrections_skipped": bool(self._skip_reason),
            "self_assessment": (
                self._assessment.as_payload() if self._assessment else None
            ),
            "tutor_silent": self.speaking,
            "timer": (
                {
                    "round": timer.round,
                    "total_s": timer.total_s,
                    "elapsed_s": round(timer.elapsed_s, 1),
                    "remaining_s": round(timer.remaining_s, 1),
                    "progress": round(timer.progress, 3),
                    "listener_pt": timer.listener_pt,
                    "angle": timer.angle,
                }
                if timer
                else None
            ),
        }
        return payload

    # -- internals -----------------------------------------------------------
    def _now(self, now: float | None) -> float:
        return float(now) if now is not None else float(self._clock())

    def _start_round(self, round_number: int, now: float) -> FlowCue:
        spec = self._spec_by_round.get(round_number)
        if spec is None:  # pragma: no cover - the loader validates three rounds
            raise FlowError(f"the protocol has no round {round_number}")
        self._round_index = round_number
        self._round_started_at = now
        self._phase = Phase.SPEAKING
        angle = self._topic.angle(round_number) if self._topic else ""
        signals = ", ".join(f"{value:g} seconds" for value in self.signals) or "none"
        text = (
            f"Round {round_number}: {spec.minutes:g} minutes, angle "
            f"{angle or round_number}. I stay silent; the time signals are {signals} left."
        )
        return FlowCue(
            kind=CueKind.ROUND_START,
            round=round_number,
            elapsed_s=0.0,
            remaining_s=spec.seconds,
            text=text,
            spoken_by_tutor=True,
        )

    def _corrections_cue(self) -> FlowCue:
        count = len(self._corrections) if self._corrections else CORRECTION_TARGET
        return FlowCue(
            kind=CueKind.CORRECTIONS,
            round=1,
            elapsed_s=0.0,
            remaining_s=0.0,
            text=(
                f"Round 1 is over. Here {'is' if count == 1 else 'are'} "
                f"{count} self-repair prompt{'s' if count != 1 else ''}; "
                "then you deliver round 2."
            ),
            # The runtime speaks the actual prompts; this cue is the UI transition.
            spoken_by_tutor=False,
        )

    def _self_assessment_cue(self) -> FlowCue:
        return FlowCue(
            kind=CueKind.SELF_ASSESSMENT,
            round=self._round_index,
            elapsed_s=0.0,
            remaining_s=0.0,
            text=(
                "The three deliveries are done. Mark the rubric from 1 to 4 on each "
                "criterion before listening to the recording."
            ),
            spoken_by_tutor=True,
        )

    @staticmethod
    def _signal_text(threshold: float, round_number: int) -> str:
        if threshold >= 60.0:
            minutes = threshold / 60.0
            label = f"{minutes:g} minute{'s' if minutes != 1 else ''}"
        else:
            label = f"{threshold:g} seconds"
        return f"{label} left in round {round_number}."


__all__ = [
    "CHUNKS_MAX",
    "CHUNKS_MIN",
    "COMPARISON_METRICS",
    "CORRECTIONS_ENV",
    "KIND",
    "LONG_PAUSE_MS",
    "PROTOCOL_PATH",
    "ROUND_SECONDS",
    "RUN_BREAK_MS",
    "SCALE_MAX",
    "SCALE_MIN",
    "SELF_ASSESSMENT_CRITERIA",
    "SIGNALS_ENV",
    "SIGNAL_SECONDS",
    "Correction",
    "CueKind",
    "FlowCue",
    "FlowError",
    "FlowSettings",
    "FlowSummary",
    "FourThreeTwoFlow",
    "MetricComparison",
    "Phase",
    "ProtocolData",
    "ProtocolMode",
    "RoundMetrics",
    "RoundOutcome",
    "RoundResult",
    "RoundSpec",
    "SelfAssessment",
    "TimerState",
    "TopicPlan",
    "compare_rounds",
    "load_protocol",
]

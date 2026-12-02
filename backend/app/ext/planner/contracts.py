"""Typed documents of the daily activity planner (ROADMAP §4.4, §7 T7.1).

The module holds three groups of models, all of them plain data:

* **context** — what the deterministic core reads from the database and from
  ``content/`` (:class:`WeakNode`, :class:`PendingActivity`, :class:`PlanContext`);
* **draft** — the budgeted slots the core assembles before the LLM chooses
  (:class:`PlanOption`, :class:`PlanSlot`, :class:`PlanDraft`);
* **documents** — what is persisted in ``ep.daily_plans.plan_json`` and what the
  routes answer (:class:`PlanDocument`, :class:`AdherenceRecord`,
  :class:`WeekAdherence`, :class:`WeekStreak`).

The plan never mutates the budget the code computed: an LLM answer can only pick
one of the pre-computed options of a slot (``activity``, ``minutes``, ``strand``
and ``source`` are immutable), which is what makes the "LLM only chooses and
explains" rule of §7 T7.1 enforceable and testable.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

#: The Four Strands of Nation, in the order the daily protocol visits them (§4.4).
STRANDS: tuple[str, ...] = ("input", "study", "fluency", "output")
Strand = Literal["input", "study", "fluency", "output"]

#: ``ep.activities.type`` (ROADMAP §4.3) — the only activities a plan may name.
ACTIVITY_TYPES: tuple[str, ...] = (
    "minimal_pairs",
    "shadowing",
    "self_repair_drill",
    "chunk_drill",
    "register_rewrite",
    "pragmatics_roleplay",
    "four_three_two",
    "mining",
    "word_game",
)
ActivityType = Literal[
    "minimal_pairs",
    "shadowing",
    "self_repair_drill",
    "chunk_drill",
    "register_rewrite",
    "pragmatics_roleplay",
    "four_three_two",
    "mining",
    "word_game",
]

#: Where a plan item came from, so the UI can link it back (T7.1 acceptance).
PlanSourceKind = Literal[
    "protocol",
    "error_node",
    "activity",
    "fsrs_due",
    "word_game",
    "human_calendar",
]
#: ``in_app`` is practiced in the app, ``offline`` outside it, ``human`` is the
#: weekly human friction of §8 (Episoden, Toastmasters, tutor).
ItemMode = Literal["in_app", "offline", "human"]
PlanOrigin = Literal["deterministic", "llm"]

#: Version of ``ep.daily_plans.plan_json`` (bump with a §R3 entry, not silently).
PLAN_VERSION = 1

MIN_MINUTES = 1
MAX_MINUTES = 120


class _Frozen(BaseModel):
    """Strict immutable value object (context and draft models)."""

    model_config = ConfigDict(frozen=True, extra="forbid")


# --------------------------------------------------------------------------- #
# Context: what the deterministic core reads before planning
# --------------------------------------------------------------------------- #
class WeakNode(_Frozen):
    """One error node of ``ep.error_nodes``, weakest first in the context."""

    error_node_id: str
    taxonomy: str
    pattern_key: str
    description: str = ""
    ewma_mastery: float = Field(ge=0, le=1)
    recurrence_count: int = Field(default=1, ge=1)
    example_wrong: str | None = None
    example_right: str | None = None


class PendingActivity(_Frozen):
    """One ``ep.activities`` row still pending (T3.5/T4.3 produced it)."""

    activity_id: str
    type: str
    strand: str
    title: str
    why_pt: str
    estimated_minutes: int = Field(default=5, ge=1, le=90)
    error_node_id: str | None = None
    due_on: date | None = None


class RecentSession(_Frozen):
    """One ``ep.voice_sessions`` row used as planning input."""

    session_id: str
    kind: str
    scenario: str | None = None
    started_at: datetime


class FluencySnapshot(_Frozen):
    """Recent learner fluency metrics (§4.1), used to theme a weak fluency day."""

    wpm: float | None = None
    fillers_per_100w: float | None = None
    mean_length_run: float | None = None
    long_pauses: float | None = None
    samples: int = 0

    def gap(self, *, wpm_floor: float, filler_ceiling: float) -> bool:
        """True when the recent metrics are below the planner's floors."""
        wpm_low = self.wpm is not None and self.wpm < wpm_floor
        fillers_high = (
            self.fillers_per_100w is not None and self.fillers_per_100w > filler_ceiling
        )
        runs_short = self.mean_length_run is not None and self.mean_length_run < 6.0
        return bool(wpm_low or fillers_high or runs_short)


class Scenario(_Frozen):
    """One role-play scenario of ``content/scenarios/pragmatics.yaml``."""

    scenario_id: str
    speech_act: str
    act_label_pt: str
    title: str
    persona: str


class HistoryItem(_Frozen):
    """One item of a previous day's persisted plan (interleaving history)."""

    day: date
    activity: str
    key: str


class PlanContext(_Frozen):
    """Everything the deterministic core knows before choosing activities."""

    day: date
    minutes: int = Field(ge=MIN_MINUTES, le=MAX_MINUTES)
    shares: dict[str, float]
    tolerance_pp: float = Field(default=5.0, ge=0, le=25)
    mastered_threshold: float = Field(default=0.85, gt=0, le=1)
    wpm_floor: float = Field(default=110.0, gt=0)
    filler_ceiling: float = Field(default=3.0, ge=0)
    human_day: bool = False
    human_focus_pt: str | None = None
    due_cards: int = Field(default=0, ge=0)
    new_cards: int = Field(default=0, ge=0)
    due_words: int = Field(default=0, ge=0)
    new_words: int = Field(default=0, ge=0)
    weak_nodes: tuple[WeakNode, ...] = ()
    pending_activities: tuple[PendingActivity, ...] = ()
    recent_sessions: tuple[RecentSession, ...] = ()
    recent_topics: tuple[str, ...] = ()
    #: Topics of the last 4/3/2 rounds — the theme is interleaved, not repeated.
    recent_432_topics: tuple[str, ...] = ()
    history: tuple[HistoryItem, ...] = ()
    week_minutes: dict[str, float] = Field(default_factory=dict)
    fluency: FluencySnapshot = Field(default_factory=FluencySnapshot)
    scenarios: tuple[Scenario, ...] = ()

    @field_validator("shares")
    @classmethod
    def _shares_are_a_distribution(cls, value: dict[str, float]) -> dict[str, float]:
        missing = [strand for strand in STRANDS if strand not in value]
        if missing:
            raise ValueError(f"shares must cover every strand; missing {missing}")
        for strand in STRANDS:
            share = value[strand]
            if not 0 < share <= 1:
                raise ValueError(f"shares[{strand!r}] must be in (0, 1], got {share!r}")
        return value

    def fluency_gap(self) -> bool:
        """True when the last sessions point at a fluency weakness."""
        return self.fluency.gap(wpm_floor=self.wpm_floor, filler_ceiling=self.filler_ceiling)

    def pending(self, *types: str) -> list[PendingActivity]:
        """Pending activities of the given ``activities.type``, in input order."""
        return [item for item in self.pending_activities if item.type in types]


# --------------------------------------------------------------------------- #
# Draft: the deterministic options the LLM may choose from
# --------------------------------------------------------------------------- #
class PlanSource(_Frozen):
    """Link of one plan item back to the evidence that put it there."""

    kind: PlanSourceKind
    ref: str | None = None
    label_pt: str = ""


class PlanOption(_Frozen):
    """One complete, already-budgeted way to fill a slot."""

    option_id: str
    key: str
    activity: ActivityType
    title: str = Field(min_length=1, max_length=160)
    why_pt: str = Field(min_length=1, max_length=400)
    source: PlanSource
    error_node_id: str | None = None
    activity_id: str | None = None
    topic: str | None = None
    mode: ItemMode = "in_app"


class PlanSlot(_Frozen):
    """One block of the day, with its fixed strand/minutes and its candidates."""

    slot_id: str
    strand: Strand
    minutes: int = Field(ge=MIN_MINUTES, le=MAX_MINUTES)
    options: tuple[PlanOption, ...]


class PlanDraft(_Frozen):
    """The budgeted day before (and without) any LLM involvement."""

    day: date
    minutes: int = Field(ge=MIN_MINUTES, le=MAX_MINUTES)
    tolerance_pp: float
    budget: dict[str, int]
    slots: tuple[PlanSlot, ...]
    human_day: bool = False

    def options(self, slot_id: str) -> tuple[PlanOption, ...]:
        for slot in self.slots:
            if slot.slot_id == slot_id:
                return slot.options
        return ()


# --------------------------------------------------------------------------- #
# Persisted documents
# --------------------------------------------------------------------------- #
class StrandBudget(_Frozen):
    """Planned minutes of one strand in the day."""

    minutes: int = Field(ge=0, le=MAX_MINUTES)
    share: float = Field(gt=0, le=1)
    target_minutes: int = Field(ge=0, le=MAX_MINUTES)


class PlanInputs(_Frozen):
    """Snapshot of the planning inputs, kept for audit and for the UI."""

    due_cards: int = Field(default=0, ge=0)
    new_cards: int = Field(default=0, ge=0)
    due_words: int = Field(default=0, ge=0)
    new_words: int = Field(default=0, ge=0)
    pending_activities: int = Field(default=0, ge=0)
    weak_nodes: int = Field(default=0, ge=0)
    recent_sessions: int = Field(default=0, ge=0)
    human_day: bool = False
    human_focus_pt: str | None = None
    week_minutes: dict[str, float] = Field(default_factory=dict)
    wpm: float | None = None
    fillers_per_100w: float | None = None


class PlanItem(BaseModel):
    """One item of the persisted plan (``ep.daily_plans.plan_json.items``)."""

    model_config = ConfigDict(extra="forbid")

    slot_id: str = Field(min_length=1, max_length=64)
    strand: Strand
    activity: ActivityType
    key: str = Field(min_length=1, max_length=200)
    title: str = Field(min_length=1, max_length=160)
    minutes: int = Field(ge=MIN_MINUTES, le=MAX_MINUTES)
    why_pt: str = Field(min_length=1, max_length=400)
    source: PlanSource
    error_node_id: str | None = None
    activity_id: str | None = None
    topic: str | None = None
    mode: ItemMode = "in_app"


class PlanDocument(BaseModel):
    """``ep.daily_plans.plan_json`` — the whole day, canonical for the API too."""

    model_config = ConfigDict(extra="forbid")

    version: int = PLAN_VERSION
    day: date
    minutes: int = Field(ge=MIN_MINUTES, le=MAX_MINUTES)
    generated_at: datetime
    origin: PlanOrigin = "deterministic"
    model: str | None = None
    prompt_sha256: str | None = None
    tolerance_pp: float
    budget: dict[str, StrandBudget]
    items: list[PlanItem]
    inputs: PlanInputs = Field(default_factory=PlanInputs)

    @field_validator("budget")
    @classmethod
    def _budget_covers_the_strands(cls, value: dict[str, StrandBudget]) -> dict[str, StrandBudget]:
        missing = [strand for strand in STRANDS if strand not in value]
        if missing:
            raise ValueError(f"budget must cover every strand; missing {missing}")
        return value

    @field_validator("items")
    @classmethod
    def _items_fill_the_budget(cls, value: list[PlanItem]) -> list[PlanItem]:
        if not value:
            raise ValueError("a daily plan must have at least one item")
        return value

    def minutes_by_strand(self) -> dict[str, int]:
        """Minutes the plan actually allocates per strand (the four blocks)."""
        totals = {strand: 0 for strand in STRANDS}
        for item in self.items:
            totals[item.strand] += item.minutes
        return totals


class AdherenceRecord(BaseModel):
    """Real minutes of one UTC day, per strand (``adherence_json`` of a day)."""

    model_config = ConfigDict(extra="forbid")

    day: date
    minutes: dict[str, float] = Field(default_factory=dict)
    total_minutes: float = Field(default=0.0, ge=0)
    computed_at: datetime
    sources: dict[str, int] = Field(default_factory=dict)

    @field_validator("minutes")
    @classmethod
    def _minutes_cover_the_strands(cls, value: dict[str, float]) -> dict[str, float]:
        for strand in STRANDS:
            value.setdefault(strand, 0.0)
        return value

    def as_jsonable(self) -> dict[str, object]:
        """JSON-ready payload for the ``JSONType`` column (dates as ISO strings)."""
        return self.model_dump(mode="json")


class StrandAdherence(_Frozen):
    """Weekly actual vs target minutes of one strand."""

    strand: str
    minutes: float = Field(ge=0)
    target_minutes: float = Field(ge=0)
    expected_minutes: float = Field(ge=0)
    share: float
    actual_pct: float
    target_pct: float
    on_target: bool


class WeekAdherence(BaseModel):
    """The weekly adherence metric of the Four Strands (T7.1 acceptance)."""

    model_config = ConfigDict(extra="forbid")

    week_start: date
    week_end: date
    days: list[AdherenceRecord] = Field(default_factory=list)
    by_strand: dict[str, StrandAdherence] = Field(default_factory=dict)
    total_minutes: float = Field(default=0.0, ge=0)
    target_minutes: float = Field(default=0.0, ge=0)
    expected_minutes: float = Field(default=0.0, ge=0)
    planned_minutes: int = Field(default=0, ge=0)
    tolerance_pp: float = Field(default=5.0, ge=0)
    days_elapsed: int = Field(default=0, ge=0, le=7)
    on_target: bool = True
    adherence_pct: float | None = None


class WeekStreak(BaseModel):
    """Consecutive days with recorded practice (the "Hoje" streak block)."""

    model_config = ConfigDict(extra="forbid")

    current_days: int = Field(default=0, ge=0)
    best_days: int = Field(default=0, ge=0)


__all__ = [
    "ACTIVITY_TYPES",
    "MAX_MINUTES",
    "MIN_MINUTES",
    "PLAN_VERSION",
    "STRANDS",
    "AdherenceRecord",
    "ActivityType",
    "FluencySnapshot",
    "HistoryItem",
    "ItemMode",
    "PendingActivity",
    "PlanContext",
    "PlanDocument",
    "PlanDraft",
    "PlanInputs",
    "PlanItem",
    "PlanOption",
    "PlanSlot",
    "PlanSource",
    "PlanSourceKind",
    "PlanOrigin",
    "RecentSession",
    "Scenario",
    "Strand",
    "StrandAdherence",
    "StrandBudget",
    "WeakNode",
    "WeekAdherence",
    "WeekStreak",
]

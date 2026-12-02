"""Daily activity planner — the Four Strands of the day (ROADMAP §4.4, §7 T7.1).

The package is layered so the pedagogy stays testable without a database:

* :mod:`app.ext.planner.config` — the canonical knobs: ``flags.yaml['daily_plan']``,
  the human-friction calendar of ``content/protocols/daily_plan.yaml`` and the
  Appendix A.5 prompt;
* :mod:`app.ext.planner.balance` — the 60-minute budget and the weekly ±5 pp
  tolerance;
* :mod:`app.ext.planner.selection` — the deterministic core: slots, candidates,
  "why in Portuguese", evidence link and the 2-day rotation;
* :mod:`app.ext.planner.llm` — ``llm_router.structured`` with A.5, which only
  chooses among the computed options and writes the explanation;
* :mod:`app.ext.planner.inputs` — the read-only queries of the planning inputs;
* :mod:`app.ext.planner.adherence` — real minutes per strand, weekly metric and
  the practice streak;
* :mod:`app.ext.planner.service` — generation, persistence in ``ep.daily_plans``
  and activity completion.

Routes live in :mod:`app.ext.api.plan` (``GET /plan/today``,
``GET /plan/adherence``, ``POST /activities/{id}/complete``).
"""

from app.ext.planner.adherence import (
    day_record,
    records_between,
    streak,
    week_adherence,
    week_start_for,
    window_minutes,
)
from app.ext.planner.balance import allocate, day_budget, target_week_minutes
from app.ext.planner.config import PlanConfig, load_plan_config, planner_prompt
from app.ext.planner.contracts import (
    PLAN_VERSION,
    STRANDS,
    AdherenceRecord,
    PlanContext,
    PlanDocument,
    PlanDraft,
    PlanInputs,
    PlanItem,
    PlanOption,
    PlanSlot,
    PlanSource,
    RecentSession,
    Scenario,
    StrandAdherence,
    StrandBudget,
    WeakNode,
    WeekAdherence,
    WeekStreak,
)
from app.ext.planner.errors import (
    ActivityNotFoundError,
    PlannerConfigError,
    PlannerError,
    PlanSelectionError,
)
from app.ext.planner.selection import build_draft, history_index, pick
from app.ext.planner.service import (
    PlanBundle,
    build_document,
    complete_activity,
    day_activities,
    load_today,
    week_metrics,
)

__all__ = [
    "PLAN_VERSION",
    "STRANDS",
    "ActivityNotFoundError",
    "AdherenceRecord",
    "PlanBundle",
    "PlanConfig",
    "PlanContext",
    "PlanDocument",
    "PlanDraft",
    "PlanInputs",
    "PlanItem",
    "PlanOption",
    "PlanSelectionError",
    "PlanSlot",
    "PlanSource",
    "PlannerConfigError",
    "PlannerError",
    "RecentSession",
    "Scenario",
    "StrandAdherence",
    "StrandBudget",
    "WeakNode",
    "WeekAdherence",
    "WeekStreak",
    "allocate",
    "build_document",
    "build_draft",
    "complete_activity",
    "day_activities",
    "day_budget",
    "day_record",
    "history_index",
    "load_plan_config",
    "load_today",
    "pick",
    "planner_prompt",
    "records_between",
    "streak",
    "target_week_minutes",
    "week_adherence",
    "week_metrics",
    "week_start_for",
    "window_minutes",
]

"""Errors of the daily planner (ROADMAP §7 T7.1).

Two families, kept apart on purpose:

* :class:`PlannerConfigError` — the canonical inputs (``config/flags.yaml``,
  ``content/protocols/daily_plan.yaml``) cannot be read or are inconsistent. A
  planning bug is a deployment bug, never something to paper over;
* :class:`PlanSelectionError` — the draft cannot be assembled from the gathered
  context (e.g. no candidate fits a strand). It is raised, logged by the caller
  and never silently replaced by a fabricated plan.
"""

from __future__ import annotations


class PlannerError(RuntimeError):
    """Base class of the daily planner."""


class PlannerConfigError(PlannerError):
    """A canonical knob or protocol of the planner is missing or malformed."""


class PlanSelectionError(PlannerError):
    """The deterministic core could not assemble a plan for the day."""


class ActivityNotFoundError(PlannerError):
    """The activity does not exist or belongs to another learner (404, no leak)."""


__all__ = [
    "ActivityNotFoundError",
    "PlanSelectionError",
    "PlannerConfigError",
    "PlannerError",
]

"""Budget of the day and the weekly ±5 pp tolerance (ROADMAP §4.4, §7 T7.1).

Two pure functions, both deterministic and independent of the database:

* :func:`allocate` — split the configured day budget into the Four Strands with
  the largest-remainder method, so the minutes are whole and add up **exactly**
  to the day budget (no rounding drift in the "Hoje" bar);
* :func:`day_budget` — nudge that split towards the week when the recorded week
  is skewed, never crossing the weekly tolerance of ``flags.yaml``. At 60 min and
  ``tolerance_pp: 5`` each strand may move 3 minutes, i.e. the day plan stays
  inside 25 ± 5 pp while the week drifts back to the target.

The weekly aggregate itself lives in :mod:`app.ext.planner.adherence`, because it
needs the recorded minutes; this module only owns the arithmetic of the target.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

from app.ext.planner.contracts import STRANDS
from app.ext.planner.errors import PlanSelectionError


def allocate(minutes: int, shares: Mapping[str, float]) -> dict[str, int]:
    """Largest-remainder split of ``minutes`` by ``shares`` (sums exactly)."""
    if minutes < len(STRANDS):
        raise PlanSelectionError(
            f"the day budget must be at least {len(STRANDS)} minutes to cover the Four "
            f"Strands, got {minutes}"
        )
    exact = {strand: shares[strand] * minutes for strand in STRANDS}
    budget = {strand: int(exact[strand]) for strand in STRANDS}
    remainder = minutes - sum(budget.values())
    order = sorted(
        STRANDS,
        key=lambda strand: (-(exact[strand] - budget[strand]), STRANDS.index(strand)),
    )
    for strand in order[:remainder]:
        budget[strand] += 1
    total = sum(budget.values())
    if total != minutes:  # pragma: no cover - defensive on a corrupt share map
        raise PlanSelectionError(f"budget split yielded {total} minutes instead of {minutes}")
    return budget


def allowed_range(minutes: int, share: float, tolerance_pp: float) -> tuple[int, int]:
    """Whole-minute interval a strand may use in one day (25 ± tolerance pp)."""
    span = tolerance_pp / 100.0 * minutes
    low = max(1, math.ceil(share * minutes - span - 1e-9))
    high = max(low, min(minutes, math.floor(share * minutes + span + 1e-9)))
    return low, high


@dataclass(frozen=True, slots=True)
class Rebalance:
    """What the week correction did, for the audit trail and the tests."""

    budget: dict[str, int]
    moved: int


def day_budget(
    minutes: int,
    shares: Mapping[str, float],
    *,
    week_minutes: Mapping[str, float] | None = None,
    tolerance_pp: float = 5.0,
) -> dict[str, int]:
    """Budget of one day, corrected towards the target week within tolerance."""
    return rebalance(
        minutes,
        shares,
        week_minutes=week_minutes,
        tolerance_pp=tolerance_pp,
    ).budget


def rebalance(
    minutes: int,
    shares: Mapping[str, float],
    *,
    week_minutes: Mapping[str, float] | None = None,
    tolerance_pp: float = 5.0,
) -> Rebalance:
    """Move whole minutes between strands while the week is skewed.

    A move only happens when the *projected* weekly share of a strand is outside
    the tolerance band (target share ± ``tolerance_pp`` pp) **and** the minute can
    be taken/dropped without leaving today's own band. The loop is bounded by
    ``2 * floor(tolerance minutes)`` moves, so a pathological week cannot turn the
    day into a single-strand plan.
    """
    budget = allocate(minutes, shares)
    if not week_minutes:
        return Rebalance(budget=budget, moved=0)
    recorded = {strand: max(0.0, float(week_minutes.get(strand, 0.0))) for strand in STRANDS}
    if sum(recorded.values()) <= 0:
        return Rebalance(budget=budget, moved=0)

    tolerance = tolerance_pp / 100.0
    low = {strand: allowed_range(minutes, shares[strand], tolerance_pp)[0] for strand in STRANDS}
    high = {strand: allowed_range(minutes, shares[strand], tolerance_pp)[1] for strand in STRANDS}
    projected = {strand: recorded[strand] + budget[strand] for strand in STRANDS}
    moved = 0
    max_moves = max(1, int(tolerance * minutes)) * len(STRANDS) * 2
    for _ in range(max_moves):
        total = sum(projected.values())
        if total <= 0:  # pragma: no cover - guarded above
            break
        drift = {strand: shares[strand] - projected[strand] / total for strand in STRANDS}
        donors = [
            strand
            for strand in STRANDS
            if drift[strand] < -tolerance and budget[strand] > low[strand]
        ]
        receivers = [
            strand
            for strand in STRANDS
            if drift[strand] > tolerance and budget[strand] < high[strand]
        ]
        if not donors or not receivers:
            break
        donor = max(donors, key=lambda strand: (budget[strand] - low[strand], -STRANDS.index(strand)))
        receiver = min(
            receivers, key=lambda strand: (budget[strand] - high[strand], STRANDS.index(strand))
        )
        budget[donor] -= 1
        budget[receiver] += 1
        projected[donor] -= 1
        projected[receiver] += 1
        moved += 1
    return Rebalance(budget=budget, moved=moved)


def target_week_minutes(minutes: int, shares: Mapping[str, float], *, days: int = 7) -> dict[str, float]:
    """Weekly target minutes per strand (``share × daily minutes × days``)."""
    return {strand: shares[strand] * minutes * days for strand in STRANDS}


__all__ = [
    "Rebalance",
    "allocate",
    "allowed_range",
    "day_budget",
    "rebalance",
    "target_week_minutes",
]

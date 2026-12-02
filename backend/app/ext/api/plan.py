"""``/api/ext/plan*`` — daily plan, adherence and activity completion (T7.1).

``GET /plan/today`` is the payload "Hoje" v1 already expects (day, weekly strand
minutes and targets, tolerance, pending activities, streak, from T4.4's
``WirePlanToday``) **plus** the two v2 blocks the task asks for:

* ``plan`` — the items of the day in protocol order, each with its Portuguese
  "why", its strand/minutes and the link to the source error/activity;
* ``adherence`` — the weekly metric: real minutes per strand from the sessions
  already recorded, the Four Strands distribution against 25/25/25/25 and the
  ±``tolerance_pp`` band, and the pace against the elapsed days.

``GET /plan/adherence`` returns the same weekly metric for an arbitrary week
(``week_start`` snaps to the Monday of that week). ``POST /activities/{id}/complete``
closes an item and stores the reported real minutes, so the adherence is fed by
both the measured sessions and the learner's own completions.

The routes never regenerate a plan that exists: the plan of a UTC day is written
once and later reads only refresh ``adherence_json``.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field

from app.ext.api.deps import CurrentUser, current_user
from app.ext.core.clock import utcnow
from app.ext.db.models import Activity
from app.ext.db.session import session_scope
from app.ext.planner import adherence as planner_adherence
from app.ext.planner import service as planner_service
from app.ext.planner.contracts import (
    STRANDS,
    AdherenceRecord,
    PlanDocument,
    PlanInputs,
    WeekAdherence,
)
from app.ext.planner.errors import ActivityNotFoundError

router = APIRouter(tags=["ext:plan"])

#: The weekly target is the daily budget times seven (Mon–Sun of §4.4).
DAYS_PER_WEEK: Final = 7


# --------------------------------------------------------------------------- #
# Wire models
# --------------------------------------------------------------------------- #
class SourceOut(BaseModel):
    """Where a plan item came from (the UI links it back to the evidence)."""

    kind: str
    ref: str | None = None
    label_pt: str = ""


class PlanItemOut(BaseModel):
    """One persisted plan item plus the status of its activity, when it has one."""

    id: str
    slot_id: str
    activity_id: uuid.UUID | None = None
    type: str
    activity: str
    strand: str
    key: str
    title: str
    why_pt: str
    minutes: int
    estimated_minutes: int
    mode: str
    topic: str | None = None
    error_node_id: str | None = None
    source: SourceOut
    status: str | None = None


class BudgetOut(BaseModel):
    """Planned minutes of one strand in the day."""

    minutes: int
    share: float
    target_minutes: int


class PlanOut(BaseModel):
    """The day itself: budget, items and the snapshot of its inputs."""

    day: date
    minutes: int
    total_minutes: int
    generated_at: datetime
    source: str
    model: str | None = None
    tolerance_pp: float
    budget: dict[str, BudgetOut]
    items: list[PlanItemOut]
    inputs: PlanInputs


class ActivityOut(BaseModel):
    """One ``ep.activities`` row of the day (what can be completed)."""

    id: uuid.UUID
    activity_id: uuid.UUID
    type: str
    strand: str
    title: str
    why_pt: str
    estimated_minutes: int
    status: str
    error_node_id: uuid.UUID | None = None
    due_on: date | None = None
    completed_at: datetime | None = None


class StrandOut(BaseModel):
    """Weekly actual vs target of one strand (the v1 strand bar reads this)."""

    minutes: float
    target_minutes: float
    expected_minutes: float
    share: float
    actual_pct: float
    target_pct: float
    on_target: bool


class StreakOut(BaseModel):
    current_days: int
    best_days: int


class DayAdherenceOut(BaseModel):
    """Real minutes of one UTC day, per strand."""

    day: date
    minutes: dict[str, float]
    total_minutes: float
    sources: dict[str, int] = Field(default_factory=dict)


class AdherenceOut(BaseModel):
    """The weekly adherence metric of the Four Strands."""

    week_start: date
    week_end: date
    total_minutes: float
    target_minutes: float
    expected_minutes: float
    planned_minutes: int
    tolerance_pp: float
    days_elapsed: int
    on_target: bool
    adherence_pct: float | None = None
    by_strand: dict[str, StrandOut]
    days: list[DayAdherenceOut] = Field(default_factory=list)


class PlanTodayOut(BaseModel):
    """``GET /plan/today`` — v1 blocks plus the v2 plan and adherence."""

    day: date
    minutes: int
    total_minutes: int
    plan_minutes: int
    tolerance_pp: float
    strands: dict[str, StrandOut]
    activities: list[ActivityOut]
    streak: StreakOut
    plan: PlanOut
    adherence: AdherenceOut
    generated_at: datetime


class CompleteActivityIn(BaseModel):
    """Body of the completion route: optional real minutes and result payload."""

    model_config = ConfigDict(extra="forbid")

    minutes_spent: int | None = Field(default=None, ge=0, le=240)
    result: dict[str, Any] | None = None


class CompleteActivityOut(BaseModel):
    """The completed activity plus the adherence of its day."""

    activity_id: uuid.UUID
    status: str
    updated: bool
    completed_at: datetime | None = None
    minutes_spent: int | None = None
    day: date
    adherence: DayAdherenceOut


# --------------------------------------------------------------------------- #
# Mappers
# --------------------------------------------------------------------------- #
def _strand_out(item: Any) -> StrandOut:
    return StrandOut(
        minutes=float(item.minutes),
        target_minutes=float(item.target_minutes),
        expected_minutes=float(item.expected_minutes),
        share=float(item.share),
        actual_pct=float(item.actual_pct),
        target_pct=float(item.target_pct),
        on_target=bool(item.on_target),
    )


def adherence_out(week: WeekAdherence) -> AdherenceOut:
    """Map the weekly metric of the planner to the wire shape."""
    return AdherenceOut(
        week_start=week.week_start,
        week_end=week.week_end,
        total_minutes=week.total_minutes,
        target_minutes=week.target_minutes,
        expected_minutes=week.expected_minutes,
        planned_minutes=week.planned_minutes,
        tolerance_pp=week.tolerance_pp,
        days_elapsed=week.days_elapsed,
        on_target=week.on_target,
        adherence_pct=week.adherence_pct,
        by_strand={strand: _strand_out(week.by_strand[strand]) for strand in STRANDS},
        days=[day_out(record) for record in week.days],
    )


def day_out(record: AdherenceRecord) -> DayAdherenceOut:
    return DayAdherenceOut(
        day=record.day,
        minutes=dict(record.minutes),
        total_minutes=record.total_minutes,
        sources=dict(record.sources),
    )


def activity_out(row: Activity) -> ActivityOut:
    return ActivityOut(
        id=row.id,
        activity_id=row.id,
        type=row.type,
        strand=row.strand,
        title=row.title,
        why_pt=row.why_pt,
        estimated_minutes=int(row.estimated_minutes or 5),
        status=row.status,
        error_node_id=row.error_node_id,
        due_on=row.due_on,
        completed_at=row.completed_at,
    )


def _status_by_activity(rows: tuple[Activity, ...]) -> dict[str, str]:
    return {str(row.id): row.status for row in rows}


def plan_item_out(item: Any, status_by_activity: dict[str, str]) -> PlanItemOut:
    return PlanItemOut(
        id=item.slot_id,
        slot_id=item.slot_id,
        activity_id=uuid.UUID(item.activity_id) if item.activity_id else None,
        type=item.activity,
        activity=item.activity,
        strand=item.strand,
        key=item.key,
        title=item.title,
        why_pt=item.why_pt,
        minutes=item.minutes,
        estimated_minutes=item.minutes,
        mode=item.mode,
        topic=item.topic,
        error_node_id=item.error_node_id,
        source=SourceOut(
            kind=item.source.kind,
            ref=item.source.ref,
            label_pt=item.source.label_pt,
        ),
        status=(
            status_by_activity.get(item.activity_id or "")
            if item.activity_id
            else None
        ),
    )


def plan_out(document: PlanDocument, activities: tuple[Activity, ...]) -> PlanOut:
    """Map the persisted plan document to the wire shape."""
    status_by_activity = _status_by_activity(activities)
    total = sum(document.minutes_by_strand().values())
    return PlanOut(
        day=document.day,
        minutes=document.minutes,
        total_minutes=total,
        generated_at=document.generated_at,
        source=document.origin,
        model=document.model,
        tolerance_pp=document.tolerance_pp,
        budget={
            strand: BudgetOut(
                minutes=document.budget[strand].minutes,
                share=document.budget[strand].share,
                target_minutes=document.budget[strand].target_minutes,
            )
            for strand in STRANDS
        },
        items=[
            plan_item_out(item, status_by_activity) for item in document.items
        ],
        inputs=document.inputs,
    )


def today_out(bundle: planner_service.PlanBundle) -> PlanTodayOut:
    """The full payload of ``GET /plan/today`` (v1 blocks + v2 blocks)."""
    week = bundle.week
    weekly_target = round(week.target_minutes)
    return PlanTodayOut(
        day=bundle.day,
        # `minutes`/`total_minutes` keep the v1 meaning of T4.4's WirePlanToday:
        # the weekly target total, from which the strand targets are derived.
        minutes=weekly_target,
        total_minutes=weekly_target,
        plan_minutes=bundle.document.minutes,
        tolerance_pp=week.tolerance_pp,
        strands={strand: _strand_out(week.by_strand[strand]) for strand in STRANDS},
        activities=[activity_out(row) for row in bundle.activities],
        streak=StreakOut(
            current_days=bundle.streak.current_days,
            best_days=bundle.streak.best_days,
        ),
        plan=plan_out(bundle.document, bundle.activities),
        adherence=adherence_out(week),
        generated_at=bundle.document.generated_at,
    )


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
@router.get("/plan/today", response_model=PlanTodayOut)
async def get_today_plan(
    user: Annotated[CurrentUser, Depends(current_user)],
) -> PlanTodayOut:
    """The plan of today (generated once per UTC day) and the weekly adherence."""
    async with session_scope() as session:
        bundle = await planner_service.load_today(session, user.id)
    return today_out(bundle)


@router.get("/plan/adherence", response_model=AdherenceOut)
async def get_week_adherence(
    user: Annotated[CurrentUser, Depends(current_user)],
    week_start: Annotated[
        date | None,
        Query(description="Any day of the week; the metric snaps to its Monday."),
    ] = None,
) -> AdherenceOut:
    """The weekly Four Strands adherence metric (T7.1 acceptance)."""
    async with session_scope() as session:
        week = await planner_service.week_metrics(session, user.id, week_start=week_start)
    return adherence_out(week)


@router.post("/activities/{activity_id}/complete", response_model=CompleteActivityOut)
async def complete_plan_activity(
    activity_id: uuid.UUID,
    user: Annotated[CurrentUser, Depends(current_user)],
    body: CompleteActivityIn | None = None,
) -> CompleteActivityOut:
    """Complete one activity and record the real minutes of that day."""
    request = body or CompleteActivityIn()
    day = utcnow().date()
    async with session_scope() as session:
        try:
            row, updated = await planner_service.complete_activity(
                session,
                user.id,
                activity_id,
                minutes_spent=request.minutes_spent,
                result=request.result,
            )
        except ActivityNotFoundError as error:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=str(error)
            ) from error
        day = row.due_on or day
        record = await planner_adherence.day_record(session, user.id, day)
        result = CompleteActivityOut(
            activity_id=row.id,
            status=row.status,
            updated=updated,
            completed_at=row.completed_at,
            minutes_spent=(
                request.minutes_spent
                if request.minutes_spent is not None
                else _reported_minutes(row)
            ),
            day=day,
            adherence=day_out(record),
        )
    return result


def _reported_minutes(row: Activity) -> int | None:
    result = row.result_json if isinstance(row.result_json, dict) else {}
    spent = result.get("minutes_spent")
    if isinstance(spent, bool) or not isinstance(spent, (int, float)):
        return None
    return int(spent)


__all__ = [
    "ActivityOut",
    "AdherenceOut",
    "CompleteActivityIn",
    "CompleteActivityOut",
    "PlanItemOut",
    "PlanOut",
    "PlanTodayOut",
    "SourceOut",
    "StrandOut",
    "StreakOut",
    "adherence_out",
    "activity_out",
    "complete_plan_activity",
    "day_out",
    "get_today_plan",
    "get_week_adherence",
    "plan_item_out",
    "plan_out",
    "today_out",
]

"""Orchestration and persistence of the daily plan (ROADMAP §7 T7.1).

The service is the only place that touches the database:

* :func:`load_today` — the plan of the UTC day, generated once and then read from
  ``ep.daily_plans`` (a GET never regenerates a plan that already exists);
* :func:`build_document` — inputs → deterministic draft → optional A.5 choices →
  persisted ``plan_json``, plus one ``ep.activities`` row per actionable item so
  ``POST /activities/{id}/complete`` can close the loop;
* :func:`week_metrics` — the weekly adherence metric behind ``GET /plan/adherence``;
* :func:`complete_activity` — mark an activity done, store the real minutes and
  refresh the day's ``adherence_json``.

The plan of a day is immutable: it is written once, and later reads only refresh
the measured ``adherence_json`` of that row. Regenerating would duplicate
activities and make the rotation history meaningless, so it is not exposed.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core.clock import utcnow
from app.ext.db import repo
from app.ext.db.models import Activity, ErrorNode
from app.ext.planner import adherence, inputs, llm
from app.ext.planner.config import PlanConfig, load_plan_config
from app.ext.planner.contracts import (
    PLAN_VERSION,
    AdherenceRecord,
    PlanDocument,
    PlanInputs,
    PlanItem,
    StrandBudget,
    WeekAdherence,
    WeekStreak,
)
from app.ext.planner.errors import ActivityNotFoundError
from app.ext.planner.selection import build_draft

logger = logging.getLogger(__name__)

#: How many activities one day's screen lists (the plan has at most a handful).
MAX_DAY_ACTIVITIES = 40

#: Statuses that mean "still to do" in the "Hoje" activity list.
OPEN_ACTIVITY_STATUSES: tuple[str, ...] = ("pending", "scheduled")


@dataclass(frozen=True, slots=True)
class PlanBundle:
    """Everything ``GET /plan/today`` answers, read in one transaction."""

    day: date
    document: PlanDocument
    week: WeekAdherence
    streak: WeekStreak
    activities: tuple[Activity, ...]
    adherence: AdherenceRecord


def _as_uuid(value: str | None) -> uuid.UUID | None:
    if not value:
        return None
    try:
        return uuid.UUID(str(value))
    except (AttributeError, TypeError, ValueError):
        return None


def _inputs_snapshot(context: Any) -> PlanInputs:
    return PlanInputs(
        due_cards=context.due_cards,
        new_cards=context.new_cards,
        due_words=context.due_words,
        new_words=context.new_words,
        pending_activities=len(context.pending_activities),
        weak_nodes=len(context.weak_nodes),
        recent_sessions=len(context.recent_sessions),
        human_day=context.human_day,
        human_focus_pt=context.human_focus_pt,
        week_minutes=dict(context.week_minutes),
        wpm=context.fluency.wpm,
        fillers_per_100w=context.fluency.fillers_per_100w,
    )


async def _attach_activities(
    session: AsyncSession,
    user_id: int,
    *,
    day: date,
    items: list[PlanItem],
) -> list[PlanItem]:
    """Point every item at the real ``ep.activities`` row that completes it.

    A pending activity chosen by the core keeps its row (that is the link the
    report screen already shows); a new item is persisted as ``scheduled`` with
    its slot, source and "why" so the completion route can find it. The row is
    the unit the learner completes — the plan item alone would be a display-only
    line.
    """
    attached: list[PlanItem] = []
    for item in items:
        activity_uuid = _as_uuid(item.activity_id)
        if activity_uuid is not None:
            row = await session.get(Activity, activity_uuid)
            if row is not None and row.user_id == user_id:
                if row.due_on is None:
                    row.due_on = day
                attached.append(item)
                continue
        error_uuid = _as_uuid(item.error_node_id)
        if error_uuid is not None:
            node = await session.get(ErrorNode, error_uuid)
            if node is None or node.user_id != user_id:
                error_uuid = None
        row = await repo.add_activity(
            session,
            user_id=user_id,
            type=item.activity,
            strand=item.strand,
            title=item.title,
            why_pt=item.why_pt,
            payload_json={
                "plan_day": day.isoformat(),
                "slot_id": item.slot_id,
                "key": item.key,
                "topic": item.topic,
                "mode": item.mode,
                "source": item.source.model_dump(mode="json"),
            },
            error_node_id=error_uuid,
            estimated_minutes=item.minutes,
            # ``pending`` (not ``scheduled``) keeps the item visible to the v1
            # "Atividades pendentes" block of T4.4 as well as to the v2 plan.
            status="pending",
            due_on=day,
        )
        attached.append(item.model_copy(update={"activity_id": str(row.id)}))
    return attached


async def _persist(session: AsyncSession, user_id: int, document: PlanDocument) -> None:
    await repo.upsert_daily_plan(
        session,
        user_id=user_id,
        day=document.day,
        plan_json=document.model_dump(mode="json"),
    )


async def build_document(
    session: AsyncSession,
    user_id: int,
    *,
    day: date,
    now: datetime,
    config: PlanConfig,
    router: Any | None = None,
    use_llm: bool = True,
) -> PlanDocument:
    """Generate and persist the plan of ``day`` (idempotent per day)."""
    existing = await repo.get_daily_plan(session, user_id, day)
    if existing is not None:
        return PlanDocument.model_validate(existing.plan_json)
    context = await inputs.gather_context(
        session, user_id, day=day, config=config, now=now
    )
    draft = build_draft(context)
    selection = None
    if use_llm:
        selection = await llm.choose(draft, router=router, session=session)
    items = await _attach_activities(
        session,
        user_id,
        day=day,
        items=llm.selected_items(draft, selection),
    )
    document = PlanDocument(
        version=PLAN_VERSION,
        day=day,
        minutes=draft.minutes,
        generated_at=now,
        origin="llm" if selection is not None else "deterministic",
        model=selection.model if selection is not None else None,
        prompt_sha256=selection.prompt_sha256 if selection is not None else None,
        tolerance_pp=draft.tolerance_pp,
        budget={
            strand: StrandBudget(
                minutes=draft.budget[strand],
                share=context.shares[strand],
                target_minutes=round(context.shares[strand] * draft.minutes),
            )
            for strand in draft.budget
        },
        items=items,
        inputs=_inputs_snapshot(context),
    )
    await _persist(session, user_id, document)
    record = await adherence.day_record(session, user_id, day, now=now)
    await repo.set_daily_plan_adherence(session, user_id, day, record.as_jsonable())
    return document


async def refresh_day_adherence(
    session: AsyncSession, user_id: int, day: date, *, now: datetime | None = None
) -> AdherenceRecord:
    """Recompute ``adherence_json`` of a planned day from the recorded minutes."""
    instant = now or utcnow()
    record = await adherence.day_record(session, user_id, day, now=instant)
    row = await repo.get_daily_plan(session, user_id, day)
    if row is not None and row.adherence_json != record.as_jsonable():
        await repo.set_daily_plan_adherence(session, user_id, day, record.as_jsonable())
    return record


async def day_activities(
    session: AsyncSession, user_id: int, day: date, *, limit: int = MAX_DAY_ACTIVITIES
) -> list[Activity]:
    """The activities of the "Hoje" list: today's, overdue open ones and done today."""
    start = datetime(day.year, day.month, day.day, tzinfo=UTC)
    end = start + timedelta(days=1)
    statement = (
        select(Activity)
        .where(
            Activity.user_id == user_id,
            or_(
                Activity.due_on == day,
                and_(
                    Activity.status.in_(OPEN_ACTIVITY_STATUSES),
                    or_(Activity.due_on.is_(None), Activity.due_on < day),
                ),
                and_(
                    Activity.status == "done",
                    Activity.completed_at.is_not(None),
                    Activity.completed_at >= start,
                    Activity.completed_at < end,
                ),
            ),
        )
        .order_by(
            Activity.due_on.asc().nulls_last(),
            Activity.completed_at.asc().nulls_last(),
            Activity.id.asc(),
        )
        .limit(limit)
    )
    return list((await session.execute(statement)).scalars().all())


async def load_today(
    session: AsyncSession,
    user_id: int,
    *,
    now: datetime | None = None,
    config: PlanConfig | None = None,
    router: Any | None = None,
    use_llm: bool = True,
) -> PlanBundle:
    """The plan of the day plus adherence, streak and the activities list."""
    instant = now or utcnow()
    plan_config = config or load_plan_config()
    day = instant.date()
    document = await build_document(
        session,
        user_id,
        day=day,
        now=instant,
        config=plan_config,
        router=router,
        use_llm=use_llm,
    )
    record = await refresh_day_adherence(session, user_id, day, now=instant)
    week = await adherence.week_adherence(
        session, user_id, day=day, config=plan_config, now=instant
    )
    streak = await adherence.streak(session, user_id, day=day, now=instant)
    activities = await day_activities(session, user_id, day)
    return PlanBundle(
        day=day,
        document=document,
        week=week,
        streak=streak,
        activities=tuple(activities),
        adherence=record,
    )


async def week_metrics(
    session: AsyncSession,
    user_id: int,
    *,
    week_start: date | None = None,
    now: datetime | None = None,
    config: PlanConfig | None = None,
) -> WeekAdherence:
    """The weekly adherence metric, anchored on ``week_start`` (or today)."""
    instant = now or utcnow()
    plan_config = config or load_plan_config()
    anchor = week_start or instant.date()
    return await adherence.week_adherence(
        session, user_id, day=anchor, config=plan_config, now=instant
    )


async def complete_activity(
    session: AsyncSession,
    user_id: int,
    activity_id: uuid.UUID,
    *,
    minutes_spent: int | None = None,
    result: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> tuple[Activity, bool]:
    """Mark one activity done and record the real minutes (T7.1 route).

    Returns ``(row, updated)``: completing an already done activity is an
    idempotent no-op (``updated=False``), so a retried request cannot record the
    minutes twice.
    """
    instant = now or utcnow()
    row = await session.get(Activity, activity_id)
    if row is None or row.user_id != user_id:
        raise ActivityNotFoundError(f"activity {activity_id} not found")
    if row.status == "done":
        return row, False
    payload = dict(result or {})
    if minutes_spent is not None:
        payload["minutes_spent"] = minutes_spent
    payload.setdefault("completed_from", "plan/today")
    completed = await repo.complete_activity(
        session, activity_id, completed_at=instant, result_json=payload
    )
    if completed is None:  # pragma: no cover - the row was fetched above
        raise ActivityNotFoundError(f"activity {activity_id} not found")
    day = row.due_on or instant.date()
    row = completed
    await refresh_day_adherence(session, user_id, day, now=instant)
    return row, True


__all__ = [
    "MAX_DAY_ACTIVITIES",
    "OPEN_ACTIVITY_STATUSES",
    "PlanBundle",
    "build_document",
    "complete_activity",
    "day_activities",
    "load_today",
    "refresh_day_adherence",
    "week_metrics",
]

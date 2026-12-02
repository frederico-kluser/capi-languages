"""Gather the planner inputs from the database and the content catalog.

Read-only module: it only queries the tables the other tasks already write and
parses the canonical YAML of §4.4/§8. The output is a
:class:`~app.ext.planner.contracts.PlanContext`, the single argument of the
deterministic core, which is what makes the selection unit-testable with
synthetic profiles (no database, no content files).

Every quantity is capped: the planner is a per-day screen, so it never scans an
unbounded history — only the last pending activities, the six weakest error
nodes, the last five 4/3/2 sessions, the tags of the last twelve cards and the
previous three plans are read.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core import config as ext_config
from app.ext.core.clock import utcnow
from app.ext.db import repo
from app.ext.db.models import (
    DailyPlan,
    ErrorNode,
    SessionInsight,
    SpokenCard,
    Utterance,
    VoiceSession,
    Word,
    WordReviewLog,
)
from app.ext.planner import adherence
from app.ext.planner.config import PlanConfig
from app.ext.planner.contracts import (
    FluencySnapshot,
    HistoryItem,
    PendingActivity,
    PlanContext,
    RecentSession,
    Scenario,
    WeakNode,
)
from app.ext.srs.queue import next_new_count

logger = logging.getLogger(__name__)

#: Canonical pragmatics catalog quoted by :func:`scenario_catalog`.
SCENARIOS_PATH = "content/scenarios/pragmatics.yaml"

#: Limits of the planning read (documented in the module docstring).
MAX_WEAK_NODES = 6
MAX_PENDING_ACTIVITIES = 20
MAX_RECENT_SESSIONS = 5
MAX_RECENT_CARDS = 12
MAX_HISTORY_DAYS = 3
MAX_INSIGHTS = 3
MAX_UTTERANCES = 20
RECENT_SESSION_DAYS = 14
RECENT_CARD_DAYS = 30


async def due_card_count(
    session: AsyncSession, user_id: int, *, now: datetime | None = None
) -> int:
    """Cards ``active`` and due now — the same filter as the T4.3 queue."""
    instant = now or utcnow()
    statement = (
        select(func.count())
        .select_from(SpokenCard)
        .where(
            SpokenCard.user_id == user_id,
            SpokenCard.status == "active",
            SpokenCard.due_at.is_not(None),
            SpokenCard.due_at <= instant,
        )
    )
    return int((await session.execute(statement)).scalar_one())


async def word_counts(
    session: AsyncSession, user_id: int, *, now: datetime | None = None
) -> tuple[int, int]:
    """(due, new) words of the bank: played-and-due, and never played (§4.5)."""
    instant = now or utcnow()
    played = select(WordReviewLog.word_id).where(WordReviewLog.user_id == user_id)
    due_statement = (
        select(func.count())
        .select_from(Word)
        .where(
            Word.user_id == user_id,
            Word.status == "ready",
            Word.due_at.is_not(None),
            Word.due_at <= instant,
        )
    )
    new_statement = (
        select(func.count())
        .select_from(Word)
        .where(
            Word.user_id == user_id,
            Word.status == "ready",
            Word.id.not_in(played),
        )
    )
    due = int((await session.execute(due_statement)).scalar_one())
    new = int((await session.execute(new_statement)).scalar_one())
    return due, new


async def weak_nodes(session: AsyncSession, user_id: int) -> tuple[WeakNode, ...]:
    """The weakest error nodes of the graph (0 = weak, 1 = mastered)."""
    statement = (
        select(ErrorNode)
        .where(ErrorNode.user_id == user_id)
        .order_by(
            ErrorNode.ewma_mastery.asc(),
            ErrorNode.recurrence_count.desc(),
            ErrorNode.last_seen_at.desc(),
            ErrorNode.id.asc(),
        )
        .limit(MAX_WEAK_NODES)
    )
    rows = list((await session.execute(statement)).scalars().all())
    return tuple(
        WeakNode(
            error_node_id=str(row.id),
            taxonomy=row.taxonomy,
            pattern_key=row.pattern_key,
            description=row.description or "",
            ewma_mastery=float(row.ewma_mastery or 0.0),
            recurrence_count=int(row.recurrence_count or 1),
            example_wrong=row.example_wrong,
            example_right=row.example_right,
        )
        for row in rows
    )


async def pending_activities(
    session: AsyncSession, user_id: int
) -> tuple[PendingActivity, ...]:
    """The pending activities the insight synthesizer produced (§4.3)."""
    rows = await repo.list_activities(
        session, user_id, status="pending", limit=MAX_PENDING_ACTIVITIES
    )
    return tuple(
        PendingActivity(
            activity_id=str(row.id),
            type=row.type,
            strand=row.strand,
            title=row.title,
            why_pt=row.why_pt,
            estimated_minutes=int(row.estimated_minutes or 5),
            error_node_id=str(row.error_node_id) if row.error_node_id else None,
            due_on=row.due_on,
        )
        for row in rows
    )


async def recent_sessions(
    session: AsyncSession, user_id: int, *, now: datetime | None = None
) -> tuple[RecentSession, ...]:
    """The last 4/3/2 sessions, newest first (interleaving input of §4.4)."""
    instant = now or utcnow()
    since = instant - timedelta(days=RECENT_SESSION_DAYS)
    statement = (
        select(VoiceSession)
        .where(
            VoiceSession.user_id == user_id,
            VoiceSession.kind == "four_three_two",
            VoiceSession.started_at >= since,
        )
        .order_by(VoiceSession.started_at.desc(), VoiceSession.id.asc())
        .limit(MAX_RECENT_SESSIONS)
    )
    rows = list((await session.execute(statement)).scalars().all())
    return tuple(
        RecentSession(
            session_id=str(row.id),
            kind=row.kind,
            scenario=row.scenario,
            started_at=row.started_at,
        )
        for row in rows
    )


def session_topics(sessions: tuple[RecentSession, ...]) -> tuple[str, ...]:
    """Topics of the last 4/3/2 rounds (``voice_sessions.scenario`` when set)."""
    topics: list[str] = []
    for item in sessions:
        topic = " ".join(str(item.scenario or "").split())
        if topic and topic not in topics:
            topics.append(topic)
    return tuple(topics)


async def recent_topics(
    session: AsyncSession, user_id: int, *, now: datetime | None = None
) -> tuple[str, ...]:
    """Work themes mined into the card bank, newest first (topic interleaving)."""
    instant = now or utcnow()
    since = instant - timedelta(days=RECENT_CARD_DAYS)
    statement = (
        select(SpokenCard.tags)
        .where(
            SpokenCard.user_id == user_id,
            SpokenCard.status.in_(("proposed", "active")),
            SpokenCard.created_at >= since,
        )
        .order_by(SpokenCard.created_at.desc(), SpokenCard.id.asc())
        .limit(MAX_RECENT_CARDS)
    )
    topics: list[str] = []
    for tags in (await session.execute(statement)).scalars().all():
        if not isinstance(tags, list):
            continue
        for tag in tags:
            clean = " ".join(str(tag or "").split())
            if clean and clean not in topics:
                topics.append(clean)
    return tuple(topics)


async def fluency_snapshot(
    session: AsyncSession, user_id: int
) -> FluencySnapshot:
    """Average fluency metrics of the last sessions, with a verbatim fallback.

    The insights of T3.5 carry the four metrics of §4.1 (already averaged by the
    synthesizer over the session). When no insight exists yet, the verbatim
    columns of the learner turns are averaged instead; the filler rate is only
    available from the insights, so it stays ``None`` in the fallback.
    """
    statement = (
        select(SessionInsight)
        .join(VoiceSession, VoiceSession.id == SessionInsight.session_id)
        .where(VoiceSession.user_id == user_id)
        .order_by(SessionInsight.created_at.desc(), SessionInsight.id.asc())
        .limit(MAX_INSIGHTS)
    )
    rows = list((await session.execute(statement)).scalars().all())
    wpm: list[float] = []
    fillers: list[float] = []
    runs: list[float] = []
    pauses: list[float] = []
    for row in rows:
        metrics = _insight_metrics(row.insights_json)
        _append_float(wpm, metrics.get("wpm"))
        _append_float(fillers, metrics.get("fillers_per_100w"))
        _append_float(runs, metrics.get("mean_length_run"))
        _append_float(pauses, metrics.get("long_pauses"))
    if wpm or fillers or runs:
        return FluencySnapshot(
            wpm=_mean(wpm),
            fillers_per_100w=_mean(fillers),
            mean_length_run=_mean(runs),
            long_pauses=_mean(pauses),
            samples=len(rows),
        )
    utterance_statement = (
        select(Utterance.wpm, Utterance.mean_length_run)
        .where(
            Utterance.user_id == user_id,
            Utterance.speaker == "learner",
            Utterance.wpm.is_not(None),
        )
        .order_by(Utterance.created_at.desc(), Utterance.id.asc())
        .limit(MAX_UTTERANCES)
    )
    utterance_rows = list((await session.execute(utterance_statement)).all())
    return FluencySnapshot(
        wpm=_mean([float(row[0]) for row in utterance_rows if row[0] is not None]),
        mean_length_run=_mean(
            [float(row[1]) for row in utterance_rows if row[1] is not None]
        ),
        samples=len(utterance_rows),
    )


def _insight_metrics(insights_json: Any) -> dict[str, Any]:
    if not isinstance(insights_json, dict):
        return {}
    metrics = insights_json.get("fluency_metrics")
    return dict(metrics) if isinstance(metrics, dict) else {}


def _append_float(target: list[float], value: Any) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return
    target.append(float(value))


def _mean(values: list[float]) -> float | None:
    if not values:
        return None
    return round(sum(values) / len(values), 1)


async def plan_history(
    session: AsyncSession, user_id: int, *, day: date
) -> tuple[HistoryItem, ...]:
    """Items of the previous plans, feeding the "2 days in a row" rotation."""
    start = day - timedelta(days=MAX_HISTORY_DAYS)
    statement = (
        select(DailyPlan)
        .where(DailyPlan.user_id == user_id, DailyPlan.day >= start, DailyPlan.day < day)
        .order_by(DailyPlan.day.desc())
    )
    rows = list((await session.execute(statement)).scalars().all())
    items: list[HistoryItem] = []
    for row in rows:
        plan = row.plan_json if isinstance(row.plan_json, dict) else {}
        raw_items = plan.get("items")
        if not isinstance(raw_items, list):
            continue
        for raw in raw_items:
            if not isinstance(raw, dict):
                continue
            activity = str(raw.get("activity") or "")
            key = str(raw.get("key") or f"{activity}:{raw.get('slot_id') or ''}")
            if activity:
                items.append(HistoryItem(day=row.day, activity=activity, key=key))
    return tuple(items)


def scenario_catalog() -> tuple[Scenario, ...]:
    """Role-play scenarios of ``content/scenarios/pragmatics.yaml`` (read-only).

    Only the display fields are parsed here (id, speech act, title, persona); the
    full contract check of the catalog belongs to ``scripts/lint_content.py`` and
    to :mod:`app.ext.tutor.personas`, which imports ``llm_router`` at module load
    — and planning must keep working in a checkout that has no router installed.
    A malformed catalog degrades to "no scenario" instead of failing the day.
    """
    try:
        raw = ext_config.read_yaml(SCENARIOS_PATH)
    except Exception as error:  # noqa: BLE001 - a missing catalog must not break the day
        logger.warning("planner: the scenario catalog is unavailable: %s", error)
        return ()
    labels: dict[str, str] = {}
    for act in raw.get("speech_acts") or []:
        if isinstance(act, dict) and act.get("id"):
            labels[str(act["id"])] = str(act.get("label_pt") or act["id"])
    catalog: list[Scenario] = []
    for item in raw.get("scenarios") or []:
        if not isinstance(item, dict):
            continue
        scenario_id = str(item.get("id") or "")
        title = str(item.get("title") or "")
        speech_act = str(item.get("speech_act") or "")
        if not scenario_id or not title or not speech_act:
            continue
        catalog.append(
            Scenario(
                scenario_id=scenario_id,
                speech_act=speech_act,
                act_label_pt=labels.get(speech_act, speech_act),
                title=title,
                persona=str(item.get("persona") or ""),
            )
        )
    return tuple(catalog)


async def gather_context(
    session: AsyncSession,
    user_id: int,
    *,
    day: date,
    config: PlanConfig,
    now: datetime | None = None,
) -> PlanContext:
    """Read everything the deterministic core needs for ``day``."""
    instant = now or utcnow()
    due_words, new_words = await word_counts(session, user_id, now=instant)
    week_start = adherence.week_start_for(day)
    weak = await weak_nodes(session, user_id)
    pending = await pending_activities(session, user_id)
    sessions = await recent_sessions(session, user_id, now=instant)
    topics = await recent_topics(session, user_id, now=instant)
    history = await plan_history(session, user_id, day=day)
    fluency = await fluency_snapshot(session, user_id)
    week_minutes = await adherence.window_minutes(
        session,
        user_id,
        start=week_start,
        end=day + timedelta(days=1),
        now=instant,
    )
    weekday = day.weekday()
    return PlanContext(
        day=day,
        minutes=config.minutes,
        shares=dict(config.shares),
        tolerance_pp=config.tolerance_pp,
        mastered_threshold=config.mastered_threshold,
        wpm_floor=config.wpm_floor,
        filler_ceiling=config.filler_ceiling,
        human_day=config.is_human_day(weekday),
        human_focus_pt=config.focus_for(weekday),
        due_cards=await due_card_count(session, user_id, now=instant),
        new_cards=await next_new_count(session, user_id, now=instant),
        due_words=due_words,
        new_words=new_words,
        weak_nodes=weak,
        pending_activities=pending,
        recent_sessions=sessions,
        recent_topics=topics,
        recent_432_topics=session_topics(sessions),
        history=history,
        week_minutes=week_minutes,
        fluency=fluency,
        scenarios=scenario_catalog(),
    )


__all__ = [
    "MAX_HISTORY_DAYS",
    "MAX_PENDING_ACTIVITIES",
    "MAX_RECENT_CARDS",
    "MAX_RECENT_SESSIONS",
    "MAX_WEAK_NODES",
    "RECENT_CARD_DAYS",
    "RECENT_SESSION_DAYS",
    "due_card_count",
    "fluency_snapshot",
    "gather_context",
    "pending_activities",
    "plan_history",
    "recent_sessions",
    "recent_topics",
    "scenario_catalog",
    "session_topics",
    "weak_nodes",
    "word_counts",
]

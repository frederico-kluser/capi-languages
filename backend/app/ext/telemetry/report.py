"""Aggregated cost, cap and latency report (ROADMAP T2.3, §3.7 ``GET /usage``).

This module is the *service* behind both consumers of the report:

* ``GET /api/ext/usage`` (:mod:`app.ext.api.usage`), which serialises the models
  below for the browser;
* ``scripts/usage_report.py``, the CLI that prints the same numbers for the local
  SQLite/Postgres database.

It answers the four questions of the T2.3 acceptance criteria: cost per day, cost
per provider, the share of the monthly cap already spent, and **BRL per hour of
active speaking time** (``EP_FX_BRL_PER_USD``).  Active speaking time is the sum
of the learner's ``ep.utterances.duration_ms`` inside the window — the only
honest definition available: tutor audio and silence are not speaking practice.

The report contains metrics only: no transcript, no audio, no prompt text
(§3.5, task constraint).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core.clock import utcnow
from app.ext.db.models import ProviderUsage, Utterance, VoiceSession
from app.ext.db.session import session_scope
from app.ext.telemetry import budget
from app.ext.telemetry.spans import VoiceSpan, latency_report

#: Default window of the report (days), matching ``--days 30`` of the CLI.
DEFAULT_DAYS = 30


class UsageWindow(BaseModel):
    """Closed window covered by the report, in UTC calendar days."""

    days: int
    from_utc: datetime
    to_utc: datetime


class UsageTotals(BaseModel):
    """Everything spent inside the window."""

    cost_usd: float
    records: int
    units: dict[str, float]


class DayUsage(BaseModel):
    """Cost of one UTC day (zero-filled, so charts have no gaps)."""

    day: date
    cost_usd: float
    records: int


class ProviderUsageBucket(BaseModel):
    """Cost of one ``provider``/``model`` pair inside the window."""

    provider: str
    model: str
    cost_usd: float
    records: int
    units: dict[str, float]


class ProfileUsageBucket(BaseModel):
    """Cost per provider profile (``voice_fast``, ``stt_stream``…)."""

    profile: str
    cost_usd: float
    records: int


class BudgetReport(BaseModel):
    """Month-to-date state of the monthly cap (§2.5)."""

    cap_usd: float
    spent_usd: float
    ratio: float
    state: str
    alert_threshold: float
    month_start: datetime
    remaining_usd: float


class SpeakingReport(BaseModel):
    """Active speaking time of the learner inside the window."""

    active_seconds: float
    active_hours: float


class LatencyBucket(BaseModel):
    """p50/p95 of one span kind in one voice mode (A = cascade, B = realtime)."""

    count: int
    p50_ms: float
    p95_ms: float
    mean_ms: float
    min_ms: float
    max_ms: float


class UsageReport(BaseModel):
    """The T2.3 report: cost per day/provider, cap share, BRL per speaking hour."""

    window: UsageWindow
    totals: UsageTotals
    by_day: list[DayUsage]
    by_provider: list[ProviderUsageBucket]
    by_profile: list[ProfileUsageBucket]
    cap: BudgetReport
    fx_brl_per_usd: float
    cost_brl_total: float
    speaking: SpeakingReport
    cost_brl_per_hour: float | None
    latency: dict[str, dict[str, LatencyBucket]]


def _utc(instant: datetime | None) -> datetime:
    if instant is None:
        return utcnow()
    if instant.tzinfo is None:
        return instant.replace(tzinfo=UTC)
    return instant.astimezone(UTC)


async def _load_rows(
    session: AsyncSession,
    *,
    from_utc: datetime,
    to_utc: datetime,
    user_id: int | None,
) -> list[ProviderUsage]:
    """Usage rows of the window; ``user_id`` scopes them through their session."""
    statement = select(ProviderUsage).where(
        ProviderUsage.ts >= from_utc, ProviderUsage.ts <= to_utc
    )
    if user_id is not None:
        statement = statement.join(
            VoiceSession, VoiceSession.id == ProviderUsage.session_id
        ).where(VoiceSession.user_id == user_id)
    result = await session.execute(statement)
    return list(result.scalars().all())


async def _active_speaking_seconds(
    session: AsyncSession,
    *,
    from_utc: datetime,
    to_utc: datetime,
    user_id: int | None,
) -> float:
    """Sum of the learner's utterance durations in the window, in seconds."""
    statement = select(func.coalesce(func.sum(Utterance.duration_ms), 0)).where(
        Utterance.speaker == "learner",
        Utterance.created_at >= from_utc,
        Utterance.created_at <= to_utc,
    )
    if user_id is not None:
        statement = statement.where(Utterance.user_id == user_id)
    value = (await session.execute(statement)).scalar_one()
    return float(value or 0) / 1000.0


def _as_utc(instant: datetime) -> datetime:
    return instant.replace(tzinfo=UTC) if instant.tzinfo is None else instant.astimezone(UTC)


async def build_usage_report(
    *,
    days: int = DEFAULT_DAYS,
    user_id: int | None = None,
    session: AsyncSession | None = None,
    now: datetime | None = None,
    fx_brl_per_usd: float | None = None,
    spans: Iterable[VoiceSpan] | None = None,
) -> UsageReport:
    """Build the T2.3 report (ROADMAP §3.7 ``GET /usage``).

    ``user_id`` keeps the report per-user: usage rows are attributed to a learner
    through ``provider_usage.session_id`` → ``ep.voice_sessions.user_id``
    (ADR-014: integer user ids).  Rows with no session (cluster-wide jobs) belong
    to nobody and are therefore excluded from a scoped report.

    ``spans`` defaults to the in-process span ring
    (:mod:`app.ext.telemetry.spans`); ``fx_brl_per_usd`` defaults to
    ``EP_FX_BRL_PER_USD`` over ``providers.yaml``.
    """
    window_days = int(days)
    if window_days < 1:
        raise ValueError(f"days must be >= 1, got {days!r}")
    instant = _utc(now)
    from_utc = datetime.combine(
        instant.date() - timedelta(days=window_days - 1), time.min, tzinfo=UTC
    )
    to_utc = instant
    fx = float(fx_brl_per_usd) if fx_brl_per_usd is not None else budget.fx_brl_per_usd()

    if session is not None:
        return await _aggregate(
            session,
            days=window_days,
            from_utc=from_utc,
            to_utc=to_utc,
            user_id=user_id,
            now=instant,
            fx=fx,
            spans=spans,
        )
    async with session_scope() as owned:
        return await _aggregate(
            owned,
            days=window_days,
            from_utc=from_utc,
            to_utc=to_utc,
            user_id=user_id,
            now=instant,
            fx=fx,
            spans=spans,
        )


async def _aggregate(
    session: AsyncSession,
    *,
    days: int,
    from_utc: datetime,
    to_utc: datetime,
    user_id: int | None,
    now: datetime,
    fx: float,
    spans: Iterable[VoiceSpan] | None,
) -> UsageReport:
    rows = await _load_rows(session, from_utc=from_utc, to_utc=to_utc, user_id=user_id)
    active_seconds = await _active_speaking_seconds(
        session, from_utc=from_utc, to_utc=to_utc, user_id=user_id
    )
    state = await budget.budget_state(session=session, now=now)

    total_cost = 0.0
    total_units: dict[str, float] = {}
    days_cost: dict[date, list[float]] = {}
    providers: dict[tuple[str, str], float] = {}
    provider_records: dict[tuple[str, str], int] = {}
    provider_units: dict[tuple[str, str], dict[str, float]] = {}
    profiles: dict[str, float] = {}
    profile_records: dict[str, int] = {}

    for row in rows:
        cost = float(row.cost_usd or 0.0)
        quantity = float(row.qty or 0.0)
        total_cost += cost
        total_units[row.unit] = total_units.get(row.unit, 0.0) + quantity

        day = _as_utc(row.ts).date()
        bucket = days_cost.setdefault(day, [0.0, 0.0])
        bucket[0] += cost
        bucket[1] += 1

        key = (row.provider, row.model)
        providers[key] = providers.get(key, 0.0) + cost
        provider_records[key] = provider_records.get(key, 0) + 1
        units = provider_units.setdefault(key, {})
        units[row.unit] = units.get(row.unit, 0.0) + quantity

        profile = row.profile or ""
        profiles[profile] = profiles.get(profile, 0.0) + cost
        profile_records[profile] = profile_records.get(profile, 0) + 1

    by_day = [
        DayUsage(
            day=day,
            cost_usd=round(days_cost.get(day, [0.0, 0.0])[0], 6),
            records=int(days_cost.get(day, [0.0, 0.0])[1]),
        )
        for day in (
            from_utc.date() + timedelta(days=offset) for offset in range(days)
        )
    ]
    by_provider = [
        ProviderUsageBucket(
            provider=provider,
            model=model,
            cost_usd=round(cost, 6),
            records=provider_records[(provider, model)],
            units={
                unit: round(value, 6)
                for unit, value in sorted(provider_units[(provider, model)].items())
            },
        )
        for (provider, model), cost in sorted(
            providers.items(), key=lambda item: (-item[1], item[0])
        )
    ]
    by_profile = [
        ProfileUsageBucket(
            profile=profile, cost_usd=round(cost, 6), records=profile_records[profile]
        )
        for profile, cost in sorted(profiles.items(), key=lambda item: (-item[1], item[0]))
    ]

    cost_brl_total = round(total_cost * fx, 6)
    active_hours = round(active_seconds / 3600.0, 6)
    cost_brl_per_hour = (
        round(cost_brl_total / active_hours, 6) if active_hours > 0 else None
    )
    latency = {
        mode: {
            kind: LatencyBucket.model_validate(summary.to_dict())
            for kind, summary in per_kind.items()
        }
        for mode, per_kind in latency_report(spans).items()
    }

    return UsageReport(
        window=UsageWindow(days=days, from_utc=from_utc, to_utc=to_utc),
        totals=UsageTotals(
            cost_usd=round(total_cost, 6),
            records=len(rows),
            units={unit: round(value, 6) for unit, value in sorted(total_units.items())},
        ),
        by_day=by_day,
        by_provider=by_provider,
        by_profile=by_profile,
        cap=BudgetReport(
            cap_usd=state.cap_usd,
            spent_usd=round(state.spent_usd, 6),
            ratio=round(state.ratio, 6),
            state=state.state,
            alert_threshold=state.alert_threshold,
            month_start=state.month_start,
            remaining_usd=round(state.remaining_usd, 6),
        ),
        fx_brl_per_usd=fx,
        cost_brl_total=cost_brl_total,
        speaking=SpeakingReport(
            active_seconds=round(active_seconds, 3), active_hours=active_hours
        ),
        cost_brl_per_hour=cost_brl_per_hour,
        latency=latency,
    )


def report_as_json(report: UsageReport) -> str:
    """Serialise a report exactly as the HTTP endpoint returns it."""
    return report.model_dump_json(indent=2)


__all__ = [
    "DEFAULT_DAYS",
    "BudgetReport",
    "DayUsage",
    "LatencyBucket",
    "ProfileUsageBucket",
    "ProviderUsageBucket",
    "SpeakingReport",
    "UsageReport",
    "UsageTotals",
    "UsageWindow",
    "build_usage_report",
    "report_as_json",
]

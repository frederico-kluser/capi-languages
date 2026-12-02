"""``/api/ext/progress`` — evidence-based evolution panel (ROADMAP §7 T8.2).

One read model for the whole "Evolução" screen.  Everything it shows comes from
the ``ep`` evidence, never from a stored summary that could disagree with it:

* **CEFR history** — the weekly ``ep.cefr_snapshots`` rows: the five sub-scores,
  the PB→EN interference index, WPM, MLR and fillers/100 (T7.2's job writes them
  with anchored evidence; the panel only reads the series);
* **FSRS real vs target** — the appended ``ep.spoken_review_logs`` (a rating
  above *Again* counts as recall) against the mean ``desired_retention`` of the
  reviewed cards;
* **time per pillar** — T7.1's measured Four Strands minutes, bucketed per week;
* **cost in BRL per speaking hour** — ``ep.provider_usage`` attributed through the
  learner's sessions (the T2.3 definition), with the canonical FX rate;
* **Confidence Trend** — the moving average of the last
  :data:`CONFIDENCE_WINDOW` sentences, computed from the measured word-level ASR
  confidence of ``ep.utterances.words_json`` (visual idea from EchoWise, MIT —
  see ``THIRD_PARTY_NOTICES.txt`` block [4]);
* **baseline (H1) vs re-recordings (H6)** — the human-session uploads explicitly
  labelled as baseline/recheck, side by side with their audio and measured
  metrics;
* **word bank evolution** — the three §4.5 mastery tiers replayed week by week
  from ``ep.word_review_logs`` with the FSRS-6 scheduler, plus T4.6's records and
  a link to the ranking screen;
* **monthly audit** — the fusion text T8.2's monthly job stores in
  ``ep.cefr_snapshots.fusion_audit_md`` (data, not documentation);
* **what worsened** — the last comparable pair of weeks, with improvements and
  regressions shown at the same weight and a short PT summary of the change.

The only extra route is ``GET /progress/cefr.csv``: T7.2 already owns the CSV
export of the snapshot series, so the panel exposes the same bytes instead of
implementing a second serializer.
"""

from __future__ import annotations

import logging
import unicodedata
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Final

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.api.deps import CurrentUser, current_user
from app.ext.api.plan import AdherenceOut, adherence_out
from app.ext.cefr import audit as cefr_audit
from app.ext.cefr import snapshot as weekly_cefr
from app.ext.core import config as ext_config
from app.ext.core.clock import utcnow
from app.ext.db.models import (
    CefrSnapshot,
    ProviderUsage,
    SessionInsight,
    SpokenCard,
    SpokenReviewLog,
    Utterance,
    VoiceSession,
    Word,
    WordReviewLog,
)
from app.ext.db.session import session_scope
from app.ext.integrations.human.manifest import (
    HumanManifest,
    HumanManifestStore,
    get_manifest_store,
)
from app.ext.planner import adherence as planner_adherence
from app.ext.planner import service as planner_service
from app.ext.planner.contracts import STRANDS
from app.ext.srs import cards as srs_cards
from app.ext.srs.scheduler import (
    build_scheduler,
    load_active_parameters,
    load_srs_config,
    schedule,
    to_rating,
)
from app.ext.telemetry import budget
from app.ext.tts.cache import TTSStore, build_store
from app.ext.words import ranking as word_ranking
from app.ext.words.ranking import tier_for
from app.ext.words.selection import load_config as load_word_config

logger = logging.getLogger(__name__)

router = APIRouter(tags=["ext:progress"])

#: Default window of the panel, in ISO weeks.
WEEKS_DEFAULT: Final = 12

#: Hard cap of the window (one year of weekly samples).
WEEKS_MAX: Final = 52

#: EchoWise's definition: the moving average of the last 5 sentences.
CONFIDENCE_WINDOW: Final = 5

#: Points sent to the chart (the most recent utterances of the window).
CONFIDENCE_MAX_POINTS: Final = 200

#: Days of the FSRS due forecast.
FORECAST_DAYS: Final = 7

#: Sessions listed by the "recent sessions" block.
RECENT_SESSIONS: Final = 5

#: Human sessions inspected for the baseline/recheck comparison.
BASELINE_SESSIONS: Final = 60

#: Canonical CEFR bands (``ep.cefr_snapshots`` columns, §3.5).
CEFR_LEVELS: tuple[str, ...] = ("A0", "A1", "A2", "B1", "B2", "C1", "C2")

#: Numeric position of each band, used by the "what changed" deltas.
CEFR_NUMBER: dict[str, int] = {band: index for index, band in enumerate(CEFR_LEVELS)}

#: Link to the T4.6 ranking screen (the words block points at it).
RANKING_HREF: Final = "/words/ranking"

#: Folded labels that mark a human upload as the H1 baseline / an H6 recheck.
BASELINE_TOKENS: Final[tuple[str, ...]] = ("baseline", "h1")
RECHECK_TOKENS: Final[tuple[str, ...]] = ("recheck", "h6", "regrav", "re-grav", "retake")

#: Process-wide object store used to sign baseline audio (tests inject theirs).
_audio_store: TTSStore | None = None


class ProgressConfigError(ValueError):
    """``flags.yaml['progress']`` is malformed."""


@dataclass(frozen=True, slots=True)
class ProgressConfig:
    """Configuration of the panel (``flags.yaml['progress']``)."""

    baseline_tokens: tuple[str, ...] = BASELINE_TOKENS
    recheck_tokens: tuple[str, ...] = RECHECK_TOKENS


def _token_list(value: Any, *, where: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or not value:
        raise ProgressConfigError(f"{where} must be a non-empty list of strings")
    tokens: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise ProgressConfigError(f"{where}[{index}] must be a non-empty string")
        tokens.append(item.strip())
    return tuple(tokens)


def load_progress_config(flags_data: Mapping[str, Any] | None = None) -> ProgressConfig:
    """Read ``flags.yaml['progress']`` with the documented fallbacks."""
    data = flags_data if flags_data is not None else ext_config.flags()
    block = data.get("progress")
    fallback = ProgressConfig()
    if block is None:
        return fallback
    if not isinstance(block, Mapping):
        raise ProgressConfigError(f"flags.yaml['progress'] must be a mapping, got {block!r}")
    baseline = block.get("baseline")
    if baseline is None:
        return fallback
    if not isinstance(baseline, Mapping):
        raise ProgressConfigError(
            f"flags.yaml['progress']['baseline'] must be a mapping, got {baseline!r}"
        )
    return ProgressConfig(
        baseline_tokens=_token_list(
            baseline.get("tokens", fallback.baseline_tokens),
            where="'progress.baseline.tokens'",
        ),
        recheck_tokens=_token_list(
            baseline.get("recheck_tokens", fallback.recheck_tokens),
            where="'progress.baseline.recheck_tokens'",
        ),
    )


def get_audio_store() -> TTSStore:
    """The process-wide store: MinIO in production, memory in tests (§3.9)."""
    global _audio_store
    if _audio_store is None:
        _audio_store = build_store()
    return _audio_store


def set_audio_store(store: TTSStore | None) -> None:
    """Override the process-wide audio store (tests and the worker entrypoint)."""
    global _audio_store
    _audio_store = store


# --------------------------------------------------------------------------- #
# Wire models
# --------------------------------------------------------------------------- #
class ProgressWindowOut(BaseModel):
    """The ISO weeks the panel covers."""

    weeks: int
    from_week: date
    to_week: date
    confidence_window: int


class WeekFluencyOut(BaseModel):
    """Measured fluency aggregates of one week."""

    wpm: float | None = None
    mean_length_run: float | None = None
    filler_rate_per_100w: float | None = None


class WeekCefrOut(BaseModel):
    """The five CEFR axes of one weekly snapshot."""

    pron: str | None = None
    fluency: str | None = None
    grammar: str | None = None
    vocab: str | None = None
    coherence: str | None = None


class WeekFsrsOut(BaseModel):
    """Reviews of one week: the recalled share against the cards' target."""

    reviews: int
    retention: float | None = None
    target: float | None = None


class WeekCostOut(BaseModel):
    """Cost of one week and its BRL per speaking hour."""

    cost_usd: float
    cost_brl_per_hour: float | None = None
    speaking_minutes: float


class WeekPointOut(BaseModel):
    """One ISO week of the evolution series."""

    week_start: date
    has_data: bool
    source: str | None = None
    sessions: int
    spoken_words: int
    cefr: WeekCefrOut
    fluency: WeekFluencyOut
    interference_index: float | None = None
    fsrs: WeekFsrsOut
    cost: WeekCostOut
    pillars: dict[str, float] = Field(default_factory=dict)


class ConfidencePointOut(BaseModel):
    """One sentence of the Confidence Trend (moving average, not a single turn)."""

    at: datetime
    value: float
    sentences: int


class ConfidenceTrendOut(BaseModel):
    """Moving average of the last ``window`` sentences (EchoWise, MIT)."""

    window: int
    available: bool
    points: list[ConfidencePointOut] = Field(default_factory=list)
    note_pt: str


class DeltaOut(BaseModel):
    """One metric of the last comparable pair of weeks."""

    metric: str
    label_pt: str
    unit: str | None = None
    before: float | None = None
    after: float | None = None
    change: float | None = None
    direction: str


class ChangesOut(BaseModel):
    """What improved, what worsened and what stayed stable (same weight)."""

    from_week: date | None = None
    to_week: date | None = None
    improved: list[DeltaOut] = Field(default_factory=list)
    worsened: list[DeltaOut] = Field(default_factory=list)
    stable: list[DeltaOut] = Field(default_factory=list)
    summary_pt: list[str] = Field(default_factory=list)


class ForecastDayOut(BaseModel):
    """Due items of one day of the FSRS forecast."""

    day: date
    spoken_cards: int
    words: int


class FsrsOut(BaseModel):
    """FSRS load: due now, next seven days and real vs target retention."""

    due_now_spoken: int
    due_now_words: int
    new_words: int
    reviews: int
    retention: float | None = None
    target_retention: float
    forecast: list[ForecastDayOut] = Field(default_factory=list)


class WordTierPointOut(BaseModel):
    """Mastery tiers of the bank at the end of one week (§4.5)."""

    week_start: date
    mastered: int
    consolidating: int
    learning: int
    new: int


class WordRecordsOut(BaseModel):
    """T4.6 personal records."""

    sessions: int
    words_correct: int
    minutes_played: float
    words_per_minute: float | None = None
    best_streak: int
    median_rt_ms: int | None = None


class WordsOut(BaseModel):
    """Word-bank evolution, records and the link to the ranking screen."""

    counts: dict[str, int] = Field(default_factory=dict)
    history: list[WordTierPointOut] = Field(default_factory=list)
    records: WordRecordsOut
    ranking_href: str = RANKING_HREF
    note_pt: str


class BaselineMetricsOut(BaseModel):
    """Measured metrics of one baseline/recheck sample."""

    words: int
    wpm: float | None = None
    mean_length_run: float | None = None
    filler_rate_per_100w: float | None = None
    long_pauses: int
    duration_seconds: float


class BaselineSampleOut(BaseModel):
    """One labelled H1/H6 recording with its audio and metrics."""

    label: str
    cycle: str
    session_id: str
    captured_at: datetime | None = None
    audio_url: str | None = None
    metrics: BaselineMetricsOut


class BaselineOut(BaseModel):
    """Baseline (H1) vs re-recordings (H6), side by side."""

    available: bool
    samples: list[BaselineSampleOut] = Field(default_factory=list)
    hint_pt: str


class MonthlyAuditOut(BaseModel):
    """The monthly multimodal audit stored in ``fusion_audit_md``."""

    available: bool
    month: str | None = None
    snapshot_week_start: date | None = None
    fusion_audit_md: str | None = None
    hint_pt: str


class RecentSessionOut(BaseModel):
    """One recent session with its measured totals and latest insights."""

    session_id: str
    kind: str
    scenario: str | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    learner_turns: int
    spoken_words: int
    wpm: float | None = None
    mean_length_run: float | None = None
    filler_rate_per_100w: float | None = None
    insights_summary_pt: str | None = None
    next_session_focus: list[str] = Field(default_factory=list)


class ProgressTotalsOut(BaseModel):
    """Aggregates of the whole window (the header of the screen)."""

    weeks: int
    sessions: int
    spoken_words: int
    reviews: int
    cost_usd: float
    cost_brl_per_hour: float | None = None
    practice_minutes: float


class ProgressOut(BaseModel):
    """The whole evidence-based evolution panel."""

    generated_at: datetime
    window: ProgressWindowOut
    weeks: list[WeekPointOut]
    latest_week: WeekPointOut | None = None
    changes: ChangesOut
    confidence_trend: ConfidenceTrendOut
    fsrs: FsrsOut
    words: WordsOut
    baseline: BaselineOut
    audit: MonthlyAuditOut
    recent_sessions: list[RecentSessionOut]
    adherence: AdherenceOut | None = None
    totals: ProgressTotalsOut
    unavailable: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return None


def _round(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(float(value), digits)


def _week_start_of(day: date) -> date:
    return weekly_cefr.week_start_of(day)


def _window(weeks: int, now: datetime) -> tuple[list[date], datetime, datetime]:
    """The ISO weeks of the window (ascending) and its UTC bounds."""
    current = _week_start_of(now.date())
    starts = [current - timedelta(days=weekly_cefr.WEEK_DAYS * (weeks - 1 - index)) for index in range(weeks)]
    start = datetime.combine(starts[0], time.min, tzinfo=UTC)
    end = datetime.combine(current + timedelta(days=weekly_cefr.WEEK_DAYS), time.min, tzinfo=UTC)
    return starts, start, end


def _fold(value: str) -> str:
    """Casefold and strip accents, for matching the human-session labels."""
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(char for char in decomposed if not unicodedata.combining(char)).casefold()


def _object_key(audio_s3_uri: str | None) -> str | None:
    """Object key of a stored turn: accepts ``s3://bucket/key`` and a bare key."""
    if not audio_s3_uri:
        return None
    text = str(audio_s3_uri).strip()
    if not text:
        return None
    if text.startswith("s3://"):
        _, _, key = text[len("s3://") :].partition("/")
        return key or None
    return text


async def _sign_audio(
    audio_s3_uri: str | None, *, store: TTSStore | None = None
) -> str | None:
    """Signed URL of one stored turn; ``None`` when there is no audio to play."""
    key = _object_key(audio_s3_uri)
    if key is None:
        return None
    try:
        return await (store or get_audio_store()).signed_url(key)
    except Exception as error:  # noqa: BLE001 - a missing clip never breaks the panel
        logger.warning("could not sign the audio %r: %s", key, error)
        return None


def _turn_metrics(rows: Sequence[Utterance]) -> dict[str, Any]:
    """Measured aggregates of a set of learner turns (weekly-job definitions)."""
    samples = [row for row in rows if str(row.transcript_verbatim or "").strip()]
    words = sum(weekly_cefr._words_of(row) for row in samples)
    fillers = sum(weekly_cefr._fillers_of(row) for row in samples)
    duration_ms = sum(
        value for value in (weekly_cefr._duration_of(row) for row in samples) if value
    )
    wpm: float | None = None
    if duration_ms > 0:
        timed_words = sum(
            weekly_cefr._words_of(row) for row in samples if weekly_cefr._duration_of(row)
        )
        wpm = timed_words / (duration_ms / 60_000.0)
    else:
        weighted: list[tuple[float, int]] = []
        for row in samples:
            value = weekly_cefr._metric_float(row.wpm)
            if value is not None:
                weighted.append((value, weekly_cefr._words_of(row)))
        if weighted:
            wpm = sum(value * weight for value, weight in weighted) / sum(
                weight for _, weight in weighted
            )
    mlr_values: list[tuple[float, int]] = []
    for row in samples:
        value = weekly_cefr._metric_float(row.mean_length_run)
        if value is not None:
            mlr_values.append((value, weekly_cefr._words_of(row)))
    mean_length_run: float | None = None
    if mlr_values:
        mean_length_run = sum(value * weight for value, weight in mlr_values) / sum(
            weight for _, weight in mlr_values
        )
    return {
        "turns": len(samples),
        "words": words,
        "fillers": fillers,
        "duration_ms": duration_ms,
        "wpm": _round(wpm),
        "mean_length_run": _round(mean_length_run),
        "filler_rate_per_100w": _round(100.0 * fillers / words if words else None),
        "long_pauses": sum(int(row.long_pause_count or 0) for row in samples),
    }


# --------------------------------------------------------------------------- #
# Loaders
# --------------------------------------------------------------------------- #
async def load_snapshots(
    session: AsyncSession, user_id: int, start: date, end: date
) -> dict[date, CefrSnapshot]:
    """The weekly snapshot rows of the window, indexed by week start."""
    rows = (
        (
            await session.execute(
                select(CefrSnapshot)
                .where(
                    CefrSnapshot.user_id == int(user_id),
                    CefrSnapshot.week_start >= start,
                    CefrSnapshot.week_start < end,
                )
                .order_by(CefrSnapshot.week_start.asc())
            )
        )
        .scalars()
        .all()
    )
    return {row.week_start: row for row in rows}


async def load_pillar_minutes(
    session: AsyncSession,
    user_id: int,
    week_starts: Sequence[date],
    *,
    now: datetime | None = None,
) -> dict[date, dict[str, float]]:
    """Measured Four Strands minutes of every week (T7.1's ``records_between``)."""
    if not week_starts:
        return {}
    last_end = week_starts[-1] + timedelta(days=weekly_cefr.WEEK_DAYS)
    records = await planner_adherence.records_between(
        session,
        int(user_id),
        start=week_starts[0],
        end=last_end,
        now=now,
    )
    weekly: dict[date, dict[str, float]] = {
        start: {strand: 0.0 for strand in STRANDS} for start in week_starts
    }
    for day, record in records.items():
        bucket = weekly.get(_week_start_of(day))
        if bucket is None:
            continue
        for strand in STRANDS:
            bucket[strand] += float(record.minutes.get(strand, 0.0))
    return {
        start: {strand: round(minutes, 1) for strand, minutes in values.items()}
        for start, values in weekly.items()
    }


async def load_fsrs_weekly(
    session: AsyncSession, user_id: int, start: datetime, end: datetime
) -> dict[date, dict[str, Any]]:
    """Reviews per week: real recalled share and the cards' mean target."""
    rows = (
        await session.execute(
            select(
                SpokenReviewLog.review_datetime_utc,
                SpokenReviewLog.rating,
                SpokenCard.desired_retention,
            )
            .join(SpokenCard, SpokenCard.id == SpokenReviewLog.card_id)
            .where(
                SpokenReviewLog.user_id == int(user_id),
                SpokenReviewLog.review_datetime_utc >= start,
                SpokenReviewLog.review_datetime_utc < end,
            )
        )
    ).all()
    collected: dict[date, dict[str, Any]] = {}
    for reviewed_at, rating, retention in rows:
        instant = _utc(reviewed_at)
        if instant is None:
            continue
        bucket = collected.setdefault(
            _week_start_of(instant.date()), {"reviews": 0, "recalled": 0, "targets": []}
        )
        bucket["reviews"] += 1
        if int(rating) > 1:
            bucket["recalled"] += 1
        target = _float(retention)
        if target is not None:
            bucket["targets"].append(target)
    return collected


async def load_cost_weekly(
    session: AsyncSession, user_id: int, start: datetime, end: datetime
) -> dict[date, dict[str, Any]]:
    """Cost, speaking minutes and BRL per speaking hour of every week."""
    usage = (
        await session.execute(
            select(ProviderUsage.ts, ProviderUsage.cost_usd)
            .join(VoiceSession, VoiceSession.id == ProviderUsage.session_id)
            .where(
                VoiceSession.user_id == int(user_id),
                ProviderUsage.ts >= start,
                ProviderUsage.ts < end,
            )
        )
    ).all()
    durations = (
        await session.execute(
            select(Utterance.created_at, Utterance.duration_ms).where(
                Utterance.user_id == int(user_id),
                Utterance.speaker == "learner",
                Utterance.created_at >= start,
                Utterance.created_at < end,
            )
        )
    ).all()
    fx = budget.fx_brl_per_usd()
    collected: dict[date, dict[str, float]] = {}
    for raw_ts, cost in usage:
        instant = _utc(raw_ts)
        if instant is None:
            continue
        bucket = collected.setdefault(
            _week_start_of(instant.date()), {"cost_usd": 0.0, "speaking_ms": 0.0}
        )
        bucket["cost_usd"] += float(cost or 0.0)
    for created_at, duration_ms in durations:
        instant = _utc(created_at)
        if instant is None:
            continue
        bucket = collected.setdefault(
            _week_start_of(instant.date()), {"cost_usd": 0.0, "speaking_ms": 0.0}
        )
        bucket["speaking_ms"] += float(duration_ms or 0)
    return {
        week: {
            "cost_usd": round(bucket["cost_usd"], 6),
            "speaking_minutes": round(bucket["speaking_ms"] / 60_000.0, 1),
            "cost_brl_per_hour": (
                round(bucket["cost_usd"] * fx / (bucket["speaking_ms"] / 3_600_000.0), 4)
                if bucket["speaking_ms"] > 0
                else None
            ),
        }
        for week, bucket in collected.items()
    }


async def load_weekly_sessions(
    session: AsyncSession, user_id: int, start: datetime, end: datetime
) -> dict[date, int]:
    """Sessions started in every week of the window."""
    rows = (
        await session.execute(
            select(VoiceSession.started_at).where(
                VoiceSession.user_id == int(user_id),
                VoiceSession.started_at >= start,
                VoiceSession.started_at < end,
            )
        )
    ).all()
    collected: dict[date, int] = {}
    for (started_at,) in rows:
        instant = _utc(started_at)
        if instant is None:
            continue
        week = _week_start_of(instant.date())
        collected[week] = collected.get(week, 0) + 1
    return collected


async def load_weekly_words(
    session: AsyncSession, user_id: int, start: datetime, end: datetime
) -> dict[date, int]:
    """Learner words spoken in every week of the window (measured verbatim)."""
    rows = (
        (
            await session.execute(
                select(Utterance).where(
                    Utterance.user_id == int(user_id),
                    Utterance.speaker == "learner",
                    Utterance.created_at >= start,
                    Utterance.created_at < end,
                )
            )
        )
        .scalars()
        .all()
    )
    collected: dict[date, int] = {}
    for row in rows:
        instant = _utc(row.created_at)
        if instant is None:
            continue
        week = _week_start_of(instant.date())
        collected[week] = collected.get(week, 0) + weekly_cefr._words_of(row)
    return collected


async def load_confidence_trend(
    session: AsyncSession, user_id: int, start: datetime, end: datetime
) -> ConfidenceTrendOut:
    """Moving average of the last N sentences' measured ASR word confidence."""
    rows = (
        await session.execute(
            select(Utterance.created_at, Utterance.words_json)
            .where(
                Utterance.user_id == int(user_id),
                Utterance.speaker == "learner",
                Utterance.created_at >= start,
                Utterance.created_at < end,
                Utterance.words_json.is_not(None),
            )
            .order_by(Utterance.created_at.asc(), Utterance.turn_index.asc(), Utterance.id)
        )
    ).all()
    measured: list[tuple[datetime, float]] = []
    for created_at, payload in rows:
        instant = _utc(created_at)
        if instant is None or not isinstance(payload, Mapping):
            continue
        words = payload.get("words")
        values = [
            float(word["confidence"])
            for word in (words if isinstance(words, list) else [])
            if isinstance(word, Mapping)
            and isinstance(word.get("confidence"), (int, float))
            and not isinstance(word.get("confidence"), bool)
        ]
        if not values:
            continue
        measured.append((instant, sum(values) / len(values)))
    points: list[ConfidencePointOut] = []
    for index, (instant, _value) in enumerate(measured):
        window = measured[max(0, index - CONFIDENCE_WINDOW + 1) : index + 1]
        points.append(
            ConfidencePointOut(
                at=instant,
                value=round(sum(value for _, value in window) / len(window), 5),
                sentences=len(window),
            )
        )
    points = points[-CONFIDENCE_MAX_POINTS:]
    return ConfidenceTrendOut(
        window=CONFIDENCE_WINDOW,
        available=bool(points),
        points=points,
        note_pt=(
            "Média móvel de "
            f"{CONFIDENCE_WINDOW} frases de confiança do reconhecimento da fala "
            "(ideia de Confidence Trend do EchoWise, MIT; atribuição em "
            "THIRD_PARTY_NOTICES.txt)."
            if points
            else "Sem confiança de reconhecimento medida nas falas desta janela."
        ),
    )


async def load_fsrs_load(
    session: AsyncSession, user_id: int, *, now: datetime
) -> FsrsOut:
    """FSRS load: due now, the next seven days and the preset target."""
    due_now_spoken = int(
        (
            await session.execute(
                select(func.count())
                .select_from(SpokenCard)
                .where(
                    SpokenCard.user_id == int(user_id),
                    SpokenCard.status == "active",
                    SpokenCard.due_at.is_not(None),
                    SpokenCard.due_at <= now,
                )
            )
        ).scalar_one()
    )
    ready = Word.user_id == int(user_id), Word.status == "ready"
    due_now_words = int(
        (
            await session.execute(
                select(func.count())
                .select_from(Word)
                .where(*ready, Word.due_at.is_not(None), Word.due_at <= now)
            )
        ).scalar_one()
    )
    played = select(WordReviewLog.word_id).where(WordReviewLog.user_id == int(user_id))
    new_words = int(
        (
            await session.execute(
                select(func.count())
                .select_from(Word)
                .where(*ready, Word.id.not_in(played))
            )
        ).scalar_one()
    )
    horizon = now + timedelta(days=FORECAST_DAYS)
    spoken_due = list(
        (
            await session.execute(
                select(SpokenCard.due_at).where(
                    SpokenCard.user_id == int(user_id),
                    SpokenCard.status == "active",
                    SpokenCard.due_at >= now,
                    SpokenCard.due_at < horizon,
                )
            )
        )
        .scalars()
        .all()
    )
    words_due = list(
        (
            await session.execute(
                select(Word.due_at).where(
                    *ready,
                    Word.due_at >= now,
                    Word.due_at < horizon,
                )
            )
        )
        .scalars()
        .all()
    )
    forecast: list[ForecastDayOut] = []
    for offset in range(FORECAST_DAYS):
        day = (now + timedelta(days=offset)).date()
        next_day = day + timedelta(days=1)
        spoken = sum(
            1
            for value in spoken_due
            if value is not None and day <= (_utc(value) or now).date() < next_day
        )
        words = sum(
            1
            for value in words_due
            if value is not None and day <= (_utc(value) or now).date() < next_day
        )
        forecast.append(ForecastDayOut(day=day, spoken_cards=spoken, words=words))
    totals = await load_fsrs_weekly(
        session,
        user_id,
        now - timedelta(days=365 * 5),
        now + timedelta(days=1),
    )
    reviews = sum(int(bucket["reviews"]) for bucket in totals.values())
    recalled = sum(int(bucket["recalled"]) for bucket in totals.values())
    targets = [value for bucket in totals.values() for value in bucket["targets"]]
    target = _round(sum(targets) / len(targets), 3) if targets else None
    try:
        default_target = float(load_srs_config().desired_retention)
    except Exception:  # noqa: BLE001 - a broken config must not break the panel
        default_target = 0.9
    return FsrsOut(
        due_now_spoken=due_now_spoken,
        due_now_words=due_now_words,
        new_words=new_words,
        reviews=reviews,
        retention=_round(recalled / reviews if reviews else None, 3),
        target_retention=default_target if target is None else target,
        forecast=forecast,
    )


async def load_words(
    session: AsyncSession,
    user_id: int,
    week_starts: Sequence[date],
    *,
    now: datetime,
) -> WordsOut:
    """Current tiers/records (T4.6) plus the replayed weekly tier history."""
    report = await word_ranking.build_ranking(session, user_id, now=now, limit=1)
    records = report.records
    history = await replay_tier_history(
        session, user_id, week_starts, end=now, config=load_word_config()
    )
    return WordsOut(
        counts=dict(report.counts),
        history=history,
        records=WordRecordsOut(
            sessions=records.sessions,
            words_correct=records.words_correct,
            minutes_played=records.minutes_played,
            words_per_minute=records.words_per_minute,
            best_streak=records.best_streak,
            median_rt_ms=records.median_rt_ms,
        ),
        note_pt=(
            "Faixas da §4.5 (Dominada ≥ 21 d · Consolidando 3–21 d · "
            "Aprendendo < 3 d), reconstruídas semana a semana pelo FSRS-6."
        ),
    )


async def replay_tier_history(
    session: AsyncSession,
    user_id: int,
    week_starts: Sequence[date],
    *,
    end: datetime,
    config: Any | None = None,
) -> list[WordTierPointOut]:
    """Replay ``ep.word_review_logs`` through FSRS-6 to get the tiers per week."""
    if not week_starts:
        return []
    word_config = config if config is not None else load_word_config()
    words = list(
        (
            await session.execute(
                select(Word).where(
                    Word.user_id == int(user_id), Word.status != "archived"
                )
            )
        )
        .scalars()
        .all()
    )
    if not words:
        return [WordTierPointOut(week_start=start, mastered=0, consolidating=0, learning=0, new=0) for start in week_starts]
    word_ids = [word.id for word in words]
    logs = (
        await session.execute(
            select(
                WordReviewLog.word_id,
                WordReviewLog.review_datetime_utc,
                WordReviewLog.rating,
            )
            .where(WordReviewLog.word_id.in_(word_ids))
            .order_by(
                WordReviewLog.word_id,
                WordReviewLog.review_datetime_utc.asc(),
                WordReviewLog.id.asc(),
            )
        )
    ).all()
    grouped: dict[uuid.UUID, list[tuple[datetime, int]]] = {}
    for word_id, reviewed_at, rating in logs:
        instant = _utc(reviewed_at)
        if instant is None:
            continue
        grouped.setdefault(word_id, []).append((instant, int(rating)))
    scheduler = _word_scheduler(await load_active_parameters(session, int(user_id), preset="words"))
    cards: dict[uuid.UUID, Any] = {}
    history: list[WordTierPointOut] = []
    for start in week_starts:
        week_end = datetime.combine(
            start + timedelta(days=weekly_cefr.WEEK_DAYS), time.min, tzinfo=UTC
        )
        for word in words:
            reviews = grouped.get(word.id)
            if not reviews:
                continue
            card = cards.get(word.id)
            if card is None:
                card = srs_cards.new_card(word.id, now=reviews[0][0])
            pending = [item for item in reviews if item[0] < week_end]
            if not pending:
                cards[word.id] = card
                continue
            for reviewed_at, rating in pending:
                if card.last_review is not None and reviewed_at <= card.last_review:
                    continue
                card, _log = schedule(card, to_rating(rating), reviewed_at, scheduler=scheduler)
            cards[word.id] = card
        counts = {"mastered": 0, "consolidating": 0, "learning": 0, "new": 0}
        for word in words:
            created = _utc(word.created_at)
            if created is None or created >= week_end:
                continue
            card = cards.get(word.id)
            tier = tier_for(
                None if card is None else _float(card.stability), config=word_config
            )
            counts[tier] = counts.get(tier, 0) + 1
        history.append(
            WordTierPointOut(
                week_start=start,
                mastered=counts["mastered"],
                consolidating=counts["consolidating"],
                learning=counts["learning"],
                new=counts["new"],
            )
        )
    return history


def _word_scheduler(parameters: Sequence[float] | None) -> Any:
    """The FSRS-6 scheduler used for the historical replay (fuzz disabled)."""
    srs_config = replace(load_srs_config(), enable_fuzzing=False)
    return build_scheduler(srs_config, parameters=parameters)


def _baseline_cycle(
    manifest: HumanManifest | None,
    scenario: str | None,
    *,
    config: ProgressConfig | None = None,
) -> str | None:
    """Classify a human upload as the H1 baseline, an H6 recheck, or neither."""
    resolved = config if config is not None else ProgressConfig()
    parts = [scenario or ""]
    if manifest is not None:
        parts.extend([manifest.source or "", manifest.context or ""])
    text = _fold(" ".join(parts))
    if any(_fold(token) in text for token in resolved.recheck_tokens):
        return "recheck"
    if any(_fold(token) in text for token in resolved.baseline_tokens):
        return "baseline"
    return None


async def load_baseline(
    session: AsyncSession,
    user_id: int,
    *,
    now: datetime,
    manifest_store: HumanManifestStore | None = None,
    audio_store: TTSStore | None = None,
    config: ProgressConfig | None = None,
) -> BaselineOut:
    """Baseline (H1) vs re-recordings (H6) from the labelled human uploads."""
    resolved = config if config is not None else ProgressConfig()
    sessions = list(
        (
            await session.execute(
                select(VoiceSession)
                .where(
                    VoiceSession.user_id == int(user_id),
                    VoiceSession.kind == "human_upload",
                )
                .order_by(VoiceSession.started_at.asc())
                .limit(BASELINE_SESSIONS)
            )
        )
        .scalars()
        .all()
    )
    try:
        store = manifest_store if manifest_store is not None else get_manifest_store()
    except Exception:  # noqa: BLE001 - the panel must survive an unavailable store
        logger.warning("progress: human manifest store unavailable", exc_info=True)
        store = None
    samples: list[BaselineSampleOut] = []
    for voice_session in sessions:
        manifest: HumanManifest | None = None
        if store is not None:
            try:
                manifest = await store.load(int(user_id), str(voice_session.id))
            except Exception:  # noqa: BLE001 - a broken sidecar is not a panel failure
                logger.warning("progress: could not read the human manifest", exc_info=True)
        cycle = _baseline_cycle(manifest, voice_session.scenario, config=resolved)
        if cycle is None:
            continue
        rows = list(
            (
                await session.execute(
                    select(Utterance)
                    .where(
                        Utterance.session_id == voice_session.id,
                        Utterance.speaker == "learner",
                    )
                    .order_by(Utterance.turn_index.asc(), Utterance.id.asc())
                )
            )
            .scalars()
            .all()
        )
        metrics = _turn_metrics(rows)
        audio_url = None
        if rows:
            audio_url = await _sign_audio(rows[0].audio_s3_uri, store=audio_store)
        label_parts = [
            part
            for part in (
                None if manifest is None else manifest.context,
                None if manifest is None else manifest.source,
                voice_session.scenario,
            )
            if part
        ]
        samples.append(
            BaselineSampleOut(
                label=" · ".join(label_parts) or cycle,
                cycle=cycle,
                session_id=str(voice_session.id),
                captured_at=_utc(voice_session.started_at),
                audio_url=audio_url,
                metrics=BaselineMetricsOut(
                    words=int(metrics["words"]),
                    wpm=metrics["wpm"],
                    mean_length_run=metrics["mean_length_run"],
                    filler_rate_per_100w=metrics["filler_rate_per_100w"],
                    long_pauses=int(metrics["long_pauses"]),
                    duration_seconds=round(float(metrics["duration_ms"]) / 1000.0, 1),
                ),
            )
        )
    samples.sort(key=lambda item: (item.captured_at is None, item.captured_at))
    return BaselineOut(
        available=bool(samples),
        samples=samples,
        hint_pt=(
            "Amostras de baseline (H1) e re-gravação (H6) aparecem aqui quando você "
            "envia a gravação em Humanas com a etiqueta 'baseline' ou 'H6' "
            "(a mesma tela do dossiê)."
            if not samples
            else "Comparação H1 × H6: mesma tarefa, áudio e métricas medidas."
        ),
    )


async def load_monthly_audit(
    session: AsyncSession, user_id: int
) -> MonthlyAuditOut:
    """The stored monthly fusion text (newest snapshot that carries one)."""
    row = (
        await session.execute(
            select(CefrSnapshot)
            .where(
                CefrSnapshot.user_id == int(user_id),
                CefrSnapshot.fusion_audit_md.is_not(None),
            )
            .order_by(CefrSnapshot.week_start.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None:
        return MonthlyAuditOut(
            available=False,
            hint_pt=(
                "A auditoria mensal (A.6, painel + juiz) grava o texto em "
                "cefr_snapshots.fusion_audit_md no 1.º dia do mês."
            ),
        )
    text = str(row.fusion_audit_md or "")
    return MonthlyAuditOut(
        available=bool(text),
        month=cefr_audit.audited_month(text)
        or cefr_audit.month_key(cefr_audit.month_start_of(row.week_start)),
        snapshot_week_start=row.week_start,
        fusion_audit_md=text,
        hint_pt="Bandas finais do painel A.6, divergências e plano das 4 semanas.",
    )


async def load_recent_sessions(
    session: AsyncSession, user_id: int, start: datetime, end: datetime
) -> list[RecentSessionOut]:
    """The last sessions of the window with their measured totals and insights."""
    sessions = list(
        (
            await session.execute(
                select(VoiceSession)
                .where(
                    VoiceSession.user_id == int(user_id),
                    VoiceSession.started_at >= start,
                    VoiceSession.started_at < end,
                )
                .order_by(VoiceSession.started_at.desc(), VoiceSession.id.asc())
                .limit(RECENT_SESSIONS)
            )
        )
        .scalars()
        .all()
    )
    recent: list[RecentSessionOut] = []
    for voice_session in sessions:
        rows = list(
            (
                await session.execute(
                    select(Utterance)
                    .where(
                        Utterance.session_id == voice_session.id,
                        Utterance.speaker == "learner",
                    )
                    .order_by(Utterance.turn_index.asc(), Utterance.id.asc())
                )
            )
            .scalars()
            .all()
        )
        metrics = _turn_metrics(rows)
        insight = (
            await session.execute(
                select(SessionInsight)
                .where(SessionInsight.session_id == voice_session.id)
                .order_by(SessionInsight.version.desc(), SessionInsight.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        payload = insight.insights_json if insight is not None else None
        summary = None
        focus: list[str] = []
        if isinstance(payload, Mapping):
            raw_summary = payload.get("summary_pt")
            if isinstance(raw_summary, str) and raw_summary.strip():
                summary = raw_summary.strip()
            raw_focus = payload.get("next_session_focus")
            focus = [
                str(item).strip()
                for item in (raw_focus if isinstance(raw_focus, list) else [])
                if str(item).strip()
            ][:3]
        recent.append(
            RecentSessionOut(
                session_id=str(voice_session.id),
                kind=str(voice_session.kind),
                scenario=voice_session.scenario,
                started_at=_utc(voice_session.started_at),
                ended_at=_utc(voice_session.ended_at),
                learner_turns=int(metrics["turns"]),
                spoken_words=int(metrics["words"]),
                wpm=metrics["wpm"],
                mean_length_run=metrics["mean_length_run"],
                filler_rate_per_100w=metrics["filler_rate_per_100w"],
                insights_summary_pt=summary,
                next_session_focus=focus,
            )
        )
    return recent


async def load_adherence(
    session: AsyncSession, user_id: int, *, now: datetime
) -> AdherenceOut | None:
    """The current week's Four Strands adherence (T7.1), when available."""
    try:
        week = await planner_service.week_metrics(session, int(user_id), now=now)
    except Exception:  # noqa: BLE001 - one unavailable block never breaks the panel
        logger.warning("progress: weekly adherence unavailable", exc_info=True)
        return None
    return adherence_out(week)


# --------------------------------------------------------------------------- #
# Series assembly
# --------------------------------------------------------------------------- #
def _cefr_out(row: CefrSnapshot | None) -> WeekCefrOut:
    if row is None:
        return WeekCefrOut()
    return WeekCefrOut(
        pron=row.cefr_pron,
        fluency=row.cefr_fluency,
        grammar=row.cefr_grammar,
        vocab=row.cefr_vocab,
        coherence=row.cefr_coherence,
    )


def _fluency_out(row: CefrSnapshot | None) -> WeekFluencyOut:
    if row is None:
        return WeekFluencyOut()
    return WeekFluencyOut(
        wpm=_round(_float(row.wpm)),
        mean_length_run=_round(_float(row.mean_length_run)),
        filler_rate_per_100w=_round(_float(row.filler_rate_per_100w)),
    )


def build_week_points(
    week_starts: Sequence[date],
    *,
    snapshots: Mapping[date, CefrSnapshot],
    fsrs: Mapping[date, Mapping[str, Any]],
    costs: Mapping[date, Mapping[str, Any]],
    pillars: Mapping[date, Mapping[str, float]],
    sessions: Mapping[date, int],
    words: Mapping[date, int],
) -> list[WeekPointOut]:
    """Compose the weekly series from the loaded sources (pure)."""
    points: list[WeekPointOut] = []
    for start in week_starts:
        row = snapshots.get(start)
        fsrs_bucket = fsrs.get(start) or {}
        cost_bucket = costs.get(start) or {}
        reviews = int(fsrs_bucket.get("reviews") or 0)
        recalled = int(fsrs_bucket.get("recalled") or 0)
        targets = list(fsrs_bucket.get("targets") or [])
        target = _round(sum(targets) / len(targets), 3) if targets else None
        cefr = _cefr_out(row)
        fluency = _fluency_out(row)
        point = WeekPointOut(
            week_start=start,
            has_data=bool(
                row is not None
                or reviews
                or int(sessions.get(start, 0))
                or int(words.get(start, 0))
                or float(cost_bucket.get("speaking_minutes") or 0)
            ),
            source=None if row is None else row.source,
            sessions=int(sessions.get(start, 0)),
            spoken_words=int(words.get(start, 0)),
            cefr=cefr,
            fluency=fluency,
            interference_index=_round(_float(None if row is None else row.pb_interference_index)),
            fsrs=WeekFsrsOut(
                reviews=reviews,
                retention=_round(recalled / reviews, 3) if reviews else None,
                target=target,
            ),
            cost=WeekCostOut(
                cost_usd=round(float(cost_bucket.get("cost_usd") or 0.0), 6),
                cost_brl_per_hour=_round(_float(cost_bucket.get("cost_brl_per_hour")), 4),
                speaking_minutes=round(float(cost_bucket.get("speaking_minutes") or 0.0), 1),
            ),
            pillars={strand: float((pillars.get(start) or {}).get(strand, 0.0)) for strand in STRANDS},
        )
        points.append(point)
    return points


@dataclass(frozen=True, slots=True)
class _DeltaSpec:
    """One comparable metric of the "what changed" block."""

    metric: str
    label_pt: str
    unit: str | None
    higher_is_better: bool
    tolerance: float
    value: Any

    def before_after(self, before: WeekPointOut, after: WeekPointOut) -> tuple[float | None, float | None]:
        return self.value(before), self.value(after)


def _delta_specs() -> tuple[_DeltaSpec, ...]:
    """The metrics the panel compares between the last two comparable weeks."""
    return (
        _DeltaSpec(
            "wpm", "WPM", "palavras/min", True, 2.0,
            lambda point: point.fluency.wpm,
        ),
        _DeltaSpec(
            "mean_length_run", "MLR", "palavras", True, 0.3,
            lambda point: point.fluency.mean_length_run,
        ),
        _DeltaSpec(
            "filler_rate_per_100w", "Muletas/100 palavras", None, False, 0.5,
            lambda point: point.fluency.filler_rate_per_100w,
        ),
        _DeltaSpec(
            "pb_interference_index", "Interferência PB→EN", None, False, 0.5,
            lambda point: point.interference_index,
        ),
        _DeltaSpec(
            "cefr_pron", "CEFR pronúncia", "banda", True, 0.0,
            lambda point: _cefr_number(point.cefr.pron),
        ),
        _DeltaSpec(
            "cefr_fluency", "CEFR fluência", "banda", True, 0.0,
            lambda point: _cefr_number(point.cefr.fluency),
        ),
        _DeltaSpec(
            "cefr_grammar", "CEFR gramática", "banda", True, 0.0,
            lambda point: _cefr_number(point.cefr.grammar),
        ),
        _DeltaSpec(
            "cefr_vocab", "CEFR vocabulário", "banda", True, 0.0,
            lambda point: _cefr_number(point.cefr.vocab),
        ),
        _DeltaSpec(
            "cefr_coherence", "CEFR coerência", "banda", True, 0.0,
            lambda point: _cefr_number(point.cefr.coherence),
        ),
        _DeltaSpec(
            "fsrs_retention", "Retenção FSRS", "fração", True, 0.03,
            lambda point: point.fsrs.retention,
        ),
        _DeltaSpec(
            "practice_minutes", "Minutos de prática", "min", True, 15.0,
            lambda point: round(sum(point.pillars.values()), 1),
        ),
    )


def _cefr_number(band: str | None) -> float | None:
    if not band:
        return None
    return float(CEFR_NUMBER.get(str(band).upper(), 0)) if str(band).upper() in CEFR_NUMBER else None


def _direction(
    spec: _DeltaSpec, before: float | None, after: float | None
) -> tuple[str, float | None]:
    if before is None or after is None:
        return "unknown", None
    change = round(after - before, 3)
    if abs(change) <= spec.tolerance:
        return "stable", change
    improved = change > 0 if spec.higher_is_better else change < 0
    return ("improved" if improved else "worsened"), change


def build_changes(weeks: Sequence[WeekPointOut]) -> ChangesOut:
    """Compare the last two comparable weeks and summarise what changed (PT)."""
    populated = [point for point in weeks if point.has_data]
    if len(populated) < 2:
        return ChangesOut(
            summary_pt=[
                "Ainda não há duas semanas com dados para comparar. "
                "O painel mostra o que existe e não inventa tendência."
            ]
        )
    before, after = populated[-2], populated[-1]
    changes = ChangesOut(from_week=before.week_start, to_week=after.week_start)
    for spec in _delta_specs():
        previous, current = spec.before_after(before, after)
        direction, change = _direction(spec, previous, current)
        delta = DeltaOut(
            metric=spec.metric,
            label_pt=spec.label_pt,
            unit=spec.unit,
            before=previous,
            after=current,
            change=change,
            direction=direction,
        )
        if direction == "improved":
            changes.improved.append(delta)
        elif direction == "worsened":
            changes.worsened.append(delta)
        elif direction == "stable":
            changes.stable.append(delta)
    summary: list[str] = []
    for delta in changes.improved:
        summary.append(f"Melhorou: {delta.label_pt} ({_format_delta(delta)}).")
    for delta in changes.worsened:
        summary.append(f"Piorou: {delta.label_pt} ({_format_delta(delta)}).")
    if not summary:
        summary.append("Nada mudou além da tolerância entre as duas últimas semanas com dados.")
    if changes.from_week and changes.to_week:
        summary.append(
            f"Comparação: semana de {changes.from_week.isoformat()} → "
            f"{changes.to_week.isoformat()}."
        )
    changes.summary_pt = summary
    return changes


def _format_number(value: float) -> str:
    if abs(value - round(value)) < 1e-9:
        return str(int(round(value)))
    return f"{value:.2f}".replace(".", ",")


def _format_delta(delta: DeltaOut) -> str:
    if delta.before is None or delta.after is None or delta.change is None:
        return "sem dado comparável"
    return (
        f"{_format_number(delta.before)} → {_format_number(delta.after)}"
        f"; variação {_format_number(delta.change)}"
    )


def build_totals(
    points: Sequence[WeekPointOut], *, weeks: int, reviews: int
) -> ProgressTotalsOut:
    """Aggregates of the window for the top of the screen (pure)."""
    speaking_minutes = sum(point.cost.speaking_minutes for point in points)
    window_cost = sum(point.cost.cost_usd for point in points)
    return ProgressTotalsOut(
        weeks=weeks,
        sessions=sum(point.sessions for point in points),
        spoken_words=sum(point.spoken_words for point in points),
        reviews=reviews,
        cost_usd=round(window_cost, 6),
        cost_brl_per_hour=(
            round(window_cost * budget.fx_brl_per_usd() / (speaking_minutes / 60.0), 4)
            if speaking_minutes > 0
            else None
        ),
        practice_minutes=round(sum(sum(point.pillars.values()) for point in points), 1),
    )


# --------------------------------------------------------------------------- #
# The panel
# --------------------------------------------------------------------------- #
async def build_progress(
    session: AsyncSession,
    user_id: int,
    *,
    weeks: int = WEEKS_DEFAULT,
    now: datetime | None = None,
    manifest_store: HumanManifestStore | None = None,
    audio_store: TTSStore | None = None,
    config: ProgressConfig | None = None,
) -> ProgressOut:
    """Assemble the whole evolution panel from the ``ep`` evidence."""
    if isinstance(weeks, bool) or not isinstance(weeks, int):
        raise ValueError(f"weeks must be an integer, got {weeks!r}")
    if not 1 <= weeks <= WEEKS_MAX:
        raise ValueError(f"weeks must be within 1..{WEEKS_MAX}, got {weeks}")
    resolved = config if config is not None else load_progress_config()
    instant = now or utcnow()
    week_starts, start, end = _window(weeks, instant)
    snapshots = await load_snapshots(session, user_id, week_starts[0], week_starts[-1] + timedelta(days=weekly_cefr.WEEK_DAYS))
    fsrs_weekly = await load_fsrs_weekly(session, user_id, start, end)
    costs = await load_cost_weekly(session, user_id, start, end)
    pillars = await load_pillar_minutes(session, user_id, week_starts, now=instant)
    session_counts = await load_weekly_sessions(session, user_id, start, end)
    weekly_words = await load_weekly_words(session, user_id, start, end)
    points = build_week_points(
        week_starts,
        snapshots=snapshots,
        fsrs=fsrs_weekly,
        costs=costs,
        pillars=pillars,
        sessions=session_counts,
        words=weekly_words,
    )
    unavailable: list[str] = []
    confidence = await load_confidence_trend(session, user_id, start, end)
    if not confidence.available:
        unavailable.append("Confidence Trend")
    fsrs = await load_fsrs_load(session, user_id, now=instant)
    words = await load_words(session, user_id, week_starts, now=instant)
    baseline = await load_baseline(
        session,
        user_id,
        now=instant,
        manifest_store=manifest_store,
        audio_store=audio_store,
        config=resolved,
    )
    if not baseline.available:
        unavailable.append("Baseline × re-gravações")
    audit = await load_monthly_audit(session, user_id)
    if not audit.available:
        unavailable.append("Auditoria mensal")
    recent = await load_recent_sessions(session, user_id, start, end)
    adherence = await load_adherence(session, user_id, now=instant)
    if adherence is None:
        unavailable.append("Aderência dos Quatro Pilares")
    if not points:
        unavailable.append("Séries semanais")
    reviews = sum(point.fsrs.reviews for point in points)
    totals = build_totals(points, weeks=weeks, reviews=reviews)
    if not any(point.has_data for point in points):
        unavailable.append("Dados semanais")
    return ProgressOut(
        generated_at=instant,
        window=ProgressWindowOut(
            weeks=weeks,
            from_week=week_starts[0],
            to_week=week_starts[-1],
            confidence_window=CONFIDENCE_WINDOW,
        ),
        weeks=points,
        latest_week=next((point for point in reversed(points) if point.has_data), None),
        changes=build_changes(points),
        confidence_trend=confidence,
        fsrs=fsrs,
        words=words,
        baseline=baseline,
        audit=audit,
        recent_sessions=recent,
        adherence=adherence,
        totals=totals,
        unavailable=unavailable,
    )


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
@router.get("/progress", response_model=ProgressOut)
async def get_progress(
    weeks: int = Query(default=WEEKS_DEFAULT, ge=1, le=WEEKS_MAX),
    user: CurrentUser = Depends(current_user),
) -> ProgressOut:
    """The evidence-based evolution panel of the caller (ROADMAP §7 T8.2)."""
    async with session_scope() as session:
        return await build_progress(session, user.id, weeks=weeks)


@router.get("/progress/cefr.csv", response_class=Response)
async def get_progress_cefr_csv(
    user: CurrentUser = Depends(current_user),
) -> Response:
    """The weekly CEFR snapshot series as CSV (T7.2's canonical export)."""
    async with session_scope() as session:
        text = await weekly_cefr.export_user_csv(session, user.id)
    return Response(
        content=text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="cefr-snapshots.csv"'},
    )


__all__ = [
    "BASELINE_TOKENS",
    "CEFR_LEVELS",
    "CEFR_NUMBER",
    "CONFIDENCE_MAX_POINTS",
    "CONFIDENCE_WINDOW",
    "FORECAST_DAYS",
    "RANKING_HREF",
    "RECENT_SESSIONS",
    "WEEKS_DEFAULT",
    "WEEKS_MAX",
    "BaselineMetricsOut",
    "BaselineOut",
    "BaselineSampleOut",
    "ChangesOut",
    "ConfidencePointOut",
    "ConfidenceTrendOut",
    "DeltaOut",
    "ForecastDayOut",
    "FsrsOut",
    "MonthlyAuditOut",
    "ProgressConfig",
    "ProgressConfigError",
    "ProgressOut",
    "ProgressTotalsOut",
    "ProgressWindowOut",
    "RecentSessionOut",
    "WeekCefrOut",
    "WeekCostOut",
    "WeekFluencyOut",
    "WeekFsrsOut",
    "WeekPointOut",
    "WordRecordsOut",
    "WordTierPointOut",
    "WordsOut",
    "build_changes",
    "build_progress",
    "build_totals",
    "build_week_points",
    "get_audio_store",
    "get_progress",
    "get_progress_cefr_csv",
    "load_adherence",
    "load_baseline",
    "load_confidence_trend",
    "load_cost_weekly",
    "load_fsrs_load",
    "load_fsrs_weekly",
    "load_monthly_audit",
    "load_pillar_minutes",
    "load_progress_config",
    "load_recent_sessions",
    "load_snapshots",
    "load_weekly_sessions",
    "load_words",
    "replay_tier_history",
    "router",
    "set_audio_store",
]

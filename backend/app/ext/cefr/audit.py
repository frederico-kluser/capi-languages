"""Monthly multimodal CEFR audit (ROADMAP §7 T8.2, Appendix A.6).

Once a month the platform re-examines the learner's spoken production with an
independent panel instead of the weekly single-examiner rubric of
:mod:`app.ext.cefr.snapshot`:

1. :func:`load_month_evidence` assembles the evidence the audit is allowed to
   reason about — up to three recordings (sessions) of the month with their
   filtered verbatim utterances, the measured fluency metrics of every turn, the
   measured CAPT acoustics (when the profile enables an engine) and the weekly
   ``ep.cefr_snapshots`` rows of the month.  No prompt text, no audio, nothing
   invented.
2. :func:`assess_month` sends that evidence to the canonical Appendix A.6
   examiner prompt (``content/prompts/cefr_auditor.txt``) on every configured
   panel profile.  Every band must cite a verbatim span of a real month
   utterance; a citation that is not anchored is dropped.
3. :func:`judge_verdicts` runs the separate judge call of A.6: it reconciles the
   examiners, flags disagreements wider than one band and returns the final
   bands **plus the four-week plan**.  The judge's final bands are validated
   again — every band needs its own anchored citation.
4. :func:`build_fusion_audit_md` renders the fusion verdict as Markdown *data*
   (``ep.cefr_snapshots.fusion_audit_md`` is a text column, not documentation)
   and :func:`store_fusion_audit` writes it to the last weekly snapshot that
   intersects the audited month.  The marker
   ``<!-- cefr-audit: YYYY-MM -->`` makes the job idempotent per month.

Refusals (nothing is written, the series never stores a guess):

* ``disabled`` — ``flags.yaml['cefr']['audit']['enabled']`` is false;
* ``no_provider_key`` — the router is the offline ``FakeRouter`` (honest SKIP:
   the audit is never fabricated without a provider);
* ``month_in_progress`` — the month is not closed yet;
* ``no_learner_evidence`` — the learner spoke no word in the month;
* ``insufficient_evidence`` — fewer sessions/words than configured, or the
   panel/judge answers are not anchored on real citations;
* ``no_snapshot_to_attach`` — the month has no weekly snapshot row to hold the
   fusion text.

The job is a worker group of the ``app.ext.workers`` seam (``cefr_audit``) and
the CLI is ``python -m app.ext.cefr.audit run --month YYYY-MM``.  Like T7.2's
weekly snapshot there is no scheduler in the repository yet: the orchestrator
wires the monthly producer (``cefr.audit``) in ROADMAP §3.7.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.cefr import snapshot as weekly
from app.ext.core import config as ext_config
from app.ext.core.clock import utcnow
from app.ext.db.models import CefrSnapshot, Utterance, VoiceSession
from app.ext.db.session import session_scope
from app.ext.events import Envelope
from app.ext.insights import acoustic as acoustic_evidence
from app.ext.insights.evidence import normalise_text
from app.ext.insights.llm import default_router, message

logger = logging.getLogger(__name__)

#: Worker group of the shared ``app.ext.workers`` seam (§6.3).
GROUP = "cefr_audit"

#: Event this group consumes (proposed canonical line in ``.work/roadmap/T8.2.md``).
EVENTS: tuple[str, ...] = ("cefr.audit",)

#: Canonical Appendix A.6 prompt generated from the ROADMAP (read-only here).
CEFR_PROMPT = weekly.CEFR_PROMPT

#: ``schema_name`` sent to the provider for the examiner and the judge calls.
SCHEMA_NAME = "cefr_monthly_audit"
JUDGE_SCHEMA_NAME = "cefr_monthly_fusion"

#: Criteria of the CEFR Companion Volume the audit rates (Appendix A.6).
AUDIT_CRITERIA: tuple[str, ...] = (
    "range",
    "accuracy",
    "fluency",
    "interaction",
    "coherence",
    "phonological_control",
)

#: Bands of the monthly audit.  A.6 asks for B1–C2: the audit never awards A1/A2.
AUDIT_BANDS: tuple[str, ...] = ("B1", "B2", "C1", "C2")

#: Fallback panel: one examiner profile plus the separate judge call (A.6).
DEFAULT_PANEL_PROFILES: tuple[str, ...] = (weekly.DIAGNOSTIC_PROFILE,)

#: Fallback profile of the judge call (A.6: "JUDGE (separate call)").
DEFAULT_JUDGE_PROFILE = weekly.DIAGNOSTIC_PROFILE

#: How many recordings of the month the audit sends (A.6: "the 3 recordings").
DEFAULT_TARGET_SESSIONS = 3

#: How many verbatim turns of each recording are sent (prompt-size guard).
DEFAULT_MAX_UTTERANCES_PER_SESSION = 8

#: Longest citation quote accepted/sent to the panel.
DEFAULT_MAX_QUOTE_CHARS = 240

#: Shortest citation quote accepted as evidence.
DEFAULT_MIN_QUOTE_CHARS = 4

#: A month with less evidence than this is not audited.
DEFAULT_MIN_SESSIONS = 1
DEFAULT_MIN_SPOKEN_WORDS = 60

#: Marker of one audited month inside ``cefr_snapshots.fusion_audit_md``.
FUSION_MARKER = "<!-- cefr-audit: {month} -->"
FUSION_MARKER_RE = re.compile(r"<!-- cefr-audit: (\d{4}-\d{2}) -->")

#: Addendum that turns Appendix A.6 into the monthly structured panel call.
MONTHLY_ADDENDUM = """
MONTHLY AUDIT ADDENDUM (ROADMAP T8.2; this replaces the "3 recordings"/JUDGE
lines above for the monthly panel call — the judge is a separate call).

You receive ONE learner's month of spoken evidence as JSON: up to 3 recordings
(sessions) with their filtered verbatim utterances and measured fluency metrics,
the measured acoustic overalls (when present) and the weekly CEFR snapshots of
the month. There is no other evidence.

Rules:
1. Rate the six criteria of the CEFR Companion Volume: "range", "accuracy"
   (grammar), "fluency", "interaction", "coherence" and "phonological_control".
   Use the bands B1, B2, C1, C2, or "insufficient" when the month does not
   support a strict verdict. Be strict: never round up.
2. Every band other than "insufficient" MUST carry at least one citation:
   {"utterance_id": <an id present in the input>, "quote": <a span copied
   VERBATIM from that utterance>}. A quote that is not present in the cited
   utterance, or an unknown utterance id, invalidates the band and the audit
   will not be written. Do not invent, translate or rephrase quotes.
3. The measured metrics are facts: never contradict a measured value, and never
   infer a pronunciation finding from anything but the measured acoustics.
4. List exactly 3 highest-leverage priorities for the next 4 weeks.
5. Return only the structured document requested by the schema. No prose.
""".strip()

#: Addendum of the judge call (A.6: reconcile the examiners).
JUDGE_ADDENDUM = """
JUDGE ADDENDUM (ROADMAP T8.2). You receive the same month of evidence plus the
independent structured verdicts of the examiner panel.

Rules:
1. Reconcile the examiners on every criterion and return the final band per
   criterion (B1, B2, C1 or C2). Every final band MUST carry at least one
   citation anchored in a real month utterance (same rule as the examiners).
2. Flag in "disagreements" every criterion where the examiners differ by more
   than one band; quote the examiner profiles and bands.
3. Return the plan of the next 4 weeks: exactly four items, week 1..4, each with
   a short "focus_pt" grounded in the evidence.
4. Return only the structured document requested by the schema. No prose.
""".strip()


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #
class AuditError(RuntimeError):
    """Base class for monthly audit failures that are not provider errors."""


class AuditConfigError(AuditError, ValueError):
    """``flags.yaml['cefr']['audit']`` (or a month argument) is malformed."""


class InsufficientAuditEvidenceError(AuditError):
    """The panel/judge output cannot be anchored: the audit is refused."""

    def __init__(self, message: str, *, missing: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.missing = tuple(missing)


class NoAuditSnapshotError(AuditError):
    """The month has no weekly snapshot row to hold the fusion text."""


# --------------------------------------------------------------------------- #
# Calendar
# --------------------------------------------------------------------------- #
def month_start_of(day: date) -> date:
    """First day of the month that contains ``day``."""
    return day.replace(day=1)


def previous_month(day: date) -> date:
    """First day of the month before the one that contains ``day``."""
    return (month_start_of(day) - timedelta(days=1)).replace(day=1)


def parse_month(value: Any, *, today: date | None = None) -> date:
    """Normalise a month to its first day.

    Accepts ``None`` (the month before ``today`` — the audit runs on the 1st),
    a ``date``/``datetime`` or an ISO string (``YYYY-MM`` or ``YYYY-MM-DD``).
    """
    if value is None:
        return previous_month(today if today is not None else utcnow().date())
    if isinstance(value, datetime):
        day = value.date()
    elif isinstance(value, date):
        day = value
    else:
        text = str(value).strip()
        try:
            day = date.fromisoformat(text if len(text) != 7 else f"{text}-01")
        except ValueError as error:
            raise AuditConfigError(
                f"month must be an ISO 'YYYY-MM' string or a date, got {value!r}"
            ) from error
    return month_start_of(day)


def month_key(month_start: date) -> str:
    """``YYYY-MM`` key of the audited month."""
    return f"{month_start.year:04d}-{month_start.month:02d}"


def month_end(month_start: date) -> date:
    """First day of the next month (exclusive end of the window)."""
    return (month_start + timedelta(days=32)).replace(day=1)


def month_window(month_start: date) -> tuple[datetime, datetime]:
    """``[month 00:00 UTC, next month 00:00 UTC)`` — the evidence window."""
    start = datetime.combine(month_start, time.min, tzinfo=UTC)
    end = datetime.combine(month_end(month_start), time.min, tzinfo=UTC)
    return start, end


def month_week_starts(month_start: date) -> tuple[date, ...]:
    """Every ISO Monday whose week intersects the month (snapshot lookup keys)."""
    cursor = weekly.week_start_of(month_start)
    last = weekly.week_start_of(month_end(month_start) - timedelta(days=1))
    weeks: list[date] = []
    while cursor <= last:
        weeks.append(cursor)
        cursor += timedelta(days=weekly.WEEK_DAYS)
    return tuple(weeks)


def month_is_complete(month_start: date, *, now: datetime | None = None) -> bool:
    """True once the month ended (the audit only inspects closed months)."""
    instant = now or utcnow()
    return instant.date() >= month_end(month_start)


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class AuditConfig:
    """Configuration of the monthly audit (``flags.yaml['cefr']['audit']``)."""

    enabled: bool = True
    require_provider: bool = True
    panel_profiles: tuple[str, ...] = DEFAULT_PANEL_PROFILES
    judge_profile: str = DEFAULT_JUDGE_PROFILE
    target_sessions: int = DEFAULT_TARGET_SESSIONS
    max_utterances_per_session: int = DEFAULT_MAX_UTTERANCES_PER_SESSION
    max_quote_chars: int = DEFAULT_MAX_QUOTE_CHARS
    min_quote_chars: int = DEFAULT_MIN_QUOTE_CHARS
    min_sessions: int = DEFAULT_MIN_SESSIONS
    min_spoken_words: int = DEFAULT_MIN_SPOKEN_WORDS


def _positive_int(value: Any, *, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise AuditConfigError(f"{where} must be a positive integer, got {value!r}")
    return value


def _as_bool(value: Any, *, where: str) -> bool:
    if not isinstance(value, bool):
        raise AuditConfigError(f"{where} must be a boolean, got {value!r}")
    return value


def _profile_name(value: Any, *, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AuditConfigError(f"{where} must be a profile name, got {value!r}")
    return value.strip()


def _profiles(value: Any, *, where: str) -> tuple[str, ...]:
    if value is None:
        return DEFAULT_PANEL_PROFILES
    if not isinstance(value, (list, tuple)) or not value:
        raise AuditConfigError(f"{where} must be a non-empty list of profile names")
    return tuple(_profile_name(item, where=f"{where}[{index}]") for index, item in enumerate(value))


def load_audit_config(flags_data: Mapping[str, Any] | None = None) -> AuditConfig:
    """Read ``flags.yaml['cefr']['audit']`` with the documented fallbacks."""
    data = flags_data if flags_data is not None else ext_config.flags()
    block = data.get("cefr")
    audit = block.get("audit") if isinstance(block, Mapping) else None
    fallback = AuditConfig()
    if audit is None:
        return fallback
    if not isinstance(audit, Mapping):
        raise AuditConfigError(f"flags.yaml['cefr']['audit'] must be a mapping, got {audit!r}")
    return AuditConfig(
        enabled=_as_bool(audit.get("enabled", fallback.enabled), where="'cefr.audit.enabled'"),
        require_provider=_as_bool(
            audit.get("require_provider", fallback.require_provider),
            where="'cefr.audit.require_provider'",
        ),
        panel_profiles=_profiles(
            audit.get("panel_profiles"), where="'cefr.audit.panel_profiles'"
        ),
        judge_profile=_profile_name(
            audit.get("judge_profile", fallback.judge_profile),
            where="'cefr.audit.judge_profile'",
        ),
        target_sessions=_positive_int(
            audit.get("target_sessions", fallback.target_sessions),
            where="'cefr.audit.target_sessions'",
        ),
        max_utterances_per_session=_positive_int(
            audit.get("max_utterances_per_session", fallback.max_utterances_per_session),
            where="'cefr.audit.max_utterances_per_session'",
        ),
        max_quote_chars=_positive_int(
            audit.get("max_quote_chars", fallback.max_quote_chars),
            where="'cefr.audit.max_quote_chars'",
        ),
        min_quote_chars=_positive_int(
            audit.get("min_quote_chars", fallback.min_quote_chars),
            where="'cefr.audit.min_quote_chars'",
        ),
        min_sessions=_positive_int(
            audit.get("min_sessions", fallback.min_sessions),
            where="'cefr.audit.min_sessions'",
        ),
        min_spoken_words=_positive_int(
            audit.get("min_spoken_words", fallback.min_spoken_words),
            where="'cefr.audit.min_spoken_words'",
        ),
    )


# --------------------------------------------------------------------------- #
# Evidence
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class AuditSample:
    """One learner turn of the audited month (the unit of citation)."""

    utterance_id: str
    session_id: str
    verbatim: str
    words: int
    fillers: int
    at: datetime | None = None
    duration_ms: float | None = None
    wpm: float | None = None
    mean_length_run: float | None = None
    long_pauses: int = 0
    acoustic: Mapping[str, float] = field(default_factory=dict)

    def as_prompt_dict(self, *, max_chars: int) -> dict[str, Any]:
        quote = self.verbatim if len(self.verbatim) <= max_chars else self.verbatim[:max_chars]
        payload: dict[str, Any] = {
            "utterance_id": self.utterance_id,
            "session_id": self.session_id,
            "verbatim": quote,
            "words": self.words,
        }
        if self.acoustic:
            payload["acoustic"] = dict(self.acoustic)
        return payload


@dataclass(frozen=True, slots=True)
class AuditSession:
    """One recording of the month, with the measured aggregates of its turns."""

    session_id: str
    kind: str
    scenario: str | None
    started_at: datetime | None
    ended_at: datetime | None
    samples: tuple[AuditSample, ...] = ()
    spoken_words: int = 0
    fillers: int = 0
    duration_ms: float = 0.0
    wpm: float | None = None
    mean_length_run: float | None = None
    filler_rate_per_100w: float | None = None

    def as_prompt_dict(self, *, config: AuditConfig) -> dict[str, Any]:
        selected = self.samples[-max(1, config.max_utterances_per_session) :]
        payload: dict[str, Any] = {
            "session_id": self.session_id,
            "kind": self.kind,
            "scenario": self.scenario,
            "started_at": None if self.started_at is None else weekly_iso(self.started_at),
            "spoken_words": self.spoken_words,
            "wpm": self.wpm,
            "mean_length_run": self.mean_length_run,
            "filler_rate_per_100w": self.filler_rate_per_100w,
            "utterances": [
                sample.as_prompt_dict(max_chars=config.max_quote_chars)
                for sample in selected
            ],
        }
        return payload


@dataclass(frozen=True, slots=True)
class AuditSnapshot:
    """The weekly snapshot of the month, as the audit sees it."""

    week_start: date
    source: str
    cefr_pron: str | None
    cefr_fluency: str | None
    cefr_grammar: str | None
    cefr_vocab: str | None
    cefr_coherence: str | None
    pb_interference_index: float | None
    filler_rate_per_100w: float | None
    wpm: float | None
    mean_length_run: float | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "week_start": self.week_start.isoformat(),
            "source": self.source,
            "cefr_pron": self.cefr_pron,
            "cefr_fluency": self.cefr_fluency,
            "cefr_grammar": self.cefr_grammar,
            "cefr_vocab": self.cefr_vocab,
            "cefr_coherence": self.cefr_coherence,
            "pb_interference_index": self.pb_interference_index,
            "filler_rate_per_100w": self.filler_rate_per_100w,
            "wpm": self.wpm,
            "mean_length_run": self.mean_length_run,
        }


@dataclass(frozen=True, slots=True)
class AuditEvidence:
    """Everything the monthly audit is allowed to reason about."""

    user_id: int
    month_start: date
    sessions: tuple[AuditSession, ...] = ()
    snapshots: tuple[AuditSnapshot, ...] = ()
    spoken_words: int = 0
    fillers: int = 0
    duration_ms: float = 0.0
    wpm: float | None = None
    mean_length_run: float | None = None
    filler_rate_per_100w: float | None = None
    acoustic: Mapping[str, float] = field(default_factory=dict)

    @property
    def month(self) -> str:
        return month_key(self.month_start)

    @property
    def has_evidence(self) -> bool:
        """True when at least one recorded word reached the audit."""
        return bool(self.sessions) and self.spoken_words > 0

    def utterance_index(self) -> dict[str, AuditSample]:
        index: dict[str, AuditSample] = {}
        for session in self.sessions:
            for sample in session.samples:
                index[sample.utterance_id] = sample
        return index

    def prompt_payload(self, *, config: AuditConfig) -> dict[str, Any]:
        """The JSON evidence document sent to the panel and the judge."""
        return {
            "month": self.month,
            "spoken_words": self.spoken_words,
            "wpm": self.wpm,
            "mean_length_run": self.mean_length_run,
            "filler_rate_per_100w": self.filler_rate_per_100w,
            "acoustic": dict(self.acoustic),
            "weekly_snapshots": [snapshot.as_dict() for snapshot in self.snapshots],
            "sessions": [
                session.as_prompt_dict(config=config) for session in self.sessions
            ],
        }


def weekly_iso(value: datetime) -> str:
    """Serialise an instant the way the extension writes it (``…Z``)."""
    instant = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return instant.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _aware(value: datetime | None) -> datetime | None:
    """SQLite round trips ``timestamptz`` as naive UTC: restore the zone (ADR-006)."""
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _session_aggregates(samples: Sequence[AuditSample]) -> dict[str, Any]:
    """Measured aggregates of one recording (same definitions as the weekly job)."""
    spoken_words = sum(sample.words for sample in samples)
    fillers = sum(sample.fillers for sample in samples)
    durations = [sample.duration_ms for sample in samples if sample.duration_ms]
    duration_ms = sum(durations) if durations else 0.0
    measured_wpm: float | None = None
    if duration_ms > 0:
        timed_words = sum(sample.words for sample in samples if sample.duration_ms)
        measured_wpm = timed_words / (duration_ms / 60_000.0)
    else:
        weighted = [(sample.wpm, sample.words) for sample in samples if sample.wpm]
        if weighted:
            measured_wpm = sum(value * weight for value, weight in weighted) / sum(
                weight for _, weight in weighted
            )
    measured_mlr: float | None = None
    weighted_mlr = [
        (sample.mean_length_run, sample.words)
        for sample in samples
        if sample.mean_length_run is not None
    ]
    if weighted_mlr:
        measured_mlr = sum(value * weight for value, weight in weighted_mlr) / sum(
            weight for _, weight in weighted_mlr
        )
    filler_rate = 100.0 * fillers / spoken_words if spoken_words else None
    return {
        "spoken_words": spoken_words,
        "fillers": fillers,
        "duration_ms": duration_ms,
        "wpm": None if measured_wpm is None else round(measured_wpm, 2),
        "mean_length_run": None if measured_mlr is None else round(measured_mlr, 2),
        "filler_rate_per_100w": None if filler_rate is None else round(filler_rate, 2),
    }


def _acoustic_overalls(
    rows: Sequence[Utterance], *, engines: Sequence[str] | None = None
) -> dict[str, dict[str, float]]:
    """``utterance_id -> measured overall scores`` for the engines of the profile."""
    selected = tuple(engines) if engines is not None else acoustic_evidence.enabled_engines()
    acoustic_engines = tuple(engine for engine in selected if engine == "azure")
    rows_by_id = {str(row.id): row for row in rows}
    overalls: dict[str, dict[str, float]] = {}
    for item in acoustic_evidence.load_acoustic_evidence(rows, engines=acoustic_engines):
        if item.engine != "azure":
            continue
        row = rows_by_id.get(item.utterance_id)
        if row is None:  # pragma: no cover - defensive
            continue
        overalls[item.utterance_id] = dict(item.overall)
    return overalls


def _mean_overall(overalls: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    totals: dict[str, list[float]] = {}
    for values in overalls.values():
        for key, value in values.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                totals.setdefault(key, []).append(float(value))
    return {
        key: round(sum(values) / len(values), 4)
        for key, values in totals.items()
        if values
    }


async def load_month_evidence(
    session: AsyncSession,
    user_id: int,
    month_start: date | None = None,
    *,
    config: AuditConfig | None = None,
    engines: Sequence[str] | None = None,
) -> AuditEvidence:
    """Read one learner's month of ``ep`` evidence (no provider call, no write)."""
    resolved = config if config is not None else load_audit_config()
    month = parse_month(month_start)
    start, end = month_window(month)
    rows = (
        await session.execute(
            select(Utterance, VoiceSession)
            .join(VoiceSession, VoiceSession.id == Utterance.session_id)
            .where(
                Utterance.user_id == int(user_id),
                Utterance.speaker == "learner",
                Utterance.created_at >= start,
                Utterance.created_at < end,
            )
            .order_by(
                Utterance.created_at.asc(),
                VoiceSession.started_at.asc(),
                Utterance.turn_index.asc(),
                Utterance.id,
            )
        )
    ).all()
    all_rows = [row for row, _ in rows]
    overalls = _acoustic_overalls(all_rows, engines=engines)

    grouped: dict[str, list[AuditSample]] = {}
    sessions: dict[str, VoiceSession] = {}
    for row, voice_session in rows:
        verbatim = str(row.transcript_verbatim or "").strip()
        if not verbatim:
            continue
        utterance_id = str(row.id)
        words = weekly._words_of(row)  # shared measured-turn reader of T7.2
        if words <= 0:
            continue
        metrics = weekly._metrics_of(row)
        sample = AuditSample(
            utterance_id=utterance_id,
            session_id=str(voice_session.id),
            verbatim=verbatim,
            words=words,
            fillers=weekly._fillers_of(row),
            at=_aware(row.created_at),
            duration_ms=weekly._duration_of(row),
            wpm=weekly._metric_float(row.wpm) or weekly._metric_float(metrics.get("wpm")),
            mean_length_run=weekly._metric_float(row.mean_length_run)
            or weekly._metric_float(metrics.get("mean_length_run")),
            long_pauses=int(row.long_pause_count or 0),
            acoustic=overalls.get(utterance_id, {}),
        )
        grouped.setdefault(sample.session_id, []).append(sample)
        sessions[sample.session_id] = voice_session

    snapshots = await load_month_snapshots(session, int(user_id), month)
    if not grouped:
        return AuditEvidence(user_id=int(user_id), month_start=month, snapshots=snapshots)

    candidates: list[AuditSession] = []
    for session_id, samples in grouped.items():
        voice_session = sessions[session_id]
        aggregates = _session_aggregates(samples)
        candidates.append(
            AuditSession(
                    session_id=session_id,
                    kind=str(voice_session.kind),
                    scenario=voice_session.scenario,
                    started_at=_aware(voice_session.started_at),
                    ended_at=_aware(voice_session.ended_at),
                samples=tuple(samples),
                **aggregates,
            )
        )
    candidates.sort(
        key=lambda item: (
            -item.spoken_words,
            -(
                item.started_at.timestamp()
                if item.started_at is not None
                else float("-inf")
            ),
            item.session_id,
        )
    )
    selected = candidates[: resolved.target_sessions]
    epoch = datetime.min.replace(tzinfo=UTC)
    selected.sort(
        key=lambda item: (
            item.started_at is None,
            item.started_at or epoch,
            item.session_id,
        )
    )
    totals = _session_aggregates([sample for item in selected for sample in item.samples])
    selected_overalls = {
        sample.utterance_id: sample.acoustic
        for item in selected
        for sample in item.samples
        if sample.acoustic
    }
    return AuditEvidence(
        user_id=int(user_id),
        month_start=month,
        sessions=tuple(selected),
        snapshots=snapshots,
        spoken_words=int(totals["spoken_words"]),
        fillers=int(totals["fillers"]),
        duration_ms=float(totals["duration_ms"]),
        wpm=totals["wpm"],
        mean_length_run=totals["mean_length_run"],
        filler_rate_per_100w=totals["filler_rate_per_100w"],
        acoustic=_mean_overall(selected_overalls),
    )


async def load_month_snapshots(
    session: AsyncSession, user_id: int, month_start: date
) -> tuple[AuditSnapshot, ...]:
    """The weekly snapshots whose week intersects the audited month."""
    weeks = month_week_starts(month_start)
    if not weeks:
        return ()
    rows = (
        (
            await session.execute(
                select(CefrSnapshot)
                .where(
                    CefrSnapshot.user_id == int(user_id),
                    CefrSnapshot.week_start >= weeks[0],
                    CefrSnapshot.week_start < month_end(month_start),
                )
                .order_by(CefrSnapshot.week_start.asc())
            )
        )
        .scalars()
        .all()
    )
    return tuple(
        AuditSnapshot(
            week_start=row.week_start,
            source=str(row.source),
            cefr_pron=row.cefr_pron,
            cefr_fluency=row.cefr_fluency,
            cefr_grammar=row.cefr_grammar,
            cefr_vocab=row.cefr_vocab,
            cefr_coherence=row.cefr_coherence,
            pb_interference_index=_optional_float(row.pb_interference_index),
            filler_rate_per_100w=_optional_float(row.filler_rate_per_100w),
            wpm=_optional_float(row.wpm),
            mean_length_run=_optional_float(row.mean_length_run),
        )
        for row in rows
    )


def _optional_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return round(float(value), 4)
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return None


async def eligible_users(session: AsyncSession, month_start: date) -> tuple[int, ...]:
    """Learners with at least one learner turn in the closed month."""
    start, end = month_window(month_start)
    rows = (
        await session.execute(
            select(Utterance.user_id)
            .where(
                Utterance.speaker == "learner",
                Utterance.created_at >= start,
                Utterance.created_at < end,
            )
            .distinct()
        )
    ).all()
    return tuple(sorted({int(row[0]) for row in rows if row[0] is not None}))


# --------------------------------------------------------------------------- #
# Prompts and schemas
# --------------------------------------------------------------------------- #
def default_audit_prompt() -> str:
    """Appendix A.6 (canonical file) plus the monthly addendum."""
    canonical = ext_config.read_prompt(CEFR_PROMPT).rstrip()
    if not canonical:
        raise AuditConfigError(f"the canonical prompt {CEFR_PROMPT!r} is empty")
    return f"{canonical}\n\n{MONTHLY_ADDENDUM}\n"


def default_judge_prompt() -> str:
    """Appendix A.6 (canonical file) plus the judge addendum."""
    canonical = ext_config.read_prompt(CEFR_PROMPT).rstrip()
    if not canonical:
        raise AuditConfigError(f"the canonical prompt {CEFR_PROMPT!r} is empty")
    return f"{canonical}\n\n{JUDGE_ADDENDUM}\n"


_CITATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["utterance_id", "quote"],
    "properties": {
        "utterance_id": {"type": "string", "minLength": 1},
        "quote": {"type": "string", "minLength": 1},
    },
}


def _criteria_schema(*, bands: Sequence[str], with_insufficient: bool) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(AUDIT_CRITERIA),
        "properties": {
            criterion: {
                "type": "object",
                "additionalProperties": False,
                "required": ["band", "citations"],
                "properties": {
                    "band": {
                        "type": "string",
                        "enum": [*bands, *(["insufficient"] if with_insufficient else [])],
                    },
                    "citations": {
                        "type": "array",
                        "maxItems": 4,
                        "items": _CITATION_SCHEMA,
                    },
                },
            }
            for criterion in AUDIT_CRITERIA
        },
    }


#: JSON Schema of one examiner answer (the canonical proposal is in T8.2's note).
AUDIT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["criteria", "priorities"],
    "properties": {
        "criteria": _criteria_schema(bands=AUDIT_BANDS, with_insufficient=True),
        "priorities": {
            "type": "array",
            "minItems": 3,
            "maxItems": 3,
            "items": {"type": "string", "minLength": 1, "maxLength": 200},
        },
    },
}

#: JSON Schema of the judge (fusion) answer.
JUDGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["final_bands", "disagreements", "four_week_plan", "summary_pt"],
    "properties": {
        "final_bands": _criteria_schema(bands=AUDIT_BANDS, with_insufficient=False),
        "disagreements": {
            "type": "array",
            "maxItems": len(AUDIT_CRITERIA),
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["criterion", "bands", "note"],
                "properties": {
                    "criterion": {"type": "string", "enum": list(AUDIT_CRITERIA)},
                    "bands": {
                        "type": "array",
                        "minItems": 2,
                        "maxItems": 4,
                        "items": {"type": "string", "enum": list(AUDIT_BANDS)},
                    },
                    "note": {"type": "string", "minLength": 1, "maxLength": 300},
                },
            },
        },
        "four_week_plan": {
            "type": "array",
            "minItems": 4,
            "maxItems": 4,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["week", "focus_pt"],
                "properties": {
                    "week": {"type": "integer", "minimum": 1, "maximum": 4},
                    "focus_pt": {"type": "string", "minLength": 1, "maxLength": 300},
                },
            },
        },
        "summary_pt": {"type": "string", "minLength": 1, "maxLength": 600},
    },
}


def build_audit_messages(
    evidence: AuditEvidence, *, config: AuditConfig | None = None, prompt: str | None = None
) -> list[Any]:
    """System prompt (A.6 + monthly addendum) and the evidence JSON as the user turn."""
    resolved = config if config is not None else AuditConfig()
    system = default_audit_prompt() if prompt is None else prompt
    if not system.strip():
        raise AuditConfigError("the examiner prompt is empty")
    header = (
        "EVIDENCE (JSON). This is one learner's month of spoken production. "
        "Cite the quotes exactly as they appear in the cited utterance.\n"
    )
    payload = evidence.prompt_payload(config=resolved)
    return [message("system", system), message("user", header + json.dumps(payload, ensure_ascii=False))]


def build_judge_messages(
    evidence: AuditEvidence,
    verdicts: Sequence[ExaminerVerdict],
    *,
    config: AuditConfig | None = None,
    prompt: str | None = None,
) -> list[Any]:
    """System prompt (A.6 + judge addendum) and the evidence plus panel verdicts."""
    resolved = config if config is not None else AuditConfig()
    system = default_judge_prompt() if prompt is None else prompt
    if not system.strip():
        raise AuditConfigError("the judge prompt is empty")
    payload = {
        "evidence": evidence.prompt_payload(config=resolved),
        "examiners": [verdict.as_dict() for verdict in verdicts],
    }
    header = (
        "JUDGE INPUT (JSON). Reconcile the examiners over this month of evidence; "
        "cite the quotes exactly as they appear in the cited utterance.\n"
    )
    return [message("system", system), message("user", header + json.dumps(payload, ensure_ascii=False))]


# --------------------------------------------------------------------------- #
# Verdicts and citation validation
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class Citation:
    """One verbatim quote of a real month utterance."""

    utterance_id: str
    quote: str

    def as_dict(self) -> dict[str, str]:
        return {"utterance_id": self.utterance_id, "quote": self.quote}


@dataclass(frozen=True, slots=True)
class ExaminerVerdict:
    """One panel examiner answer, already restricted to anchored bands."""

    profile: str
    bands: Mapping[str, str] = field(default_factory=dict)
    citations: Mapping[str, tuple[Citation, ...]] = field(default_factory=dict)
    priorities: tuple[str, ...] = ()
    dropped: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "profile": self.profile,
            "bands": dict(self.bands),
            "citations": {
                criterion: [citation.as_dict() for citation in citations]
                for criterion, citations in self.citations.items()
            },
            "priorities": list(self.priorities),
            "dropped": list(self.dropped),
        }


@dataclass(frozen=True, slots=True)
class FusionVerdict:
    """The judge answer: final bands, disagreements and the four-week plan."""

    bands: Mapping[str, str] = field(default_factory=dict)
    citations: Mapping[str, tuple[Citation, ...]] = field(default_factory=dict)
    disagreements: tuple[Mapping[str, Any], ...] = ()
    four_week_plan: tuple[Mapping[str, Any], ...] = ()
    summary_pt: str = ""
    dropped: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "bands": dict(self.bands),
            "citations": {
                criterion: [citation.as_dict() for citation in citations]
                for criterion, citations in self.citations.items()
            },
            "disagreements": [dict(item) for item in self.disagreements],
            "four_week_plan": [dict(item) for item in self.four_week_plan],
            "summary_pt": self.summary_pt,
            "dropped": list(self.dropped),
        }


def _anchor_citations(
    raw: Any,
    evidence: AuditEvidence,
    *,
    config: AuditConfig,
) -> list[Citation]:
    """Keep only citations whose quote is a verbatim span of the cited utterance."""
    by_utterance = evidence.utterance_index()
    anchors: list[Citation] = []
    for entry in raw if isinstance(raw, list) else []:
        if not isinstance(entry, Mapping):
            continue
        utterance_id = str(entry.get("utterance_id") or "").strip()
        quote = " ".join(str(entry.get("quote") or "").split())
        sample = by_utterance.get(utterance_id)
        if sample is None or len(quote) < config.min_quote_chars:
            continue
        if len(quote) > config.max_quote_chars:
            quote = quote[: config.max_quote_chars]
        if normalise_text(quote) not in normalise_text(sample.verbatim):
            continue
        anchors.append(Citation(utterance_id=utterance_id, quote=quote))
    return anchors


def validate_examiner(
    data: Mapping[str, Any],
    evidence: AuditEvidence,
    *,
    config: AuditConfig | None = None,
    profile: str = "",
) -> ExaminerVerdict:
    """Keep only examiner bands backed by a verbatim citation of the month."""
    resolved = config if config is not None else AuditConfig()
    criteria = data.get("criteria")
    if not isinstance(criteria, Mapping):
        raise InsufficientAuditEvidenceError("the examiner answer has no 'criteria' object")
    bands: dict[str, str] = {}
    citations: dict[str, tuple[Citation, ...]] = {}
    dropped: list[str] = []
    for criterion in AUDIT_CRITERIA:
        raw = criteria.get(criterion)
        if not isinstance(raw, Mapping):
            dropped.append(criterion)
            continue
        band = str(raw.get("band") or "").strip().upper()
        if band not in {*AUDIT_BANDS, "INSUFFICIENT"}:
            dropped.append(criterion)
            continue
        if band == "INSUFFICIENT":
            bands[criterion] = "insufficient"
            continue
        anchors = _anchor_citations(raw.get("citations"), evidence, config=resolved)
        if not anchors:
            dropped.append(criterion)
            continue
        bands[criterion] = band
        citations[criterion] = tuple(anchors)
    priorities_raw = data.get("priorities")
    priorities = tuple(
        str(item).strip()[:200]
        for item in (priorities_raw if isinstance(priorities_raw, list) else [])
        if str(item).strip()
    )[:3]
    return ExaminerVerdict(
        profile=profile,
        bands=bands,
        citations=citations,
        priorities=priorities,
        dropped=tuple(dropped),
    )


def validate_fusion(
    data: Mapping[str, Any],
    evidence: AuditEvidence,
    verdicts: Sequence[ExaminerVerdict],
    *,
    config: AuditConfig | None = None,
) -> FusionVerdict:
    """Validate the judge answer: every final band needs its own anchored citation."""
    resolved = config if config is not None else AuditConfig()
    del verdicts  # the raw panel travels in the messages; the judge is the reconciler
    raw_bands = data.get("final_bands")
    if not isinstance(raw_bands, Mapping):
        raise InsufficientAuditEvidenceError("the judge answer has no 'final_bands' object")
    bands: dict[str, str] = {}
    citations: dict[str, tuple[Citation, ...]] = {}
    missing: list[str] = []
    for criterion in AUDIT_CRITERIA:
        raw = raw_bands.get(criterion)
        if not isinstance(raw, Mapping):
            missing.append(criterion)
            continue
        band = str(raw.get("band") or "").strip().upper()
        anchors = _anchor_citations(raw.get("citations"), evidence, config=resolved)
        if band not in AUDIT_BANDS or not anchors:
            missing.append(criterion)
            continue
        bands[criterion] = band
        citations[criterion] = tuple(anchors)
    if missing:
        raise InsufficientAuditEvidenceError(
            "the judge cannot anchor every criterion on a verbatim sample: " + ", ".join(missing),
            missing=missing,
        )
    disagreements: list[Mapping[str, Any]] = []
    raw_disagreements = data.get("disagreements")
    for entry in raw_disagreements if isinstance(raw_disagreements, list) else []:
        if not isinstance(entry, Mapping):
            continue
        criterion = str(entry.get("criterion") or "").strip()
        raw_values = entry.get("bands")
        values = [
            str(value).strip().upper()
            for value in (raw_values if isinstance(raw_values, list) else [])
            if str(value).strip().upper() in AUDIT_BANDS
        ]
        note = str(entry.get("note") or "").strip()[:300]
        if criterion not in AUDIT_CRITERIA or len(values) < 2:
            continue
        disagreements.append({"criterion": criterion, "bands": values, "note": note})
    plan: list[Mapping[str, Any]] = []
    raw_plan = data.get("four_week_plan")
    seen_weeks: set[int] = set()
    for entry in raw_plan if isinstance(raw_plan, list) else []:
        if not isinstance(entry, Mapping):
            continue
        week = entry.get("week")
        focus = str(entry.get("focus_pt") or "").strip()[:300]
        if isinstance(week, bool) or not isinstance(week, int) or not 1 <= week <= 4:
            continue
        if week in seen_weeks or not focus:
            continue
        seen_weeks.add(week)
        plan.append({"week": week, "focus_pt": focus})
    plan.sort(key=lambda item: int(item["week"]))
    if len(plan) != 4:
        raise InsufficientAuditEvidenceError(
            "the judge did not return the four weeks of the plan",
            missing=["four_week_plan"],
        )
    summary = str(data.get("summary_pt") or "").strip()[:600]
    if not summary:
        raise InsufficientAuditEvidenceError(
            "the judge answer has no 'summary_pt'", missing=["summary_pt"]
        )
    return FusionVerdict(
        bands=bands,
        citations=citations,
        disagreements=tuple(disagreements),
        four_week_plan=tuple(plan),
        summary_pt=summary,
    )


# --------------------------------------------------------------------------- #
# Provider calls
# --------------------------------------------------------------------------- #
async def _record_usage(
    usage: Any, *, profile: str, session: AsyncSession | None, source: str
) -> None:
    """``ep.provider_usage`` row of one panel/judge call (T2.3), best effort."""
    if session is None:
        return
    try:
        from app.ext.telemetry.usage import usage_from_completion

        await usage_from_completion(
            usage,
            profile=profile,
            meta={"source": source},
            session=session,
        )
    except Exception:  # noqa: BLE001 - telemetry never breaks the audit
        logger.warning("could not record the %s usage row", source, exc_info=True)


async def assess_month(
    evidence: AuditEvidence,
    *,
    router: Any | None = None,
    config: AuditConfig | None = None,
    session: AsyncSession | None = None,
    prompt: str | None = None,
) -> tuple[ExaminerVerdict, ...]:
    """Call every panel profile (A.6) and validate the citations of each answer."""
    resolved = config if config is not None else load_audit_config()
    messages = build_audit_messages(evidence, config=resolved, prompt=prompt)
    engine = router or default_router()

    async def one(profile: str) -> ExaminerVerdict:
        ext_config.profile(profile)
        result = await engine.structured(
            profile,
            messages,
            AUDIT_SCHEMA,
            schema_name=SCHEMA_NAME,
            max_retries=1,
        )
        await _record_usage(
            result.usage, profile=profile, session=session, source="cefr_audit"
        )
        return validate_examiner(result.data, evidence, config=resolved, profile=profile)

    return tuple(await asyncio.gather(*(one(profile) for profile in resolved.panel_profiles)))


async def judge_verdicts(
    evidence: AuditEvidence,
    verdicts: Sequence[ExaminerVerdict],
    *,
    router: Any | None = None,
    config: AuditConfig | None = None,
    session: AsyncSession | None = None,
    prompt: str | None = None,
) -> FusionVerdict:
    """Run the separate A.6 judge call and validate the fusion verdict."""
    resolved = config if config is not None else load_audit_config()
    messages = build_judge_messages(evidence, verdicts, config=resolved, prompt=prompt)
    ext_config.profile(resolved.judge_profile)
    result = await (router or default_router()).structured(
        resolved.judge_profile,
        messages,
        JUDGE_SCHEMA,
        schema_name=JUDGE_SCHEMA_NAME,
        max_retries=1,
    )
    await _record_usage(
        result.usage, profile=resolved.judge_profile, session=session, source="cefr_audit_judge"
    )
    return validate_fusion(result.data, evidence, verdicts, config=resolved)


# --------------------------------------------------------------------------- #
# Fusion text and storage
# --------------------------------------------------------------------------- #
def audit_marker(month_start: date) -> str:
    """The machine-readable marker that makes one month idempotent."""
    return FUSION_MARKER.format(month=month_key(month_start))


def audited_month(text: str | None) -> str | None:
    """The ``YYYY-MM`` marker of a stored fusion text (``None`` when absent)."""
    if not text:
        return None
    match = FUSION_MARKER_RE.search(str(text))
    return None if match is None else match.group(1)


def build_fusion_audit_md(
    evidence: AuditEvidence,
    verdicts: Sequence[ExaminerVerdict],
    fusion: FusionVerdict,
    *,
    config: AuditConfig | None = None,
    now: datetime | None = None,
) -> str:
    """Render the fusion verdict as the Markdown *data* stored in ``fusion_audit_md``."""
    del config  # reserved: the text is complete without the panel configuration
    instant = now or utcnow()
    lines: list[str] = [
        audit_marker(evidence.month_start),
        "",
        f"# Auditoria CEFR · {evidence.month}",
        "",
        (
            f"Evidência: {len(evidence.sessions)} gravação(ões), "
            f"{evidence.spoken_words} palavras faladas, "
            f"{len(evidence.snapshots)} snapshot(s) semanal(is)."
        ),
        "",
        "## Bandas finais",
        "",
    ]
    for criterion in AUDIT_CRITERIA:
        band = fusion.bands.get(criterion, "insufficient")
        anchors = fusion.citations.get(criterion, ())
        quotes = "; ".join(
            f"{citation.utterance_id}: “{citation.quote}”" for citation in anchors[:2]
        )
        lines.append(f"- **{criterion}**: {band}" + (f" — {quotes}" if quotes else ""))
    lines.extend(["", "## Concordância dos examinadores", ""])
    if verdicts:
        for verdict in verdicts:
            bands = ", ".join(
                f"{criterion}: {verdict.bands[criterion]}"
                for criterion in AUDIT_CRITERIA
                if criterion in verdict.bands
            )
            lines.append(f"- {verdict.profile}: {bands or 'sem bandas ancoradas'}")
    else:  # pragma: no cover - the panel always has at least one profile
        lines.append("- sem examinadores")
    lines.extend(["", "## Divergências", ""])
    if fusion.disagreements:
        for item in fusion.disagreements:
            bands = " vs ".join(str(band) for band in item.get("bands") or ())
            lines.append(f"- {item.get('criterion')}: {bands} — {item.get('note') or ''}".rstrip())
    else:
        lines.append("- Nenhuma divergência de mais de uma banda.")
    lines.extend(["", "## Plano das 4 semanas", ""])
    for item in fusion.four_week_plan:
        lines.append(f"{item.get('week')}. {item.get('focus_pt')}")
    lines.extend(
        [
            "",
            "## Resumo",
            "",
            fusion.summary_pt,
            "",
            f"_Gerado em {weekly_iso(instant)}._",
            "",
        ]
    )
    return "\n".join(lines)


def _audit_snapshot_statement(user_id: int, month_start: date) -> Any:
    weeks = month_week_starts(month_start)
    first = weeks[0] if weeks else month_start
    return (
        select(CefrSnapshot)
        .where(
            CefrSnapshot.user_id == int(user_id),
            CefrSnapshot.week_start >= first,
            CefrSnapshot.week_start < month_end(month_start),
        )
        .order_by(CefrSnapshot.week_start.desc())
        .limit(1)
    )


async def find_audit_snapshot(
    session: AsyncSession, user_id: int, month_start: date
) -> CefrSnapshot | None:
    """The weekly snapshot that holds the fusion text of the month (newest week)."""
    statement = _audit_snapshot_statement(user_id, month_start)
    return (await session.execute(statement)).scalar_one_or_none()


async def existing_audit(
    session: AsyncSession, user_id: int, month_start: date
) -> tuple[CefrSnapshot, str] | None:
    """The stored fusion text of the month, when the job already ran for it."""
    row = await find_audit_snapshot(session, user_id, month_start)
    if row is None:
        return None
    text = row.fusion_audit_md
    if audited_month(text) != month_key(month_start):
        return None
    return row, str(text)


async def store_fusion_audit(
    session: AsyncSession,
    *,
    user_id: int,
    month_start: date,
    text: str,
) -> CefrSnapshot:
    """Write the fusion text to the month's newest weekly snapshot (idempotent)."""
    if audited_month(text) != month_key(month_start):
        raise AuditConfigError("the fusion text does not carry the month marker")
    row = await find_audit_snapshot(session, user_id, month_start)
    if row is None:
        raise NoAuditSnapshotError(
            f"user {user_id} has no weekly snapshot to attach the audit of "
            f"{month_key(month_start)}"
        )
    row.fusion_audit_md = text
    await session.flush()
    return row


# --------------------------------------------------------------------------- #
# Gate and job
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class AuditGate:
    """Whether the month can be audited, and the documented reason when not."""

    allowed: bool
    reason: str


def _router_is_offline(router: Any) -> bool:
    """True when the router is the deterministic offline ``FakeRouter``."""
    try:
        from llm_router import FakeRouter
    except ImportError:  # pragma: no cover - the router is a hard dependency
        return False
    return isinstance(router, FakeRouter)


def audit_gate(
    evidence: AuditEvidence,
    *,
    config: AuditConfig | None = None,
    router: Any = None,
    month_start: date | None = None,
    now: datetime | None = None,
) -> AuditGate:
    """The monthly gate: disabled, offline, unfinished month or not enough evidence."""
    resolved = config if config is not None else load_audit_config()
    month = month_start if month_start is not None else evidence.month_start
    if not resolved.enabled:
        return AuditGate(False, "disabled")
    engine = router if router is not None else default_router()
    if resolved.require_provider and _router_is_offline(engine):
        return AuditGate(False, "no_provider_key")
    if not month_is_complete(month, now=now):
        return AuditGate(False, "month_in_progress")
    if not evidence.has_evidence:
        return AuditGate(False, "no_learner_evidence")
    if len(evidence.sessions) < resolved.min_sessions:
        return AuditGate(False, "insufficient_sessions")
    if evidence.spoken_words < resolved.min_spoken_words:
        return AuditGate(False, "insufficient_evidence")
    if not evidence.snapshots:
        return AuditGate(False, "no_snapshot_to_attach")
    return AuditGate(True, "ok")


@dataclass(frozen=True, slots=True)
class AuditOutcome:
    """What the job did for one learner/month (written or skipped, with why)."""

    user_id: int
    month: str
    audited: bool
    reason: str
    snapshot_week_start: date | None = None
    fusion_md: str | None = None
    panel: tuple[Mapping[str, Any], ...] = ()
    missing: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "user_id": self.user_id,
            "month": self.month,
            "audited": self.audited,
            "reason": self.reason,
            "snapshot_week_start": (
                None if self.snapshot_week_start is None else self.snapshot_week_start.isoformat()
            ),
            "missing": list(self.missing),
        }
        if self.fusion_md is not None:
            payload["fusion_audit_md"] = self.fusion_md
        if self.panel:
            payload["panel"] = [dict(item) for item in self.panel]
        return payload


async def audit_user_month(
    session: AsyncSession,
    user_id: int,
    month: Any = None,
    *,
    router: Any | None = None,
    config: AuditConfig | None = None,
    now: datetime | None = None,
    force: bool = False,
    engines: Sequence[str] | None = None,
) -> AuditOutcome:
    """Audit one learner/month, or skip with a documented reason."""
    resolved = config if config is not None else load_audit_config()
    instant = now or utcnow()
    month_start = parse_month(month, today=instant.date())
    key = month_key(month_start)
    existing = await existing_audit(session, user_id, month_start)
    if existing is not None and not force:
        row, text = existing
        logger.info("cefr audit: user %s / %s already audited; skipped", user_id, key)
        return AuditOutcome(
            user_id=int(user_id),
            month=key,
            audited=False,
            reason="already_audited",
            snapshot_week_start=row.week_start,
            fusion_md=text,
        )
    evidence = await load_month_evidence(
        session, int(user_id), month_start, config=resolved, engines=engines
    )
    gate = audit_gate(
        evidence, config=resolved, router=router, month_start=month_start, now=instant
    )
    if not gate.allowed:
        logger.info("cefr audit: user %s / %s skipped: %s", user_id, key, gate.reason)
        return AuditOutcome(
            user_id=int(user_id), month=key, audited=False, reason=gate.reason
        )
    try:
        verdicts = await assess_month(
            evidence, router=router, config=resolved, session=session
        )
        if not any(verdict.bands for verdict in verdicts):
            raise InsufficientAuditEvidenceError(
                "the panel cited no verbatim sample of the month"
            )
        fusion = await judge_verdicts(
            evidence, verdicts, router=router, config=resolved, session=session
        )
        text = build_fusion_audit_md(evidence, verdicts, fusion, config=resolved, now=instant)
    except InsufficientAuditEvidenceError as error:
        logger.warning("cefr audit: user %s / %s refused: %s", user_id, key, error)
        return AuditOutcome(
            user_id=int(user_id),
            month=key,
            audited=False,
            reason="insufficient_evidence",
            missing=error.missing,
        )
    row = await store_fusion_audit(
        session, user_id=int(user_id), month_start=month_start, text=text
    )
    logger.info(
        "cefr audit: user %s / %s written to the snapshot of %s",
        user_id,
        key,
        row.week_start,
    )
    return AuditOutcome(
        user_id=int(user_id),
        month=key,
        audited=True,
        reason="written",
        snapshot_week_start=row.week_start,
        fusion_md=text,
        panel=tuple(verdict.as_dict() for verdict in verdicts),
    )


async def run_monthly_audit(
    session: AsyncSession,
    *,
    month: Any = None,
    user_ids: Sequence[int] | None = None,
    router: Any | None = None,
    config: AuditConfig | None = None,
    now: datetime | None = None,
    force: bool = False,
    engines: Sequence[str] | None = None,
) -> tuple[AuditOutcome, ...]:
    """The callable monthly job: audit every learner (or the given ones) for a month."""
    instant = now or utcnow()
    month_start = parse_month(month, today=instant.date())
    targets = (
        [int(user_id) for user_id in user_ids]
        if user_ids is not None
        else list(await eligible_users(session, month_start))
    )
    resolved = config if config is not None else load_audit_config()
    outcomes: list[AuditOutcome] = []
    for user_id in targets:
        outcomes.append(
            await audit_user_month(
                session,
                user_id,
                month_start,
                router=router,
                config=resolved,
                now=instant,
                force=force,
                engines=engines,
            )
        )
    audited = sum(1 for outcome in outcomes if outcome.audited)
    logger.info(
        "cefr audit of %s: %d/%d learner(s) audited",
        month_key(month_start),
        audited,
        len(outcomes),
    )
    return tuple(outcomes)


# --------------------------------------------------------------------------- #
# Worker group (cefr.audit)
# --------------------------------------------------------------------------- #
async def handle(envelope: Envelope) -> None:
    """Consume ``cefr.audit`` (the proposed monthly producer of §3.7)."""
    if envelope.event not in EVENTS:
        logger.warning("cefr_audit worker ignored unexpected event %r", envelope.event)
        return
    payload = dict(envelope.payload or {})
    month = payload.get("month") or payload.get("month_start")
    async with session_scope() as session:
        await run_monthly_audit(session, month=month)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
async def _cli_run(args: argparse.Namespace) -> list[AuditOutcome]:
    async with session_scope() as session:
        return list(
            await run_monthly_audit(
                session,
                month=args.month,
                user_ids=args.user_id,
                force=bool(args.force),
            )
        )


async def _cli_show(args: argparse.Namespace) -> str | None:
    if args.user_id is None:
        raise AuditConfigError("show requires --user-id")
    month_start = parse_month(args.month)
    async with session_scope() as session:
        existing = await existing_audit(session, int(args.user_id), month_start)
    return None if existing is None else existing[1]


def main(argv: Sequence[str] | None = None) -> int:
    """Entrypoint: ``python -m app.ext.cefr.audit {run,show}``."""
    parser = argparse.ArgumentParser(
        prog="python -m app.ext.cefr.audit",
        description="Monthly multimodal CEFR audit (ROADMAP T8.2).",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    run_parser = subparsers.add_parser("run", help="run the monthly audit")
    run_parser.add_argument("--month", default=None, help="ISO month (default: previous month)")
    run_parser.add_argument(
        "--user-id", type=int, action="append", default=None, help="audit only this learner"
    )
    run_parser.add_argument("--force", action="store_true", help="re-audit an audited month")
    run_parser.add_argument("--json", action="store_true", dest="as_json")
    show_parser = subparsers.add_parser("show", help="print the stored fusion text")
    show_parser.add_argument("--month", default=None, help="ISO month (default: previous month)")
    show_parser.add_argument("--user-id", type=int, required=True)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    if args.command == "show":
        text = asyncio.run(_cli_show(args))
        if text is None:
            print("no stored audit for that month")
            return 0
        print(text)
        return 0
    outcomes = asyncio.run(_cli_run(args))
    if args.as_json:
        print(json.dumps([outcome.as_dict() for outcome in outcomes], ensure_ascii=False))
    else:
        for outcome in outcomes:
            status = "auditado" if outcome.audited else f"ignorado ({outcome.reason})"
            print(f"user {outcome.user_id} / {outcome.month}: {status}")
    return 0


__all__ = [
    "AUDIT_BANDS",
    "AUDIT_CRITERIA",
    "AUDIT_SCHEMA",
    "CEFR_PROMPT",
    "DEFAULT_JUDGE_PROFILE",
    "DEFAULT_PANEL_PROFILES",
    "EVENTS",
    "FUSION_MARKER",
    "GROUP",
    "JUDGE_SCHEMA",
    "MONTHLY_ADDENDUM",
    "AuditConfig",
    "AuditConfigError",
    "AuditError",
    "AuditEvidence",
    "AuditGate",
    "AuditOutcome",
    "AuditSample",
    "AuditSession",
    "AuditSnapshot",
    "Citation",
    "ExaminerVerdict",
    "FusionVerdict",
    "InsufficientAuditEvidenceError",
    "NoAuditSnapshotError",
    "assess_month",
    "audit_gate",
    "audit_marker",
    "audit_user_month",
    "audited_month",
    "build_audit_messages",
    "build_fusion_audit_md",
    "build_judge_messages",
    "default_audit_prompt",
    "default_judge_prompt",
    "eligible_users",
    "existing_audit",
    "find_audit_snapshot",
    "handle",
    "judge_verdicts",
    "load_audit_config",
    "load_month_evidence",
    "load_month_snapshots",
    "main",
    "month_end",
    "month_is_complete",
    "month_key",
    "month_start_of",
    "month_week_starts",
    "month_window",
    "parse_month",
    "previous_month",
    "run_monthly_audit",
    "store_fusion_audit",
    "validate_examiner",
    "validate_fusion",
]


if __name__ == "__main__":  # pragma: no cover - module entrypoint
    raise SystemExit(main())

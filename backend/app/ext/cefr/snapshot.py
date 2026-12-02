"""Weekly CEFR snapshot job (ROADMAP §7 T7.2, §3.4, §3.5 ``ep.cefr_snapshots``).

Once a week the system freezes where the learner stands on the five CEFR axes of
the table — pronunciation, fluency, grammar, vocabulary and coherence — plus the
two measured series (``pb_interference_index``, ``filler_rate_per_100w``) and the
fluency aggregates (``wpm``, ``mean_length_run``).  The row is idempotent:
``UNIQUE (user_id, week_start)`` plus the upsert of
:func:`app.ext.db.repo.upsert_cefr_snapshot`, so a re-run of the same week
refreshes the axes and never duplicates or blanks one.

Two rubric sources, exactly as §7 T7.2 requires (ADR proposal in
``.work/roadmap/T7.2.md``):

``speechace``
    When the budget profile turns ``capt_cefr`` on (``ultra``, §2.5) and the week
    has at least one measured ``cefr_score`` in ``ep.utterances.speechace_json``,
    ``cefr_pron`` is the Speechace band of the week.  The band of the week is the
    modal band and, on a tie, the **lower** one — never round up.
``rubric``
    Otherwise the snapshot is built from evidence the platform owns:

    * ``cefr_pron`` — the measured Azure pronunciation assessment of the week
      (``accuracy``/``pron``/``prosody``/``fluency`` overall scores, validated
      against ``content/schemas/acoustic_evidence.json``), mapped to a band by the
      documented thresholds;
    * ``cefr_fluency`` — the measured ``wpm``, ``mean_length_run`` and
      ``filler_rate_per_100w`` of the week, mapped to a band by the documented
      thresholds;
    * ``cefr_grammar``/``cefr_vocab``/``cefr_coherence`` — one structured
      assessment of the week with the canonical Appendix A.6 examiner prompt plus
      the weekly addendum below.  **Every band must cite at least one verbatim
      sample**: a quote that does not appear in the cited utterance is dropped and
      an axis with no anchored citation is not written.  Nothing is invented.

    A measured axis always wins over the examiner's opinion (principle P3): the
    model fills only the axes no measurement covers.

Refusals (no row is written, so the historical series never contains a guess):

* ``no_learner_evidence`` — the week has no learner word at all;
* ``insufficient_evidence`` — the five axes cannot all be anchored (e.g. the
  examiner cited nothing that exists, or a measured axis is missing).

The job is a worker group of ``weekly.tick`` (§3.7: ``weekly.tick`` →
``cefr_snapshot``), with :func:`run_weekly_snapshot` as the callable used by the
CLI (``python -m app.ext.cefr snapshot``) and by tests.  There is no scheduler in
the repository yet; the wiring proposal is in ``.work/roadmap/T7.2.md``.
"""

from __future__ import annotations

import csv
import io
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.cefr.index import (
    ErrorObservation,
    InterferenceIndex,
    interference_index,
    taxonomy_weights,
)
from app.ext.core import config as ext_config
from app.ext.core.clock import utcnow
from app.ext.db import repo
from app.ext.db.models import CefrSnapshot, ErrorNode, Utterance
from app.ext.db.session import session_scope
from app.ext.events import Envelope
from app.ext.insights import acoustic as acoustic_evidence
from app.ext.insights.evidence import normalise_text
from app.ext.insights.llm import default_router, message
from app.ext.verbatim.metrics import filler_hits, tokenize

logger = logging.getLogger(__name__)

#: Worker group of the shared ``app.ext.workers`` seam (§6.3).
GROUP = "cefr_snapshot"

#: The event this group consumes (§3.7: ``weekly.tick`` → ``cefr_snapshot``).
EVENTS: tuple[str, ...] = ("weekly.tick",)

#: Canonical CEFR bands of ``ep.cefr_snapshots`` (``A0..C2``, §3.5).
CEFR_BANDS: tuple[str, ...] = ("A0", "A1", "A2", "B1", "B2", "C1", "C2")

#: Criterion names of the structured assessment (Appendix A.6 descriptors).
RUBRIC_CRITERIA: tuple[str, ...] = (
    "phonological_control",
    "fluency",
    "accuracy",
    "range",
    "coherence",
)

#: Canonical prompt generated from Appendix A.6 (``content/prompts``).
CEFR_PROMPT = "cefr_auditor.txt"

#: Provider profile of the assessment call (ROADMAP §3.6, §7 T3.5/T7.2).
DIAGNOSTIC_PROFILE = "diagnostic_frontier"

#: ``schema_name`` sent to the provider.
SCHEMA_NAME = "cefr_assessment"

#: A week is Monday 00:00 UTC → next Monday 00:00 UTC (``created_at`` is UTC, ADR-006).
WEEK_DAYS = 7

#: Fallback weight of each measured Azure overall score in the pronunciation band.
PRON_SCORE_WEIGHTS: dict[str, float] = {
    "accuracy_score": 0.4,
    "pron_score": 0.3,
    "prosody_score": 0.2,
    "fluency_score": 0.1,
}

#: Pronunciation composite → band (minimum composite score of each band).
PRON_BAND_THRESHOLDS: tuple[tuple[str, float], ...] = (
    ("C2", 92.0),
    ("C1", 85.0),
    ("B2", 75.0),
    ("B1", 65.0),
    ("A2", 50.0),
    ("A1", 35.0),
)

#: Speech rate (words/minute) → band (minimum wpm of each band).
WPM_BAND_THRESHOLDS: tuple[tuple[str, float], ...] = (
    ("C2", 170.0),
    ("C1", 150.0),
    ("B2", 120.0),
    ("B1", 100.0),
    ("A2", 70.0),
    ("A1", 40.0),
)

#: Mean length of run (words) → band (minimum MLR of each band).
MLR_BAND_THRESHOLDS: tuple[tuple[str, float], ...] = (
    ("C2", 15.0),
    ("C1", 12.0),
    ("B2", 9.0),
    ("B1", 7.0),
    ("A2", 5.0),
    ("A1", 3.0),
)

#: Fillers per 100 words → band (maximum filler rate of each band).
FILLER_BAND_THRESHOLDS: tuple[tuple[str, float], ...] = (
    ("C2", 1.0),
    ("C1", 2.5),
    ("B2", 4.5),
    ("B1", 7.0),
    ("A2", 10.0),
    ("A1", 15.0),
)

#: Weight of each measured fluency metric in the combined fluency band.
FLUENCY_WEIGHTS: dict[str, float] = {
    "wpm": 0.5,
    "mean_length_run": 0.3,
    "filler_rate_per_100w": 0.2,
}

#: Fallback cap of verbatim samples sent to the examiner (prompt-size guard).
DEFAULT_MAX_UTTERANCES = 12

#: Fallback cap of one citation quote sent to the examiner.
DEFAULT_MAX_QUOTE_CHARS = 240

#: Shortest citation quote accepted as evidence (a single "the" is not a citation).
DEFAULT_MIN_QUOTE_CHARS = 4

#: Columns of the historical CSV export, in order (snapshot series only).
CSV_COLUMNS: tuple[str, ...] = (
    "week_start",
    "source",
    "cefr_pron",
    "cefr_fluency",
    "cefr_grammar",
    "cefr_vocab",
    "cefr_coherence",
    "pb_interference_index",
    "filler_rate_per_100w",
    "wpm",
    "mean_length_run",
    "created_at",
)

#: Addendum that turns Appendix A.6 into the weekly, structured, cited assessment.
WEEKLY_ADDENDUM = """
WEEKLY SNAPSHOT ADDENDUM (ROADMAP T7.2; this replaces the "3 recordings" and
JUDGE instructions above for the weekly job).

You receive ONE learner's last ISO week of spoken evidence as JSON: the filtered
verbatim utterances with their id, the measured fluency metrics, the measured Azure
pronunciation overalls (when present), the measured Speechace CEFR bands (when
present), the week's PB→EN interference index and the list of active error nodes.
There is no judge call: your answer is the examiner's assessment of this week.

Rules:
1. Rate the five criteria of the CEFR Companion Volume: "phonological_control",
   "fluency", "accuracy" (grammar), "range" (vocabulary) and "coherence". Use the
   bands A0, A1, A2, B1, B2, C1, C2, or "insufficient" when the week does not
   support a strict verdict. Be strict: never round up.
2. Every band other than "insufficient" MUST carry at least one citation:
   {"utterance_id": <an id present in the input>, "quote": <a span copied
   VERBATIM from that utterance>}. A quote that is not present in the cited
   utterance, or an unknown utterance id, invalidates the band and the snapshot
   will not be written. Do not invent, translate or rephrase quotes.
3. The measured metrics and acoustic overalls are facts: do not contradict a
   measured value, and do not infer a pronunciation finding from anything else.
4. Return only the structured document requested by the schema. No prose.
""".strip()

#: JSON Schema of the weekly assessment (the provisional canonical proposal is in
#: ``.work/roadmap/T7.2.md``; until it is canonical the schema lives in code).
RUBRIC_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["criteria"],
    "properties": {
        "criteria": {
            "type": "object",
            "additionalProperties": False,
            "required": list(RUBRIC_CRITERIA),
            "properties": {
                criterion: {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["band", "citations"],
                    "properties": {
                        "band": {"type": "string", "enum": [*CEFR_BANDS, "insufficient"]},
                        "citations": {
                            "type": "array",
                            "maxItems": 4,
                            "items": {
                                "type": "object",
                                "additionalProperties": False,
                                "required": ["utterance_id", "quote"],
                                "properties": {
                                    "utterance_id": {"type": "string", "minLength": 1},
                                    "quote": {"type": "string", "minLength": 1},
                                },
                            },
                        },
                    },
                }
                for criterion in RUBRIC_CRITERIA
            },
        }
    },
}


class SnapshotError(RuntimeError):
    """Base class for weekly snapshot failures that are not provider errors."""


class NoEvidenceError(SnapshotError):
    """The week has no learner evidence: no snapshot is written."""


class InsufficientEvidenceError(SnapshotError):
    """One or more CEFR axes cannot be anchored: no snapshot is written."""

    def __init__(self, message: str, *, missing: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.missing = tuple(missing)


class SnapshotConfigError(ValueError):
    """``flags.yaml['cefr']['snapshot']`` is malformed."""


# --------------------------------------------------------------------------- #
# Calendar helpers
# --------------------------------------------------------------------------- #
def week_start_of(day: date) -> date:
    """The Monday of the ISO week that contains ``day``."""
    return day - timedelta(days=day.weekday())


def parse_week_start(value: Any, *, today: date | None = None) -> date:
    """Normalise a snapshot week to its Monday.

    Accepts a ``date``, a ``datetime`` or an ISO-8601 string; ``None`` means the
    current week (``today`` is injectable for tests).
    """
    if value is None:
        return week_start_of(today if today is not None else utcnow().date())
    if isinstance(value, datetime):
        day = value.date()
    elif isinstance(value, date):
        day = value
    else:
        text = str(value).strip()
        try:
            day = date.fromisoformat(text)
        except ValueError as error:
            raise SnapshotConfigError(f"week_start must be an ISO date, got {value!r}") from error
    start = week_start_of(day)
    if day != start:
        raise SnapshotConfigError(
            f"week_start must be a Monday (ISO week start), got {day.isoformat()}"
        )
    return start


def week_window(week_start: date) -> tuple[datetime, datetime]:
    """``[week_start 00:00 UTC, next Monday 00:00 UTC)`` — the evidence window."""
    start = datetime.combine(week_start, time.min, tzinfo=UTC)
    return start, start + timedelta(days=WEEK_DAYS)


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class SnapshotConfig:
    """Configuration of the weekly job (``flags.yaml['cefr']['snapshot']``)."""

    assessment_profile: str = DIAGNOSTIC_PROFILE
    max_utterances: int = DEFAULT_MAX_UTTERANCES
    max_quote_chars: int = DEFAULT_MAX_QUOTE_CHARS
    min_quote_chars: int = DEFAULT_MIN_QUOTE_CHARS
    pron_score_weights: Mapping[str, float] = field(
        default_factory=lambda: dict(PRON_SCORE_WEIGHTS)
    )
    pron_bands: tuple[tuple[str, float], ...] = PRON_BAND_THRESHOLDS
    wpm_bands: tuple[tuple[str, float], ...] = WPM_BAND_THRESHOLDS
    mlr_bands: tuple[tuple[str, float], ...] = MLR_BAND_THRESHOLDS
    filler_bands: tuple[tuple[str, float], ...] = FILLER_BAND_THRESHOLDS
    fluency_weights: Mapping[str, float] = field(
        default_factory=lambda: dict(FLUENCY_WEIGHTS)
    )


def _positive_int(value: Any, *, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise SnapshotConfigError(f"{where} must be a positive integer, got {value!r}")
    return value


def _band_table(value: Any, *, where: str, fallback: tuple[tuple[str, float], ...]) -> Any:
    if value is None:
        return fallback
    if not isinstance(value, Mapping) or not value:
        raise SnapshotConfigError(f"{where} must be a non-empty mapping band -> number")
    table: list[tuple[str, float]] = []
    for band, threshold in value.items():
        name = str(band).upper()
        if name not in CEFR_BANDS:
            raise SnapshotConfigError(f"{where} has unknown CEFR band {band!r}")
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
            raise SnapshotConfigError(f"{where}[{band!r}] must be a number, got {threshold!r}")
        table.append((name, float(threshold)))
    return tuple(sorted(table, key=lambda item: item[1], reverse=True))


def _weight_table(value: Any, *, where: str, fallback: Mapping[str, float]) -> dict[str, float]:
    if value is None:
        return dict(fallback)
    if not isinstance(value, Mapping) or not value:
        raise SnapshotConfigError(f"{where} must be a non-empty mapping of weights")
    table = dict(fallback)
    for key, weight in value.items():
        if str(key) not in table:
            raise SnapshotConfigError(f"{where} has unknown key {key!r}")
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or float(weight) < 0:
            raise SnapshotConfigError(f"{where}[{key!r}] must be a non-negative number")
        table[str(key)] = float(weight)
    if not any(weight > 0 for weight in table.values()):
        raise SnapshotConfigError(f"{where} must have at least one positive weight")
    return table


def load_snapshot_config(flags_data: Mapping[str, Any] | None = None) -> SnapshotConfig:
    """Read ``flags.yaml['cefr']['snapshot']`` with the documented fallbacks."""
    data = flags_data if flags_data is not None else ext_config.flags()
    block = data.get("cefr")
    snapshot = block.get("snapshot") if isinstance(block, Mapping) else None
    fallback = SnapshotConfig()
    if snapshot is None:
        return fallback
    if not isinstance(snapshot, Mapping):
        raise SnapshotConfigError(
            f"flags.yaml['cefr']['snapshot'] must be a mapping, got {snapshot!r}"
        )
    profile = snapshot.get("assessment_profile", fallback.assessment_profile)
    if not isinstance(profile, str) or not profile.strip():
        raise SnapshotConfigError("'cefr.snapshot.assessment_profile' must be a profile name")
    return SnapshotConfig(
        assessment_profile=profile.strip(),
        max_utterances=_positive_int(
            snapshot.get("max_utterances", fallback.max_utterances),
            where="'cefr.snapshot.max_utterances'",
        ),
        max_quote_chars=_positive_int(
            snapshot.get("max_quote_chars", fallback.max_quote_chars),
            where="'cefr.snapshot.max_quote_chars'",
        ),
        min_quote_chars=_positive_int(
            snapshot.get("min_quote_chars", fallback.min_quote_chars),
            where="'cefr.snapshot.min_quote_chars'",
        ),
        pron_score_weights=_weight_table(
            snapshot.get("pron_score_weights"),
            where="'cefr.snapshot.pron_score_weights'",
            fallback=PRON_SCORE_WEIGHTS,
        ),
        pron_bands=_band_table(
            snapshot.get("pron_bands"),
            where="'cefr.snapshot.pron_bands'",
            fallback=PRON_BAND_THRESHOLDS,
        ),
        wpm_bands=_band_table(
            snapshot.get("wpm_bands"),
            where="'cefr.snapshot.wpm_bands'",
            fallback=WPM_BAND_THRESHOLDS,
        ),
        mlr_bands=_band_table(
            snapshot.get("mlr_bands"),
            where="'cefr.snapshot.mlr_bands'",
            fallback=MLR_BAND_THRESHOLDS,
        ),
        filler_bands=_band_table(
            snapshot.get("filler_bands"),
            where="'cefr.snapshot.filler_bands'",
            fallback=FILLER_BAND_THRESHOLDS,
        ),
        fluency_weights=_weight_table(
            snapshot.get("fluency_weights"),
            where="'cefr.snapshot.fluency_weights'",
            fallback=FLUENCY_WEIGHTS,
        ),
    )


# --------------------------------------------------------------------------- #
# Week evidence
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class UtteranceSample:
    """One learner turn of the snapshot week (the unit of citation)."""

    utterance_id: str
    verbatim: str
    words: int
    fillers: int
    at: datetime | None = None
    duration_ms: float | None = None
    wpm: float | None = None
    mean_length_run: float | None = None
    acoustic: Mapping[str, float] = field(default_factory=dict)

    def as_prompt_dict(self, *, max_chars: int) -> dict[str, Any]:
        quote = self.verbatim if len(self.verbatim) <= max_chars else self.verbatim[:max_chars]
        payload: dict[str, Any] = {
            "utterance_id": self.utterance_id,
            "verbatim": quote,
            "words": self.words,
        }
        if self.acoustic:
            payload["acoustic"] = dict(self.acoustic)
        return payload


@dataclass(frozen=True, slots=True)
class WeekEvidence:
    """Everything the weekly snapshot is allowed to reason about."""

    user_id: int
    week_start: date
    samples: tuple[UtteranceSample, ...] = ()
    spoken_words: int = 0
    fillers: int = 0
    duration_ms: float = 0.0
    wpm: float | None = None
    mean_length_run: float | None = None
    filler_rate_per_100w: float | None = None
    acoustic: Mapping[str, float] = field(default_factory=dict)
    speechace_bands: tuple[str, ...] = ()
    error_observations: tuple[ErrorObservation, ...] = ()
    interference: InterferenceIndex | None = None

    @property
    def has_learner_evidence(self) -> bool:
        """True when the week has at least one spoken word to snapshot."""
        return bool(self.samples) and self.spoken_words > 0

    def utterance_index(self) -> dict[str, UtteranceSample]:
        return {sample.utterance_id: sample for sample in self.samples}

    def prompt_payload(self, *, max_utterances: int, max_quote_chars: int) -> dict[str, Any]:
        """The JSON evidence document sent to the examiner (no invented field)."""
        selected = self.samples[-max(1, int(max_utterances)) :]
        return {
            "week_start": self.week_start.isoformat(),
            "spoken_words": self.spoken_words,
            "filler_rate_per_100w": self.filler_rate_per_100w,
            "wpm": self.wpm,
            "mean_length_run": self.mean_length_run,
            "pb_interference_index": None
            if self.interference is None
            else self.interference.index,
            "error_nodes": [
                {
                    "taxonomy": observation.taxonomy,
                    "recurrence_count": observation.recurrence_count,
                    "ewma_mastery": round(float(observation.ewma_mastery), 3),
                }
                for observation in self.error_observations
            ],
            "speechace_cefr_bands": list(self.speechace_bands),
            "acoustic": dict(self.acoustic),
            "utterances": [
                sample.as_prompt_dict(max_chars=max_quote_chars) for sample in selected
            ],
        }


def _metrics_of(row: Utterance) -> Mapping[str, Any]:
    """The persisted ``words_json.metrics`` mapping of one turn (or an empty one)."""
    payload = row.words_json if isinstance(row.words_json, Mapping) else {}
    metrics = payload.get("metrics")
    return metrics if isinstance(metrics, Mapping) else {}


def _words_of(row: Utterance) -> int:
    """Spoken words of one turn: the measured metric, else the verbatim tokens."""
    metrics = _metrics_of(row)
    measured = metrics.get("words")
    if isinstance(measured, int) and not isinstance(measured, bool) and measured >= 0:
        return measured
    return len(tokenize(str(row.transcript_verbatim or "")))


def _fillers_of(row: Utterance) -> int:
    """Fillers of one turn: the canonical column, else the persisted metric."""
    if row.filler_count is not None:
        return max(int(row.filler_count), 0)
    metrics = _metrics_of(row)
    measured = metrics.get("fillers")
    if isinstance(measured, int) and not isinstance(measured, bool):
        return max(measured, 0)
    return len(filler_hits(tokenize(str(row.transcript_verbatim or ""))))


def _metric_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in {float("inf"), float("-inf")}:
        return None
    return number


def _duration_of(row: Utterance) -> float | None:
    metrics = _metrics_of(row)
    measured = _metric_float(metrics.get("duration_ms"))
    if measured is not None and measured > 0:
        return measured
    declared = _metric_float(row.duration_ms)
    return declared if declared is not None and declared > 0 else None


def _speechace_band(row: Utterance) -> str | None:
    """The measured Speechace ``cefr_score`` of one turn (or ``None``)."""
    raw = row.speechace_json
    if not isinstance(raw, Mapping):
        return None
    candidates: list[Any] = [raw.get("cefr_score")]
    evidence = raw.get("evidence")
    if isinstance(evidence, Mapping):
        overall = evidence.get("overall")
        if isinstance(overall, Mapping):
            candidates.append(overall.get("cefr_score"))
    overall = raw.get("overall")
    if isinstance(overall, Mapping):
        candidates.append(overall.get("cefr_score"))
    for candidate in candidates:
        band = str(candidate or "").strip().upper()
        if band in CEFR_BANDS:
            return band
    return None


async def load_week_evidence(
    session: AsyncSession,
    user_id: int,
    week_start: date,
    *,
    engines: Sequence[str] | None = None,
) -> WeekEvidence:
    """Read one learner/week of ``ep`` evidence (no provider call, no write)."""
    start, end = week_window(week_start)
    rows = list(
        (
            await session.execute(
                select(Utterance)
                .where(
                    Utterance.user_id == int(user_id),
                    Utterance.speaker == "learner",
                    Utterance.created_at >= start,
                    Utterance.created_at < end,
                )
                .order_by(Utterance.created_at.asc(), Utterance.turn_index.asc(), Utterance.id)
            )
        )
        .scalars()
        .all()
    )
    selected_engines = tuple(engines) if engines is not None else acoustic_evidence.enabled_engines()
    acoustic_engines = tuple(engine for engine in selected_engines if engine == "azure")
    acoustic_rows = acoustic_evidence.load_acoustic_evidence(rows, engines=acoustic_engines)
    acoustic_by_utterance: dict[str, Mapping[str, float]] = {}
    for item in acoustic_rows:
        if item.engine != "azure":
            continue
        acoustic_by_utterance[item.utterance_id] = dict(item.overall)

    samples: list[UtteranceSample] = []
    speechace_bands: list[str] = []
    for row in rows:
        verbatim = str(row.transcript_verbatim or "").strip()
        if not verbatim:
            continue
        utterance_id = str(row.id)
        words = _words_of(row)
        if words <= 0:
            continue
        if "speechace" in selected_engines:
            band = _speechace_band(row)
            if band is not None:
                speechace_bands.append(band)
        metrics = _metrics_of(row)
        samples.append(
            UtteranceSample(
                utterance_id=utterance_id,
                verbatim=verbatim,
                words=words,
                fillers=_fillers_of(row),
                at=row.created_at,
                duration_ms=_duration_of(row),
                wpm=_metric_float(row.wpm) or _metric_float(metrics.get("wpm")),
                mean_length_run=_metric_float(row.mean_length_run)
                or _metric_float(metrics.get("mean_length_run")),
                acoustic=acoustic_by_utterance.get(utterance_id, {}),
            )
        )
    if not samples:
        return WeekEvidence(user_id=int(user_id), week_start=week_start)

    spoken_words = sum(sample.words for sample in samples)
    fillers = sum(sample.fillers for sample in samples)
    durations = [sample.duration_ms for sample in samples if sample.duration_ms]
    duration_ms = sum(durations) if durations else 0.0
    measured_wpm: float | None = None
    if duration_ms > 0:
        words_timed = sum(sample.words for sample in samples if sample.duration_ms)
        measured_wpm = words_timed / (duration_ms / 60_000.0)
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
    acoustic = _aggregate_acoustic(samples)
    error_observations = await load_error_observations(session, user_id, week_start)
    weights = taxonomy_weights()
    interference = interference_index(
        error_observations, spoken_words=spoken_words, weights=weights
    )
    return WeekEvidence(
        user_id=int(user_id),
        week_start=week_start,
        samples=tuple(samples),
        spoken_words=spoken_words,
        fillers=fillers,
        duration_ms=duration_ms,
        wpm=None if measured_wpm is None else round(measured_wpm, 2),
        mean_length_run=None if measured_mlr is None else round(measured_mlr, 2),
        filler_rate_per_100w=None if filler_rate is None else round(filler_rate, 2),
        acoustic=acoustic,
        speechace_bands=tuple(speechace_bands),
        error_observations=error_observations,
        interference=interference,
    )


def _aggregate_acoustic(samples: Sequence[UtteranceSample]) -> dict[str, float]:
    """Mean of every measured Azure overall score across the week."""
    totals: dict[str, list[float]] = {}
    for sample in samples:
        for key, value in sample.acoustic.items():
            number = _metric_float(value)
            if number is not None:
                totals.setdefault(key, []).append(number)
    return {
        key: round(sum(values) / len(values), 4)
        for key, values in totals.items()
        if values
    }


async def load_error_observations(
    session: AsyncSession, user_id: int, week_start: date
) -> tuple[ErrorObservation, ...]:
    """The ``ep.error_nodes`` observed in the week (the index's evidence)."""
    start, end = week_window(week_start)
    rows = (
        await session.execute(
            select(ErrorNode).where(
                ErrorNode.user_id == int(user_id),
                ErrorNode.last_seen_at >= start,
                ErrorNode.last_seen_at < end,
            )
        )
    ).scalars()
    return tuple(ErrorObservation.from_row(row) for row in rows)


# --------------------------------------------------------------------------- #
# Rubric: measured axes
# --------------------------------------------------------------------------- #
def _band_at_least(value: float, table: Sequence[tuple[str, float]]) -> str:
    """The band whose minimum ``value`` reaches (``A0`` below the lowest entry)."""
    for band, threshold in table:
        if value >= threshold:
            return band
    return CEFR_BANDS[0]


def _band_at_most(value: float, table: Sequence[tuple[str, float]]) -> str:
    """The band whose maximum ``value`` stays within (``A0`` above the highest entry)."""
    for band, threshold in table:
        if value <= threshold:
            return band
    return CEFR_BANDS[0]


def pronunciation_score(overall: Mapping[str, Any], *, weights: Mapping[str, float] | None = None) -> float | None:
    """Weighted mean of the measured pronunciation overalls (available keys only)."""
    table = dict(weights) if weights is not None else PRON_SCORE_WEIGHTS
    pairs: list[tuple[float, float]] = []
    for key, weight in table.items():
        number = _metric_float(overall.get(key))
        if number is None or weight <= 0:
            continue
        pairs.append((max(0.0, min(100.0, number)), float(weight)))
    if not pairs:
        return None
    return sum(value * weight for value, weight in pairs) / sum(weight for _, weight in pairs)


def pronunciation_band(
    overall: Mapping[str, Any], config: SnapshotConfig | None = None
) -> str | None:
    """CEFR band of the measured acoustic evidence, or ``None`` without evidence."""
    resolved = config if config is not None else SnapshotConfig()
    score = pronunciation_score(overall, weights=resolved.pron_score_weights)
    if score is None:
        return None
    return _band_at_least(score, resolved.pron_bands)


def _metric_band_index(
    metric: str, value: float | None, config: SnapshotConfig
) -> tuple[int, float] | None:
    """The band index and weight of one measured fluency metric (``None`` if absent)."""
    weight = float(config.fluency_weights.get(metric, 0.0))
    if value is None or weight <= 0:
        return None
    if metric == "wpm":
        band = _band_at_least(value, config.wpm_bands)
    elif metric == "mean_length_run":
        band = _band_at_least(value, config.mlr_bands)
    else:
        band = _band_at_most(value, config.filler_bands)
    return CEFR_BANDS.index(band), weight


def fluency_band(
    *,
    wpm: float | None,
    mean_length_run: float | None,
    filler_rate_per_100w: float | None,
    config: SnapshotConfig | None = None,
) -> str | None:
    """Combined measured fluency band (weighted mean of the three metric bands).

    The mean is floored: a strong speech rate never rounds a high filler rate up.
    """
    resolved = config if config is not None else SnapshotConfig()
    measured = [
        entry
        for entry in (
            _metric_band_index("wpm", wpm, resolved),
            _metric_band_index("mean_length_run", mean_length_run, resolved),
            _metric_band_index("filler_rate_per_100w", filler_rate_per_100w, resolved),
        )
        if entry is not None
    ]
    if not measured:
        return None
    total_weight = sum(weight for _, weight in measured)
    if total_weight <= 0:
        return None
    weighted = sum(index * weight for index, weight in measured) / total_weight
    return CEFR_BANDS[max(0, min(len(CEFR_BANDS) - 1, int(weighted)))]


def majority_band(bands: Sequence[str]) -> str | None:
    """Modal band of the week; a tie resolves to the **lower** band (never round up)."""
    valid = [band for band in bands if band in CEFR_BANDS]
    if not valid:
        return None
    counts: dict[str, int] = {}
    for band in valid:
        counts[band] = counts.get(band, 0) + 1
    best = max(counts.values())
    tied = [band for band, count in counts.items() if count == best]
    return min(tied, key=CEFR_BANDS.index)


# --------------------------------------------------------------------------- #
# Rubric: the structured examiner assessment (Appendix A.6)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class Citation:
    """One verbatim quote anchored to a learner utterance."""

    utterance_id: str
    quote: str

    def as_dict(self) -> dict[str, str]:
        return {"utterance_id": self.utterance_id, "quote": self.quote}


@dataclass(frozen=True, slots=True)
class RubricAssessment:
    """Validated examiner bands: only anchored criteria survive."""

    bands: Mapping[str, str] = field(default_factory=dict)
    citations: Mapping[str, tuple[Citation, ...]] = field(default_factory=dict)
    dropped: tuple[str, ...] = ()

    def band(self, criterion: str) -> str | None:
        return self.bands.get(criterion)

    def as_dict(self) -> dict[str, Any]:
        return {
            "bands": dict(self.bands),
            "citations": {
                criterion: [citation.as_dict() for citation in citations]
                for criterion, citations in self.citations.items()
            },
            "dropped": list(self.dropped),
        }


def default_assessment_prompt() -> str:
    """Appendix A.6 (canonical file) plus the weekly addendum."""
    canonical = ext_config.read_prompt(CEFR_PROMPT).rstrip()
    if not canonical:
        raise SnapshotConfigError(f"the canonical prompt {CEFR_PROMPT!r} is empty")
    return f"{canonical}\n\n{WEEKLY_ADDENDUM}\n"


def build_assessment_messages(
    evidence: WeekEvidence, *, config: SnapshotConfig | None = None, prompt: str | None = None
) -> list[Any]:
    """System prompt (A.6 + addendum) and the JSON evidence as the user turn."""
    resolved = config if config is not None else SnapshotConfig()
    system = default_assessment_prompt() if prompt is None else prompt
    if not system.strip():
        raise SnapshotConfigError("the examiner prompt is empty")

    payload = evidence.prompt_payload(
        max_utterances=resolved.max_utterances, max_quote_chars=resolved.max_quote_chars
    )
    header = (
        "EVIDENCE (JSON). This is one learner's week of spoken production. "
        "Cite the quotes exactly as they appear in the cited utterance.\n"
    )
    return [message("system", system), message("user", header + json.dumps(payload, ensure_ascii=False))]


async def assess_week(
    evidence: WeekEvidence,
    *,
    router: Any | None = None,
    config: SnapshotConfig | None = None,
    session: AsyncSession | None = None,
    prompt: str | None = None,
) -> RubricAssessment:
    """Call the examiner (structured) and validate its citations.

    A provider failure propagates: the bus retries and nothing is written.  A
    response whose bands are not anchored to real verbatim quotations is *not*
    retried — it is a refusal (:class:`InsufficientEvidenceError`).
    """
    resolved = config if config is not None else load_snapshot_config()
    ext_config.profile(resolved.assessment_profile)
    messages = build_assessment_messages(evidence, config=resolved, prompt=prompt)
    result = await (router or default_router()).structured(
        resolved.assessment_profile,
        messages,
        RUBRIC_SCHEMA,
        schema_name=SCHEMA_NAME,
        max_retries=1,
    )
    data = dict(result.data or {})
    await _record_assessment_usage(result.usage, resolved, session)
    return validate_assessment(data, evidence, config=resolved)


async def _record_assessment_usage(
    usage: Any, config: SnapshotConfig, session: AsyncSession | None
) -> None:
    """``ep.provider_usage`` row of the examiner call (T2.3), best effort."""
    if session is None:
        return
    try:
        from app.ext.telemetry.usage import usage_from_completion

        await usage_from_completion(
            usage,
            profile=config.assessment_profile,
            meta={"source": "cefr_snapshot"},
            session=session,
        )
    except Exception:  # noqa: BLE001 - telemetry never breaks the snapshot
        logger.warning("could not record the examiner usage row", exc_info=True)


def validate_assessment(
    data: Mapping[str, Any],
    evidence: WeekEvidence,
    *,
    config: SnapshotConfig | None = None,
) -> RubricAssessment:
    """Keep only bands backed by a verbatim citation of the week.

    Every surviving criterion has at least one :class:`Citation` whose
    ``utterance_id`` is a learner turn of the week and whose quote is a verbatim
    span of that turn (case-folded, whitespace-normalised).  Everything else is
    dropped and the caller refuses to write the snapshot.
    """
    resolved = config if config is not None else SnapshotConfig()
    criteria = data.get("criteria")
    if not isinstance(criteria, Mapping):
        raise InsufficientEvidenceError("the examiner answer has no 'criteria' object")
    by_utterance = evidence.utterance_index()
    bands: dict[str, str] = {}
    citations: dict[str, tuple[Citation, ...]] = {}
    dropped: list[str] = []
    for criterion in RUBRIC_CRITERIA:
        raw = criteria.get(criterion)
        if not isinstance(raw, Mapping):
            dropped.append(criterion)
            continue
        band = str(raw.get("band") or "").strip().upper()
        anchors: list[Citation] = []
        raw_citations = raw.get("citations")
        for entry in raw_citations if isinstance(raw_citations, list) else []:
            if not isinstance(entry, Mapping):
                continue
            utterance_id = str(entry.get("utterance_id") or "").strip()
            quote = " ".join(str(entry.get("quote") or "").split())
            sample = by_utterance.get(utterance_id)
            if sample is None or len(quote) < resolved.min_quote_chars:
                continue
            if len(quote) > resolved.max_quote_chars:
                quote = quote[: resolved.max_quote_chars]
            if normalise_text(quote) not in normalise_text(sample.verbatim):
                continue
            anchors.append(Citation(utterance_id=utterance_id, quote=quote))
        if band not in CEFR_BANDS or not anchors:
            dropped.append(criterion)
            continue
        bands[criterion] = band
        citations[criterion] = tuple(anchors)
    return RubricAssessment(
        bands=bands, citations=citations, dropped=tuple(dropped)
    )


# --------------------------------------------------------------------------- #
# Snapshot computation and persistence
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class SnapshotDraft:
    """One computed weekly row, ready for the idempotent upsert."""

    user_id: int
    week_start: date
    source: str
    cefr_pron: str
    cefr_fluency: str
    cefr_grammar: str
    cefr_vocab: str
    cefr_coherence: str
    pb_interference_index: float | None
    filler_rate_per_100w: float | None
    wpm: float | None
    mean_length_run: float | None
    dropped_criteria: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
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
            "dropped_criteria": list(self.dropped_criteria),
        }


def compute_snapshot(
    evidence: WeekEvidence,
    assessment: RubricAssessment,
    *,
    config: SnapshotConfig | None = None,
) -> SnapshotDraft:
    """Combine the measured axes and the validated examiner bands (pure).

    Measured axes win over the examiner (P3); the examiner fills the text axes.
    A missing axis is a refusal: the historical series never stores a guess.
    """
    resolved = config if config is not None else SnapshotConfig()
    if not evidence.has_learner_evidence:
        raise NoEvidenceError(
            f"user {evidence.user_id} spoke no word in the week of {evidence.week_start}"
        )
    speechace_band = majority_band(evidence.speechace_bands)
    measured_pron = pronunciation_band(evidence.acoustic, resolved)
    measured_fluency = fluency_band(
        wpm=evidence.wpm,
        mean_length_run=evidence.mean_length_run,
        filler_rate_per_100w=evidence.filler_rate_per_100w,
        config=resolved,
    )
    source = "speechace" if speechace_band else "rubric"
    bands: dict[str, str | None] = {
        "cefr_pron": speechace_band or measured_pron or assessment.band("phonological_control"),
        "cefr_fluency": measured_fluency or assessment.band("fluency"),
        "cefr_grammar": assessment.band("accuracy"),
        "cefr_vocab": assessment.band("range"),
        "cefr_coherence": assessment.band("coherence"),
    }
    missing = [name for name, band in bands.items() if band is None]
    if missing:
        raise InsufficientEvidenceError(
            "the week cannot be anchored on every CEFR axis: "
            + ", ".join(missing)
            + " (no measured evidence and no cited examiner band)",
            missing=missing,
        )
    index = evidence.interference.index if evidence.interference is not None else None
    return SnapshotDraft(
        user_id=evidence.user_id,
        week_start=evidence.week_start,
        source=source,
        cefr_pron=str(bands["cefr_pron"]),
        cefr_fluency=str(bands["cefr_fluency"]),
        cefr_grammar=str(bands["cefr_grammar"]),
        cefr_vocab=str(bands["cefr_vocab"]),
        cefr_coherence=str(bands["cefr_coherence"]),
        pb_interference_index=index,
        filler_rate_per_100w=evidence.filler_rate_per_100w,
        wpm=evidence.wpm,
        mean_length_run=evidence.mean_length_run,
        dropped_criteria=assessment.dropped,
    )


async def persist_snapshot(
    session: AsyncSession, draft: SnapshotDraft
) -> CefrSnapshot:
    """Idempotent write of one weekly row (``UNIQUE (user_id, week_start)``)."""
    return await repo.upsert_cefr_snapshot(
        session,
        user_id=draft.user_id,
        week_start=draft.week_start,
        source=draft.source,
        cefr_pron=draft.cefr_pron,
        cefr_fluency=draft.cefr_fluency,
        cefr_grammar=draft.cefr_grammar,
        cefr_vocab=draft.cefr_vocab,
        cefr_coherence=draft.cefr_coherence,
        pb_interference_index=draft.pb_interference_index,
        filler_rate_per_100w=draft.filler_rate_per_100w,
        wpm=draft.wpm,
        mean_length_run=draft.mean_length_run,
        created_at=utcnow(),
    )


@dataclass(frozen=True, slots=True)
class SnapshotOutcome:
    """What the job did for one learner/week (written or refused, with why)."""

    user_id: int
    week_start: date
    written: bool
    reason: str
    draft: SnapshotDraft | None = None
    missing: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "user_id": self.user_id,
            "week_start": self.week_start.isoformat(),
            "written": self.written,
            "reason": self.reason,
            "missing": list(self.missing),
        }
        if self.draft is not None:
            payload["snapshot"] = self.draft.as_dict()
        return payload


async def eligible_users(session: AsyncSession, week_start: date) -> tuple[int, ...]:
    """Learners with at least one learner turn in the week (the job's fan-out)."""
    start, end = week_window(week_start)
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


async def snapshot_user_week(
    session: AsyncSession,
    user_id: int,
    week_start: date,
    *,
    router: Any | None = None,
    config: SnapshotConfig | None = None,
    engines: Sequence[str] | None = None,
) -> SnapshotOutcome:
    """Compute and upsert one learner/week, or refuse with a documented reason."""
    resolved = config if config is not None else load_snapshot_config()
    evidence = await load_week_evidence(
        session, user_id, week_start, engines=engines
    )
    if not evidence.has_learner_evidence:
        logger.info(
            "cefr snapshot: user %s has no learner word in the week of %s; skipped",
            user_id,
            week_start,
        )
        return SnapshotOutcome(
            user_id=user_id,
            week_start=week_start,
            written=False,
            reason="no_learner_evidence",
        )
    assessment = await assess_week(
        evidence, router=router, config=resolved, session=session
    )
    try:
        draft = compute_snapshot(evidence, assessment, config=resolved)
    except InsufficientEvidenceError as error:
        logger.warning(
            "cefr snapshot: user %s / week %s not written: %s",
            user_id,
            week_start,
            error,
        )
        return SnapshotOutcome(
            user_id=user_id,
            week_start=week_start,
            written=False,
            reason="insufficient_evidence",
            missing=error.missing,
        )
    await persist_snapshot(session, draft)
    logger.info(
        "cefr snapshot: user %s / week %s written from %s (%s %s %s %s %s)",
        user_id,
        week_start,
        draft.source,
        draft.cefr_pron,
        draft.cefr_fluency,
        draft.cefr_grammar,
        draft.cefr_vocab,
        draft.cefr_coherence,
    )
    return SnapshotOutcome(
        user_id=user_id, week_start=week_start, written=True, reason="written", draft=draft
    )


async def run_weekly_snapshot(
    session: AsyncSession,
    *,
    week_start: Any = None,
    user_ids: Sequence[int] | None = None,
    router: Any | None = None,
    config: SnapshotConfig | None = None,
    engines: Sequence[str] | None = None,
    today: date | None = None,
) -> tuple[SnapshotOutcome, ...]:
    """The callable weekly job: every learner (or the given ones) for one week."""
    resolved_week = parse_week_start(week_start, today=today)
    targets = (
        [int(user_id) for user_id in user_ids]
        if user_ids is not None
        else list(await eligible_users(session, resolved_week))
    )
    resolved_config = config if config is not None else load_snapshot_config()
    outcomes: list[SnapshotOutcome] = []
    for user_id in targets:
        outcomes.append(
            await snapshot_user_week(
                session,
                user_id,
                resolved_week,
                router=router,
                config=resolved_config,
                engines=engines,
            )
        )
    written = sum(1 for outcome in outcomes if outcome.written)
    logger.info(
        "cefr snapshot of %s: %d/%d learner(s) written",
        resolved_week,
        written,
        len(outcomes),
    )
    return tuple(outcomes)


# --------------------------------------------------------------------------- #
# Worker group (weekly.tick)
# --------------------------------------------------------------------------- #
async def handle(envelope: Envelope) -> None:
    """Consume ``weekly.tick`` (registers the ``cefr_snapshot`` group in §6.3)."""
    if envelope.event not in EVENTS:
        logger.warning("cefr_snapshot worker ignored unexpected event %r", envelope.event)
        return
    payload = dict(envelope.payload or {})
    week_start = parse_week_start(payload.get("week_start"))
    async with session_scope() as session:
        await run_weekly_snapshot(session, week_start=week_start)


# --------------------------------------------------------------------------- #
# Historical CSV export
# --------------------------------------------------------------------------- #
def snapshot_row_values(row: CefrSnapshot) -> dict[str, str]:
    """One snapshot as the CSV record (dates ISO, ``None`` as an empty cell)."""
    values = {
        "week_start": row.week_start.isoformat() if row.week_start else "",
        "source": row.source or "",
        "cefr_pron": row.cefr_pron or "",
        "cefr_fluency": row.cefr_fluency or "",
        "cefr_grammar": row.cefr_grammar or "",
        "cefr_vocab": row.cefr_vocab or "",
        "cefr_coherence": row.cefr_coherence or "",
        "pb_interference_index": _cell(row.pb_interference_index),
        "filler_rate_per_100w": _cell(row.filler_rate_per_100w),
        "wpm": _cell(row.wpm),
        "mean_length_run": _cell(row.mean_length_run),
        "created_at": _cell_instant(row.created_at),
    }
    return {column: values.get(column, "") for column in CSV_COLUMNS}


def _cell(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


def _cell_instant(value: Any) -> str:
    if not isinstance(value, datetime):
        return _cell(value)
    return value.isoformat()


def export_snapshots_csv(rows: Sequence[CefrSnapshot]) -> str:
    """The historical series as CSV text (oldest week first, canonical header)."""
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=list(CSV_COLUMNS), lineterminator="\n")
    writer.writeheader()
    for row in sorted(rows, key=lambda item: item.week_start):
        writer.writerow(snapshot_row_values(row))
    return buffer.getvalue()


async def export_user_csv(
    session: AsyncSession,
    user_id: int,
    *,
    path: Any = None,
    limit: int | None = None,
) -> str:
    """Read one learner's series and optionally write it to ``path``."""
    rows = await repo.list_cefr_snapshots(session, int(user_id), limit=limit)
    text = export_snapshots_csv(rows)
    if path is not None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return text


__all__ = [
    "CEFR_BANDS",
    "CEFR_PROMPT",
    "CSV_COLUMNS",
    "DEFAULT_MAX_QUOTE_CHARS",
    "DEFAULT_MAX_UTTERANCES",
    "DEFAULT_MIN_QUOTE_CHARS",
    "DIAGNOSTIC_PROFILE",
    "EVENTS",
    "FILLER_BAND_THRESHOLDS",
    "FLUENCY_WEIGHTS",
    "GROUP",
    "MLR_BAND_THRESHOLDS",
    "PRON_BAND_THRESHOLDS",
    "PRON_SCORE_WEIGHTS",
    "RUBRIC_CRITERIA",
    "RUBRIC_SCHEMA",
    "SCHEMA_NAME",
    "WEEKLY_ADDENDUM",
    "WPM_BAND_THRESHOLDS",
    "Citation",
    "InsufficientEvidenceError",
    "NoEvidenceError",
    "RubricAssessment",
    "SnapshotConfig",
    "SnapshotConfigError",
    "SnapshotDraft",
    "SnapshotError",
    "SnapshotOutcome",
    "UtteranceSample",
    "WeekEvidence",
    "assess_week",
    "build_assessment_messages",
    "compute_snapshot",
    "default_assessment_prompt",
    "eligible_users",
    "export_snapshots_csv",
    "export_user_csv",
    "fluency_band",
    "handle",
    "load_error_observations",
    "load_snapshot_config",
    "load_week_evidence",
    "majority_band",
    "parse_week_start",
    "persist_snapshot",
    "pronunciation_band",
    "pronunciation_score",
    "run_weekly_snapshot",
    "snapshot_row_values",
    "snapshot_user_week",
    "validate_assessment",
    "week_start_of",
    "week_window",
]

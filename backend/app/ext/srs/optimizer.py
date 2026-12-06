"""Personal FSRS-6 optimizer: versioned weights, temporal validation, weekly job (T8.1).

ROADMAP §7 **T8.1 · Otimizador FSRS pessoal** and §3.5 ``ep.fsrs_parameters`` make
the learned weights of the learner a *versioned artefact* rather than a global
constant.  This module is the only writer of that table and the only consumer of
the two append-only review logs for training:

``ep.spoken_review_logs`` ──► preset ``spoken`` ──► candidate 21 weights ──┐
``ep.word_review_logs``  ──► preset ``words``  ──► candidate 21 weights ──┤
                                                                          ▼
                     temporal validation (last 20% of inter-day reviews) ──► guard
                                                                          │
                    ``ep.fsrs_parameters`` (immutable history, is_active) ◄┘

Acceptance criteria implemented here (checklist in ``tests_ext/test_srs_optimizer.py``)
----------------------------------------------------------------------------------------
* **≥ 512 inter-day reviews, then every +20 %.**  :func:`run_optimization` counts the
  inter-day reviews (the py-fsrs definition: a review whose instant is at least one
  whole UTC day after the previous review of the same card) and reads the
  threshold/growth from the canonical ``config/flags.yaml['srs']``
  (``optimizer_min_reviews``, ``optimizer_reoptimize_growth`` — already generated
  from ROADMAP §3.6, no key is added).
* **Candidate only promoted when the held-out log-loss is lower.**  The logs are
  split temporally (:func:`temporal_split`): the candidate is fitted on the earlier
  part only and both the candidate and the *active* weights are scored on the same
  held-out inter-day reviews with the py-fsrs state machine
  (:func:`evaluate_log_loss`, temporal validation).  A tie or a regression is
  rejected.
* **History of parameters and metrics.**  Every *measured* candidate is persisted —
  promoted (``is_active = true``) or rejected (``is_active = false``) — with its
  ``log_loss`` and ``n_reviews``.  Nothing is ever updated except the ``is_active``
  pointer, so the table reads as an append-only history.
* **Policy per review mode, documented.**  See :data:`SPOKEN_TRAINING_MODES` and
  :data:`WORD_TRAINING_MODES`: ``spontaneous_live`` and ``anki_mobile`` are real
  recall signals and are trained; ``shadowing_take`` is excluded because the
  sentence is read from the screen, and manual overrides are excluded because they
  annotate the same review event.
* **Rollback in one command.**  ``python -m app.ext.srs.optimizer rollback
  --user-id U --preset P`` deactivates the preset (back to the library defaults) and
  ``... activate --parameter-id N`` re-activates any historical version.  The HTTP
  surface stays with T8.2 (§3.7 has no optimizer route); :func:`parameters_status`
  is the read model the panel needs.
* **The whole preset follows the active version (issue #19).**  A promotion, a
  re-activation and a rollback replay every stored card of the preset through
  :func:`app.ext.srs.reschedule.reschedule_preset` (new weights, its own append-only
  logs, ``Scheduler.reschedule_card``), so ``due_at`` reflects the version that is
  active.  A card that cannot be replayed is logged and counted, never fatal; the
  ``reschedule`` subcommand re-syncs a preset with the current active weights and
  ``--dry-run`` reports the counts without writing.
* **Words preset optimised separately.**  Same data pipeline, same guard, its own
  rows: ``preset = 'words'`` and its own log table (ADR-011).
* **Never corrupt the active weights on failure.**  All reads/measurements happen
  before any write; an unavailable/invalid/crashing optimizer, an unreadable active
  row or a failed measurement returns a typed status and touches nothing.  The
  pointer swap itself is one transaction.

py-fsrs' ``Optimizer`` is an **optional extra** (``fsrs[optimizer]``: torch, pandas
and tqdm).  This project pins the required dependency ``fsrs>=6.3,<7`` only, so the
optimizer must be imported lazily and its absence is a *documented fallback*:
:class:`OptimizerUnavailableError` names the missing library, the run reports
``optimizer_unavailable``, the personal weights stay at the library defaults and the
outcome is explicitly **unmeasured** (nothing is persisted, nothing is activated).

Determinism
-----------
Everything except the optional library fit is deterministic: logs are ordered by
``(card, review_datetime, id)``, the temporal split is a total order over instants,
the replay uses ``Scheduler(..., enable_fuzzing=False)``, and the optimizer and the
loss evaluator are injectable seams (:class:`CandidateOptimizer`,
:class:`LossEvaluator`) so the suite proves the guard with fakes and offline.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from typing import Any

from fsrs import Card, Rating, ReviewLog, Scheduler
from fsrs.scheduler import (
    LOWER_BOUNDS_PARAMETERS,
    UPPER_BOUNDS_PARAMETERS,
)
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core.config import ConfigError
from app.ext.db.models import FsrsParameters, SpokenReviewLog, WordReviewLog
from app.ext.db.repo import get_active_fsrs_parameters
from app.ext.db.session import session_scope
from app.ext.events import Envelope
from app.ext.srs.cards import as_utc, require_utc
from app.ext.srs.errors import SrsConfigError, SrsError
from app.ext.srs.reschedule import RescheduleReport, reschedule_preset
from app.ext.srs.scheduler import (
    DEFAULT_WEIGHTS,
    FSRS_PARAMETER_COUNT,
    PRESETS,
    SrsConfig,
    build_replay_scheduler,
    check_preset,
    load_active_parameters,
    load_srs_config,
    to_review_log,
)

logger = logging.getLogger(__name__)

#: Worker group registered in ``app.ext.workers.__main__.GROUPS`` (§3.7); it matches
#: the ``fsrs_optimizer`` consumer of ``weekly.tick`` declared in the event contract.
GROUP = "fsrs_optimizer"

#: The single event this group consumes (§3.7: ``weekly.tick``, key ``week_start``).
EVENTS: tuple[str, ...] = ("weekly.tick",)

#: Deliverable name of ROADMAP §7 T8.1 (the weekly *job*); the group above consumes
#: the scheduled event and can be invoked directly by a cron entrypoint as well.
JOB_NAME = "fsrs_optimize"

#: ``ep.fsrs_parameters.preset`` values that have a training pipeline (§3.5, ADR-011).
TRAINED_PRESETS: tuple[str, ...] = PRESETS

#: Spoken review modes that enter the ``spoken`` training set (ROADMAP §7 T8.1
#: recommends exactly this policy):
#:
#: * ``active_drill`` — the scheduled drill of the card, graded by the rubric;
#: * ``spontaneous_live`` — the target produced correctly in spontaneous speech
#:   (T4.5 reinjection): a real recall event for the same memory;
#: * ``anki_mobile`` — the learner's own grade after the Anki mirror (T7.3, ADR-005),
#:   a real recall signal;
#: * ``shadowing_take`` is **excluded**: T6.1/T4.3 shadowing repeats the sentence with
#:   the text in view, so the retrieval is not the production the FSRS state models
#:   and the grade mostly measures prosody — mixing it biases the 21 weights.
SPOKEN_TRAINING_MODES: tuple[str, ...] = (
    "active_drill",
    "spontaneous_live",
    "anki_mobile",
)

#: Spoken modes deliberately excluded from training, with the reason documented above.
SPOKEN_EXCLUDED_MODES: tuple[str, ...] = ("shadowing_take",)

#: All four ``ep.word_review_logs.mode`` values enter the ``words`` training set: the
#: three game modes are rubric-graded recognition of the same word and
#: ``spontaneous_live`` is the word used correctly in speech (T4.5).  There is no
#: pronunciation event yet (T6.5 is off and ADR-012 keeps it out of the FSRS).
WORD_TRAINING_MODES: tuple[str, ...] = (
    "game_due",
    "game_new",
    "game_free",
    "spontaneous_live",
)

#: Fraction of the inter-day review events held out (chronologically last) for the
#: temporal validation.  A design constant, not a canonical config key (§3.6 has no
#: optimizer block beyond the threshold/growth already generated by T3.2).
VALIDATION_FRACTION = 0.20

#: A measurement over fewer held-out events than this is not a promotion signal.
MIN_VALIDATION_REVIEWS = 32

#: py-fsrs' optimizer uses a minimum training batch of 512 inter-day reviews; it
#: returns the library defaults untouched below that.  We cannot import the constant
#: (it only exists when torch is installed), so the decline is detected by identity.
LIBRARY_BATCH_MINIMUM = 512

#: Sources recorded on a candidate (never a canonical value; telemetry reasons).
PYFSRS_SOURCE = "py-fsrs"
INJECTED_SOURCE = "injected"
FALLBACK_SOURCE = "library-defaults-fallback"

#: Probability floor of the binary cross-entropy (as in ``torch.nn.BCELoss``).
LOSS_FLOOR = 1e-15

#: Fixed key carrying the fallback consequence (library defaults kept).
FALLBACK_KEPT = "library-defaults"


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #
class OptimizerError(SrsError):
    """Base class for failures of the personal optimizer job."""


class OptimizerUnavailableError(OptimizerError, ImportError):
    """py-fsrs' optional optimizer extra (torch/pandas/tqdm) is not installed."""


class InvalidCandidateError(OptimizerError, ValueError):
    """The candidate is not the canonical 21 FSRS-6 weights within their bounds."""


class MeasurementError(OptimizerError):
    """The held-out log-loss could not be measured."""


class ParameterNotFoundError(OptimizerError, LookupError):
    """The ``ep.fsrs_parameters`` row does not exist for this user/preset."""


# --------------------------------------------------------------------------- #
# Statuses and value objects
# --------------------------------------------------------------------------- #
class OptimizationStatus(StrEnum):
    """What one optimization attempt did (the typed result of the job)."""

    #: Fewer inter-day reviews than ``flags.yaml['srs'].optimizer_min_reviews``.
    INSUFFICIENT_DATA = "insufficient_data"
    #: The last attempt is too recent: fewer than +20 % new inter-day reviews.
    NOT_GROWN = "not_grown"
    #: The training split is below the library's own minimum batch (it declined).
    INSUFFICIENT_TRAINING_DATA = "insufficient_training_data"
    #: The held-out window has fewer events than :data:`MIN_VALIDATION_REVIEWS`.
    INSUFFICIENT_VALIDATION = "insufficient_validation"
    #: ``fsrs[optimizer]`` is not installed: library defaults kept, nothing measured.
    OPTIMIZER_UNAVAILABLE = "optimizer_unavailable"
    #: The library optimizer raised or returned something unusable.
    OPTIMIZER_FAILED = "optimizer_failed"
    #: The candidate is not 21 finite weights within the FSRS-6 bounds.
    INVALID_CANDIDATE = "invalid_candidate"
    #: The held-out loss could not be computed (or the active row is unreadable).
    MEASUREMENT_FAILED = "measurement_failed"
    #: Measured, but the held-out log-loss did not improve: kept as inactive history.
    REJECTED = "rejected"
    #: Measured and strictly better: persisted and activated.
    ACTIVATED = "activated"


@dataclass(frozen=True, slots=True)
class Candidate:
    """A candidate 21-weight set produced by the optimizer seam."""

    weights: tuple[float, ...]
    source: str
    measured: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {
            "weights": list(self.weights),
            "source": self.source,
            "measured": self.measured,
        }


@dataclass(frozen=True, slots=True)
class LossReport:
    """Held-out binary cross-entropy over the inter-day reviews of the window."""

    log_loss: float
    events: int

    def as_dict(self) -> dict[str, Any]:
        return {"log_loss": self.log_loss, "events": self.events}


@dataclass(frozen=True, slots=True)
class TemporalSplit:
    """Chronological train/validation split of the inter-day review events."""

    cutoff: datetime
    training_reviews: int
    validation_reviews: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "cutoff": _iso(self.cutoff),
            "training_reviews": self.training_reviews,
            "validation_reviews": self.validation_reviews,
        }


@dataclass(frozen=True, slots=True)
class OptimizationOutcome:
    """What one ``(user, preset)`` optimization attempt produced."""

    user_id: int
    preset: str
    status: OptimizationStatus
    inter_day_reviews: int
    threshold: int
    reason: str | None = None
    training_reviews: int | None = None
    validation_reviews: int | None = None
    candidate_weights: tuple[float, ...] | None = None
    candidate_source: str | None = None
    measured: bool = False
    candidate_log_loss: float | None = None
    active_log_loss: float | None = None
    parameter_id: int | None = None
    activated: bool = False
    reschedule: RescheduleReport | None = None

    @property
    def decided(self) -> bool:
        """True when the guard ran and produced a measured decision."""
        return self.status in {OptimizationStatus.ACTIVATED, OptimizationStatus.REJECTED}

    def as_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "preset": self.preset,
            "job": JOB_NAME,
            "status": str(self.status),
            "inter_day_reviews": self.inter_day_reviews,
            "threshold": self.threshold,
            "reason": self.reason,
            "training_reviews": self.training_reviews,
            "validation_reviews": self.validation_reviews,
            "candidate_weights": (
                None if self.candidate_weights is None else list(self.candidate_weights)
            ),
            "candidate_source": self.candidate_source,
            "measured": self.measured,
            "candidate_log_loss": self.candidate_log_loss,
            "active_log_loss": self.active_log_loss,
            "parameter_id": self.parameter_id,
            "activated": self.activated,
            "reschedule": None if self.reschedule is None else self.reschedule.as_dict(),
        }


@dataclass(frozen=True, slots=True)
class ParameterRecord:
    """One version of ``ep.fsrs_parameters`` as read back (history/API model)."""

    id: int
    user_id: int
    preset: str
    params: tuple[float, ...]
    log_loss: float | None
    n_reviews: int
    is_active: bool
    created_at: datetime | None
    #: Set only by :func:`activate_parameter`: what the activation rescheduled.
    reschedule: RescheduleReport | None = None

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.id,
            "user_id": self.user_id,
            "preset": self.preset,
            "params": list(self.params),
            "log_loss": self.log_loss,
            "n_reviews": self.n_reviews,
            "is_active": self.is_active,
            "created_at": None if self.created_at is None else _iso(self.created_at),
        }
        if self.reschedule is not None:
            payload["reschedule"] = self.reschedule.as_dict()
        return payload


@dataclass(frozen=True, slots=True)
class ParameterStatus:
    """The read model T8.2's panel needs for one ``(user, preset)``."""

    user_id: int
    preset: str
    inter_day_reviews: int
    threshold: int
    reoptimize_growth: float
    sufficient_data: bool
    next_optimization_at: int
    versions: int
    active: ParameterRecord | None
    latest: ParameterRecord | None
    history: tuple[ParameterRecord, ...]

    @property
    def reviews_until_next(self) -> int:
        """How many inter-day reviews are still missing for the next attempt."""
        return max(0, self.next_optimization_at - self.inter_day_reviews)

    def as_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "preset": self.preset,
            "sufficient_data": self.sufficient_data,
            "message_pt": (
                "dados suficientes para otimizar"
                if self.sufficient_data
                else "dados insuficientes"
            ),
            "inter_day_reviews": self.inter_day_reviews,
            "threshold": self.threshold,
            "reoptimize_growth": self.reoptimize_growth,
            "next_optimization_at": self.next_optimization_at,
            "reviews_until_next": self.reviews_until_next,
            "versions": self.versions,
            "active": None if self.active is None else self.active.as_dict(),
            "latest": None if self.latest is None else self.latest.as_dict(),
            "history": [record.as_dict() for record in self.history],
        }


@dataclass(frozen=True, slots=True)
class RollbackOutcome:
    """Result of deactivating (or re-activating) a preset's parameters."""

    user_id: int
    preset: str
    deactivated: int
    active: ParameterRecord | None
    target: str
    reschedule: RescheduleReport | None = None

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "user_id": self.user_id,
            "preset": self.preset,
            "target": self.target,
            "deactivated": self.deactivated,
            "active": None if self.active is None else self.active.as_dict(),
        }
        if self.reschedule is not None:
            payload["reschedule"] = self.reschedule.as_dict()
        return payload


@dataclass(frozen=True, slots=True)
class WeeklyReport:
    """What one delivery of ``weekly.tick`` did across all users/presets."""

    users: int
    outcomes: tuple[OptimizationOutcome, ...]

    @property
    def activated(self) -> int:
        return sum(1 for outcome in self.outcomes if outcome.activated)

    @property
    def counts(self) -> dict[str, int]:
        counts: dict[str, int] = defaultdict(int)
        for outcome in self.outcomes:
            counts[str(outcome.status)] += 1
        return dict(counts)

    def as_dict(self) -> dict[str, Any]:
        return {
            "users": self.users,
            "attempts": len(self.outcomes),
            "activated": self.activated,
            "counts": self.counts,
            "outcomes": [outcome.as_dict() for outcome in self.outcomes],
        }


# --------------------------------------------------------------------------- #
# Seams (injectable so the suite never needs torch and the guard is provable)
# --------------------------------------------------------------------------- #
#: ``train_logs -> 21 weights``.  The default calls py-fsrs' optional optimizer.
CandidateOptimizer = Callable[[Sequence[ReviewLog]], Sequence[float]]

#: ``(replay_logs, weights, validation_cutoff) -> held-out loss``.
LossEvaluator = Callable[[Sequence[ReviewLog], Sequence[float], datetime], LossReport]


# --------------------------------------------------------------------------- #
# Weights validation
# --------------------------------------------------------------------------- #
def validate_weights(values: object) -> tuple[float, ...]:
    """Validate a 21-weight FSRS-6 set against the library's bounds.

    The same contract :func:`app.ext.srs.scheduler._coerce_weights` applies to the
    stored weights, plus the bounds py-fsrs enforces: a candidate that could not be
    handed to :class:`fsrs.Scheduler` is rejected *before* anything is written.
    """
    if isinstance(values, (str, bytes, Mapping)) or not isinstance(values, (list, tuple)):
        raise InvalidCandidateError(
            f"an FSRS-6 candidate must be a list of {FSRS_PARAMETER_COUNT} numbers, "
            f"got {type(values).__name__}"
        )
    if len(values) != FSRS_PARAMETER_COUNT:
        raise InvalidCandidateError(
            f"an FSRS-6 candidate must hold {FSRS_PARAMETER_COUNT} weights, got {len(values)}"
        )
    weights: list[float] = []
    for index, value in enumerate(values):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise InvalidCandidateError(f"weight {index} is not a number: {value!r}")
        number = float(value)
        if not math.isfinite(number):
            raise InvalidCandidateError(f"weight {index} is not finite: {value!r}")
        low = float(LOWER_BOUNDS_PARAMETERS[index])
        high = float(UPPER_BOUNDS_PARAMETERS[index])
        if not low <= number <= high:
            raise InvalidCandidateError(
                f"weight {index} = {number} is out of bounds [{low}, {high}]"
            )
        weights.append(number)
    return tuple(weights)


def should_promote(candidate_log_loss: float, active_log_loss: float) -> bool:
    """The activation guard: strictly better held-out log-loss only.

    The rule is intentionally strict — an equal loss keeps the current parameters
    (a tie is not evidence of improvement) and a regression is rejected.  Both
    values are measured on the same held-out window, so the comparison is fair.
    """
    candidate = _finite(candidate_log_loss, field="candidate log-loss")
    active = _finite(active_log_loss, field="active log-loss")
    return candidate < active


def next_optimization_threshold(
    min_reviews: int, growth: float, latest_n_reviews: int | None
) -> int:
    """Inter-day reviews needed for the next attempt (512, then +20 % each time)."""
    minimum = _positive_int(min_reviews, field="optimizer_min_reviews")
    factor = _growth(growth)
    if latest_n_reviews is None:
        return minimum
    previous = _positive_int(latest_n_reviews, field="n_reviews of the last version")
    return max(minimum, math.ceil(previous * (1.0 + factor)))


# --------------------------------------------------------------------------- #
# Log assembly (the training input of both presets)
# --------------------------------------------------------------------------- #
def _group_by_card(logs: Sequence[ReviewLog]) -> dict[int, list[ReviewLog]]:
    """Group the logs by card, each history in chronological order."""
    grouped: dict[int, list[ReviewLog]] = {}
    for log in logs:
        grouped.setdefault(int(log.card_id), []).append(log)
    for card_logs in grouped.values():
        card_logs.sort(key=lambda item: item.review_datetime)
    return grouped


def inter_day_events(logs: Sequence[ReviewLog]) -> list[ReviewLog]:
    """The *inter-day* reviews, in a stable chronological order.

    py-fsrs' definition (the one its optimizer and its loss use): a review counts
    when the card had a previous review and this one happened at least one whole
    day later — ``(current - previous).days > 0`` in UTC.
    """
    events: list[ReviewLog] = []
    for card_logs in _group_by_card(logs).values():
        for previous, current in zip(card_logs, card_logs[1:], strict=False):
            if (current.review_datetime - previous.review_datetime).days > 0:
                events.append(current)
    events.sort(key=lambda log: (log.review_datetime, int(log.card_id)))
    return events


def count_inter_day(logs: Sequence[ReviewLog]) -> int:
    """Number of inter-day reviews (the ``≥ 512`` counter of ROADMAP §7 T8.1)."""
    return len(inter_day_events(logs))


def temporal_split(
    logs: Sequence[ReviewLog], *, fraction: float = VALIDATION_FRACTION
) -> TemporalSplit | None:
    """Hold out the chronologically last ``fraction`` of inter-day reviews.

    The validation window is the suffix of the inter-day events of the *whole*
    dataset; the candidate is fitted only on the logs strictly before the cutoff,
    and it is scored on the events at/after the cutoff.  Returns ``None`` when
    there are fewer than two inter-day reviews (nothing to split).
    """
    size = _fraction(fraction)
    events = inter_day_events(logs)
    total = len(events)
    if total < 2:
        return None
    held_out = max(1, round(total * size))
    split_index = total - held_out
    cutoff = events[split_index].review_datetime
    training = sum(1 for event in events if event.review_datetime < cutoff)
    validation = sum(1 for event in events if event.review_datetime >= cutoff)
    return TemporalSplit(
        cutoff=cutoff, training_reviews=training, validation_reviews=validation
    )


def _spoken_log(row: SpokenReviewLog) -> ReviewLog:
    return to_review_log(row.card_id, int(row.rating), row.review_datetime_utc)


def _word_log(row: WordReviewLog) -> ReviewLog:
    return to_review_log(row.word_id, int(row.rating), row.review_datetime_utc)


async def load_training_logs(
    session: AsyncSession, user_id: int, preset: str = "spoken"
) -> tuple[ReviewLog, ...]:
    """Read the append-only logs of one preset as py-fsrs :class:`ReviewLog` objects.

    Spoken logs are filtered by :data:`SPOKEN_TRAINING_MODES` and by
    ``is_override = false``: an override is a *correction of the same review* (T6.2
    appends a second row), so training on both rows would count one review twice.
    Word logs use :data:`WORD_TRAINING_MODES`.
    """
    check_preset(preset)
    if preset == "spoken":
        spoken_statement = (
            select(SpokenReviewLog)
            .where(
                SpokenReviewLog.user_id == user_id,
                SpokenReviewLog.mode.in_(SPOKEN_TRAINING_MODES),
                SpokenReviewLog.is_override.is_(False),
            )
            .order_by(
                SpokenReviewLog.card_id,
                SpokenReviewLog.review_datetime_utc,
                SpokenReviewLog.id,
            )
        )
        spoken_rows = (await session.execute(spoken_statement)).scalars().all()
        return tuple(_spoken_log(row) for row in spoken_rows)
    word_statement = (
        select(WordReviewLog)
        .where(
            WordReviewLog.user_id == user_id,
            WordReviewLog.mode.in_(WORD_TRAINING_MODES),
        )
        .order_by(
            WordReviewLog.word_id,
            WordReviewLog.review_datetime_utc,
            WordReviewLog.id,
        )
    )
    word_rows = (await session.execute(word_statement)).scalars().all()
    return tuple(_word_log(row) for row in word_rows)


async def review_users(session: AsyncSession) -> dict[int, tuple[str, ...]]:
    """Users with at least one usable review log, mapped to their presets."""
    trained: dict[int, set[str]] = defaultdict(set)
    spoken = (
        select(SpokenReviewLog.user_id)
        .where(
            SpokenReviewLog.mode.in_(SPOKEN_TRAINING_MODES),
            SpokenReviewLog.is_override.is_(False),
        )
        .distinct()
    )
    words = (
        select(WordReviewLog.user_id)
        .where(WordReviewLog.mode.in_(WORD_TRAINING_MODES))
        .distinct()
    )
    for user_id in (await session.execute(spoken)).scalars():
        trained[int(user_id)].add("spoken")
    for user_id in (await session.execute(words)).scalars():
        trained[int(user_id)].add("words")
    return {
        user_id: tuple(preset for preset in TRAINED_PRESETS if preset in presets)
        for user_id, presets in sorted(trained.items())
    }


# --------------------------------------------------------------------------- #
# Candidate fitting (lazy py-fsrs optimizer + documented fallback)
# --------------------------------------------------------------------------- #
def library_optimizer_available() -> bool:
    """True when ``fsrs[optimizer]`` can actually fit (torch/pandas/tqdm present)."""
    try:
        from fsrs.optimizer import Optimizer

        Optimizer(())
    except (ImportError, TypeError):
        return False
    except Exception:  # noqa: BLE001 - any failure to construct means unavailable
        return False
    return True


def _optimizer_unavailable(error: BaseException) -> OptimizerUnavailableError:
    return OptimizerUnavailableError(
        "the py-fsrs optimizer extra is not installed (pip install `fsrs[optimizer]`: "
        f"torch, pandas and tqdm are optional): {error}. The personal FSRS-6 weights "
        "stay at the library defaults; no parameter is measured or activated "
        f"({FALLBACK_KEPT})"
    )


def compute_candidate(
    logs: Sequence[ReviewLog], *, optimizer: CandidateOptimizer | None = None
) -> Candidate:
    """Fit the candidate weights, or raise when the optional optimizer is absent.

    ``optimizer`` is the deterministic test/fake seam: when given it is called with
    the training logs and its result is validated like the library's.  Without it
    the py-fsrs optimizer is imported **lazily** so a deployment without the extra
    keeps importing this module (and the review path) untouched.
    """
    if optimizer is not None:
        return Candidate(
            weights=validate_weights(optimizer(tuple(logs))), source=INJECTED_SOURCE
        )
    try:
        from fsrs.optimizer import Optimizer
    except ImportError as error:  # the extra is not installed at all
        raise _optimizer_unavailable(error) from error
    try:
        fitted = Optimizer(tuple(logs))
        raw = fitted.compute_optimal_parameters()
    except ImportError as error:  # the class exists but raises without torch/pandas
        raise _optimizer_unavailable(error) from error
    return Candidate(weights=validate_weights(raw), source=PYFSRS_SOURCE)


# --------------------------------------------------------------------------- #
# Held-out log-loss (temporal validation)
# --------------------------------------------------------------------------- #
def build_evaluation_scheduler(
    weights: Sequence[float], config: SrsConfig | None = None
) -> Scheduler:
    """A deterministic scheduler for the replay: production steps, no fuzzing."""
    try:
        return build_replay_scheduler(weights, config=config)
    except SrsConfigError as error:
        raise InvalidCandidateError(f"invalid FSRS-6 weights: {error}") from error


def _log_loss(predicted: float, recalled: float) -> float:
    """Binary cross-entropy of one prediction, clamped like ``torch.nn.BCELoss``."""
    probability = min(max(float(predicted), LOSS_FLOOR), 1.0 - LOSS_FLOOR)
    if recalled:
        return -math.log(probability)
    return -math.log(1.0 - probability)


def evaluate_log_loss(
    logs: Sequence[ReviewLog],
    weights: Sequence[float],
    cutoff: datetime,
    *,
    config: SrsConfig | None = None,
) -> LossReport:
    """Held-out log-loss: replay each card, score the inter-day reviews ≥ ``cutoff``.

    The replay is causal (the state before a review is built from the reviews that
    happened before it, with the weights under evaluation), and the same rule as
    py-fsrs' own loss applies: only inter-day reviews count and ``recalled`` is 0
    for ``Again`` and 1 for the other three grades.
    """
    instant = require_utc(cutoff, field="validation cutoff")
    engine = build_evaluation_scheduler(weights, config)
    losses: list[float] = []
    for card_id, card_logs in _group_by_card(logs).items():
        card = Card(card_id=card_id, due=card_logs[0].review_datetime)
        for log in card_logs:
            predicted = engine.get_card_retrievability(card, log.review_datetime)
            if (
                card.last_review is not None
                and (log.review_datetime - card.last_review).days > 0
                and log.review_datetime >= instant
            ):
                recalled = 0.0 if log.rating is Rating.Again else 1.0
                losses.append(_log_loss(predicted, recalled))
            card, _log = engine.review_card(
                card, log.rating, review_datetime=log.review_datetime, review_duration=None
            )
    if not losses:
        raise MeasurementError(
            f"no held-out inter-day review at or after {_iso(instant)}; nothing to measure"
        )
    return LossReport(log_loss=sum(losses) / len(losses), events=len(losses))


# --------------------------------------------------------------------------- #
# Run one optimization attempt
# --------------------------------------------------------------------------- #
async def run_optimization(
    session: AsyncSession,
    user_id: int,
    preset: str = "spoken",
    *,
    optimizer: CandidateOptimizer | None = None,
    loss_evaluator: LossEvaluator | None = None,
    config: SrsConfig | None = None,
    commit: bool = False,
) -> OptimizationOutcome:
    """Run one ``(user, preset)`` attempt and return the typed decision.

    ``commit = False`` (default) leaves the unit of work to the caller; the weekly
    job commits one attempt at a time.  Every write happens *after* the candidate
    has been measured, so a failure at any earlier point cannot touch the active
    parameters.
    """
    settings = config if config is not None else load_srs_config()
    check_preset(preset)
    logs = await load_training_logs(session, user_id, preset)
    inter_day = count_inter_day(logs)
    threshold = settings.optimizer_min_reviews
    base = OptimizationOutcome(
        user_id=user_id,
        preset=preset,
        status=OptimizationStatus.INSUFFICIENT_DATA,
        inter_day_reviews=inter_day,
        threshold=threshold,
    )
    if inter_day < threshold:
        logger.info(
            "fsrs_optimize: user %s preset %s skipped: %d inter-day reviews < %d",
            user_id,
            preset,
            inter_day,
            threshold,
        )
        return replace(
            base,
            reason=(
                f"dados insuficientes: {inter_day} revisões inter-dias < {threshold} "
                "(ROADMAP §7 T8.1)"
            ),
        )

    latest = await _latest_parameter_row(session, user_id, preset)
    next_at = next_optimization_threshold(
        threshold,
        settings.optimizer_reoptimize_growth,
        None if latest is None else int(latest.n_reviews),
    )
    if inter_day < next_at:
        return replace(
            base,
            status=OptimizationStatus.NOT_GROWN,
            reason=(
                f"{inter_day} inter-day reviews < {next_at}: reoptimization waits for "
                f"+{settings.optimizer_reoptimize_growth:.0%} new reviews "
                "(ROADMAP §7 T8.1)"
            ),
        )

    split = temporal_split(logs)
    if split is None or split.validation_reviews < MIN_VALIDATION_REVIEWS:
        validation = 0 if split is None else split.validation_reviews
        training = 0 if split is None else split.training_reviews
        return replace(
            base,
            status=OptimizationStatus.INSUFFICIENT_VALIDATION,
            reason=(
                f"only {validation} held-out inter-day reviews (< {MIN_VALIDATION_REVIEWS}); "
                "a temporal validation window is required before promoting weights"
            ),
            training_reviews=training,
            validation_reviews=validation,
        )

    training_logs = tuple(log for log in logs if log.review_datetime < split.cutoff)
    try:
        candidate = compute_candidate(training_logs, optimizer=optimizer)
    except OptimizerUnavailableError as error:
        logger.warning(
            "fsrs_optimize: user %s preset %s not optimized (%s kept): %s",
            user_id,
            preset,
            FALLBACK_KEPT,
            error,
        )
        return replace(
            base,
            status=OptimizationStatus.OPTIMIZER_UNAVAILABLE,
            reason=str(error),
            training_reviews=split.training_reviews,
            validation_reviews=split.validation_reviews,
            candidate_weights=DEFAULT_WEIGHTS,
            candidate_source=FALLBACK_SOURCE,
            measured=False,
        )
    except InvalidCandidateError as error:
        logger.error(
            "fsrs_optimize: user %s preset %s candidate rejected: %s", user_id, preset, error
        )
        return replace(
            base,
            status=OptimizationStatus.INVALID_CANDIDATE,
            reason=str(error),
            training_reviews=split.training_reviews,
            validation_reviews=split.validation_reviews,
        )
    except Exception as error:  # noqa: BLE001 - one bad fit must not break the run
        logger.exception("fsrs_optimize: the optimizer crashed for user %s", user_id)
        return replace(
            base,
            status=OptimizationStatus.OPTIMIZER_FAILED,
            reason=f"{type(error).__name__}: {error}",
            training_reviews=split.training_reviews,
            validation_reviews=split.validation_reviews,
        )

    if candidate.source == PYFSRS_SOURCE and candidate.weights == DEFAULT_WEIGHTS:
        # py-fsrs returns its defaults untouched when the training batch is below its
        # internal 512 inter-day reviews; that is not a measured candidate.
        return replace(
            base,
            status=OptimizationStatus.INSUFFICIENT_TRAINING_DATA,
            reason=(
                "py-fsrs declined to fit: the temporal training split holds fewer than "
                f"its {LIBRARY_BATCH_MINIMUM} inter-day reviews (the held-out "
                f"{VALIDATION_FRACTION:.0%} are reserved for validation)"
            ),
            training_reviews=split.training_reviews,
            validation_reviews=split.validation_reviews,
        )

    evaluator = loss_evaluator if loss_evaluator is not None else evaluate_log_loss
    try:
        candidate_loss = _check_report(
            evaluator(logs, candidate.weights, split.cutoff), label="candidate"
        )
        active_weights = await load_active_parameters(session, user_id, preset=preset)
        baseline_weights = DEFAULT_WEIGHTS if active_weights is None else active_weights
        active_loss = _check_report(
            evaluator(logs, baseline_weights, split.cutoff), label="active"
        )
    except ConfigError as error:
        logger.error("fsrs_optimize: active parameters unreadable for user %s", user_id)
        return replace(
            base,
            status=OptimizationStatus.MEASUREMENT_FAILED,
            reason=f"the active parameters of preset {preset!r} are unreadable: {error}",
            training_reviews=split.training_reviews,
            validation_reviews=split.validation_reviews,
        )
    except Exception as error:  # noqa: BLE001 - measurement failures are typed results
        logger.exception("fsrs_optimize: held-out measurement failed for user %s", user_id)
        return replace(
            base,
            status=OptimizationStatus.MEASUREMENT_FAILED,
            reason=f"{type(error).__name__}: {error}",
            training_reviews=split.training_reviews,
            validation_reviews=split.validation_reviews,
            candidate_weights=candidate.weights,
            candidate_source=candidate.source,
        )

    promote = should_promote(candidate_loss.log_loss, active_loss.log_loss)
    parameter_id = await _persist_parameters(
        session,
        user_id=user_id,
        preset=preset,
        weights=candidate.weights,
        log_loss=candidate_loss.log_loss,
        n_reviews=inter_day,
        activate=promote,
    )
    rescheduled = (
        await _reschedule_after_activation(
            session, user_id, preset, candidate.weights, settings
        )
        if promote
        else None
    )
    if commit:
        await session.commit()
    logger.info(
        "fsrs_optimize: user %s preset %s %s (candidate %.5f vs active %.5f, "
        "%d held-out reviews, parameter %s)",
        user_id,
        preset,
        "ACTIVATED" if promote else "REJECTED",
        candidate_loss.log_loss,
        active_loss.log_loss,
        candidate_loss.events,
        parameter_id,
    )
    if rescheduled is not None:
        logger.info(
            "fsrs_optimize: user %s preset %s rescheduled=%d skipped=%d failed=%d",
            user_id,
            preset,
            rescheduled.rescheduled,
            rescheduled.skipped,
            rescheduled.failed,
        )
    return replace(
        base,
        status=OptimizationStatus.ACTIVATED if promote else OptimizationStatus.REJECTED,
        training_reviews=split.training_reviews,
        validation_reviews=split.validation_reviews,
        candidate_weights=candidate.weights,
        candidate_source=candidate.source,
        measured=True,
        candidate_log_loss=candidate_loss.log_loss,
        active_log_loss=active_loss.log_loss,
        parameter_id=parameter_id,
        activated=promote,
        reschedule=rescheduled,
    )


async def run_weekly(
    session: AsyncSession,
    *,
    users: Mapping[int, Sequence[str]] | None = None,
    optimizer: CandidateOptimizer | None = None,
    loss_evaluator: LossEvaluator | None = None,
    config: SrsConfig | None = None,
    commit: bool = True,
) -> WeeklyReport:
    """The weekly job: every user with review logs, every preset they trained.

    Failure isolation: one ``(user, preset)`` that raises is logged, its transaction
    is rolled back and the run continues; the other users are unaffected.  The
    job is idempotent by construction — the +20 % growth gate means a redelivered
    ``weekly.tick`` (or a retry after a crash) that finds the same review count
    records nothing.
    """
    settings = config if config is not None else load_srs_config()
    targets = dict(users) if users is not None else await review_users(session)
    outcomes: list[OptimizationOutcome] = []
    for user_id in sorted(targets):
        allowed = tuple(preset for preset in targets[user_id] if preset in PRESETS)
        for preset in allowed:
            try:
                outcome = await run_optimization(
                    session,
                    int(user_id),
                    preset,
                    optimizer=optimizer,
                    loss_evaluator=loss_evaluator,
                    config=settings,
                    commit=commit,
                )
            except Exception as error:  # noqa: BLE001 - isolate one learner's failure
                logger.exception(
                    "fsrs_optimize: attempt failed for user %s preset %s", user_id, preset
                )
                if commit:
                    await session.rollback()
                outcomes.append(
                    OptimizationOutcome(
                        user_id=int(user_id),
                        preset=preset,
                        status=OptimizationStatus.OPTIMIZER_FAILED,
                        inter_day_reviews=0,
                        threshold=settings.optimizer_min_reviews,
                        reason=f"{type(error).__name__}: {error}",
                    )
                )
            else:
                outcomes.append(outcome)
    report = WeeklyReport(users=len(targets), outcomes=tuple(outcomes))
    logger.info(
        "fsrs_optimize: %d user(s), %d attempt(s), %d activated, statuses %s",
        report.users,
        len(report.outcomes),
        report.activated,
        report.counts,
    )
    return report


# --------------------------------------------------------------------------- #
# Versioned parameters: persistence, status, activation and rollback
# --------------------------------------------------------------------------- #
def _record(row: FsrsParameters) -> ParameterRecord:
    return ParameterRecord(
        id=int(row.id),
        user_id=int(row.user_id),
        preset=str(row.preset),
        params=validate_weights(row.params),
        log_loss=None if row.log_loss is None else float(row.log_loss),
        n_reviews=int(row.n_reviews),
        is_active=bool(row.is_active),
        created_at=None if row.created_at is None else as_utc(row.created_at),
    )


async def _latest_parameter_row(
    session: AsyncSession, user_id: int, preset: str
) -> FsrsParameters | None:
    statement = (
        select(FsrsParameters)
        .where(FsrsParameters.user_id == user_id, FsrsParameters.preset == preset)
        .order_by(FsrsParameters.id.desc())
        .limit(1)
    )
    return (await session.execute(statement)).scalar_one_or_none()


async def _history_rows(
    session: AsyncSession, user_id: int, preset: str, *, limit: int
) -> list[FsrsParameters]:
    _positive_int(limit, field="history limit")
    statement = (
        select(FsrsParameters)
        .where(FsrsParameters.user_id == user_id, FsrsParameters.preset == preset)
        .order_by(FsrsParameters.id.desc())
        .limit(limit)
    )
    return list((await session.execute(statement)).scalars().all())


async def _version_count(session: AsyncSession, user_id: int, preset: str) -> int:
    statement = (
        select(func.count())
        .select_from(FsrsParameters)
        .where(FsrsParameters.user_id == user_id, FsrsParameters.preset == preset)
    )
    return int((await session.execute(statement)).scalar_one())


async def _deactivate(
    session: AsyncSession, user_id: int, preset: str, *, keep_id: int | None = None
) -> int:
    conditions = [
        FsrsParameters.user_id == user_id,
        FsrsParameters.preset == preset,
        FsrsParameters.is_active.is_(True),
    ]
    if keep_id is not None:
        conditions.append(FsrsParameters.id != keep_id)
    result = await session.execute(update(FsrsParameters).where(*conditions).values(is_active=False))
    return int(getattr(result, "rowcount", 0) or 0)


async def _persist_parameters(
    session: AsyncSession,
    *,
    user_id: int,
    preset: str,
    weights: Sequence[float],
    log_loss: float,
    n_reviews: int,
    activate: bool,
) -> int:
    """Append one version; when ``activate``, swap the pointer in the same unit."""
    weights_tuple = validate_weights(tuple(weights))
    row = FsrsParameters(
        user_id=user_id,
        preset=preset,
        params=[float(weight) for weight in weights_tuple],
        log_loss=_finite(log_loss, field="log_loss"),
        n_reviews=_positive_int(n_reviews, field="n_reviews"),
        is_active=False,
    )
    session.add(row)
    await session.flush()
    if activate:
        await _deactivate(session, user_id, preset, keep_id=int(row.id))
        row.is_active = True
        await session.flush()
    return int(row.id)


async def _reschedule_after_activation(
    session: AsyncSession,
    user_id: int,
    preset: str,
    weights: Sequence[float],
    config: SrsConfig | None = None,
) -> RescheduleReport | None:
    """Replay the preset's cards under the weights that just became active.

    The replay runs inside a SAVEPOINT: if anything unexpected escapes the seam (a
    database error while persisting the plan), the savepoint is rolled back and the
    cards stay as they were, but the activation pointer — written before the
    savepoint — is kept.  A failure to replay is therefore never a failure to
    activate (issue #19).
    """
    try:
        async with session.begin_nested():
            return await reschedule_preset(
                session, user_id, preset, weights=weights, config=config
            )
    except Exception:  # noqa: BLE001 - the promotion must survive a replay failure
        logger.exception(
            "fsrs_optimize: rescheduling user %s preset %s failed; "
            "the active version is kept and the cards are unchanged",
            user_id,
            preset,
        )
        return None


async def parameters_status(
    session: AsyncSession,
    user_id: int,
    preset: str = "spoken",
    *,
    history_limit: int = 10,
    config: SrsConfig | None = None,
) -> ParameterStatus:
    """The read model of one preset (T8.2's panel: ``dados insuficientes`` etc.)."""
    settings = config if config is not None else load_srs_config()
    check_preset(preset)
    logs = await load_training_logs(session, user_id, preset)
    inter_day = count_inter_day(logs)
    latest_row = await _latest_parameter_row(session, user_id, preset)
    active_row = await get_active_fsrs_parameters(session, user_id, preset)
    history = await _history_rows(session, user_id, preset, limit=history_limit)
    threshold = settings.optimizer_min_reviews
    next_at = next_optimization_threshold(
        threshold,
        settings.optimizer_reoptimize_growth,
        None if latest_row is None else int(latest_row.n_reviews),
    )
    return ParameterStatus(
        user_id=user_id,
        preset=preset,
        inter_day_reviews=inter_day,
        threshold=threshold,
        reoptimize_growth=settings.optimizer_reoptimize_growth,
        sufficient_data=inter_day >= threshold,
        next_optimization_at=next_at,
        versions=await _version_count(session, user_id, preset),
        active=None if active_row is None else _record(active_row),
        latest=None if latest_row is None else _record(latest_row),
        history=tuple(_record(row) for row in history),
    )


async def activate_parameter(
    session: AsyncSession,
    user_id: int,
    preset: str,
    parameter_id: int,
    *,
    commit: bool = True,
) -> ParameterRecord:
    """Activate one historical version (the 1-command rollback to a known version)."""
    check_preset(preset)
    _positive_int(parameter_id, field="parameter_id")
    row = await session.get(FsrsParameters, parameter_id)
    if row is None or int(row.user_id) != user_id or str(row.preset) != preset:
        raise ParameterNotFoundError(
            f"ep.fsrs_parameters {parameter_id} does not belong to user {user_id} "
            f"and preset {preset!r}"
        )
    # Fail loudly on a corrupt historical row before touching the pointer; the
    # validated weights are what the replay below applies.
    record = _record(row)
    await _deactivate(session, user_id, preset, keep_id=int(row.id))
    row.is_active = True
    await session.flush()
    rescheduled = await _reschedule_after_activation(session, user_id, preset, record.params)
    if commit:
        await session.commit()
    logger.info(
        "fsrs_optimize: user %s preset %s activated version %s (rescheduled=%s)",
        user_id,
        preset,
        parameter_id,
        "n/a" if rescheduled is None else rescheduled.rescheduled,
    )
    return replace(record, reschedule=rescheduled)


async def rollback_parameters(
    session: AsyncSession,
    user_id: int,
    preset: str = "spoken",
    *,
    to_parameter_id: int | None = None,
    commit: bool = True,
) -> RollbackOutcome:
    """Rollback in one command: back to the library defaults (or a given version).

    Deactivating every row of the preset makes :func:`app.ext.srs.scheduler.
    load_active_parameters` return ``None``, which the review path already maps to
    the py-fsrs defaults.  Passing ``to_parameter_id`` re-activates a historical
    version instead — the same transaction, the same 1-command interface.
    """
    check_preset(preset)
    if to_parameter_id is not None:
        record = await activate_parameter(
            session, user_id, preset, to_parameter_id, commit=commit
        )
        return RollbackOutcome(
            user_id=user_id,
            preset=preset,
            deactivated=1,
            active=record,
            target="version",
            reschedule=record.reschedule,
        )
    deactivated = await _deactivate(session, user_id, preset)
    rescheduled = await _reschedule_after_activation(session, user_id, preset, DEFAULT_WEIGHTS)
    if commit:
        await session.commit()
    logger.info(
        "fsrs_optimize: user %s preset %s rolled back to %s (%d row(s) deactivated, "
        "rescheduled=%s)",
        user_id,
        preset,
        FALLBACK_KEPT,
        deactivated,
        "n/a" if rescheduled is None else rescheduled.rescheduled,
    )
    return RollbackOutcome(
        user_id=user_id,
        preset=preset,
        deactivated=deactivated,
        active=None,
        target=FALLBACK_KEPT,
        reschedule=rescheduled,
    )


# --------------------------------------------------------------------------- #
# Worker entrypoint (weekly.tick) and the CLI
# --------------------------------------------------------------------------- #
async def handle(envelope: Envelope) -> WeeklyReport:
    """Consume one ``weekly.tick`` (the group's handler, §6.3 seam)."""
    if envelope.event not in EVENTS:
        logger.warning("fsrs_optimizer ignored unexpected event %r", envelope.event)
        return WeeklyReport(users=0, outcomes=())
    async with session_scope() as session:
        report = await run_weekly(session)
    return report


def build_parser() -> argparse.ArgumentParser:
    """Command line of the weekly job and the 1-command rollback."""
    parser = argparse.ArgumentParser(
        prog="python -m app.ext.srs.optimizer",
        description=(
            "Personal FSRS-6 optimizer (ROADMAP §7 T8.1): versioned weights, held-out "
            "log-loss guard, card rescheduling and 1-command rollback."
        ),
    )
    subcommands = parser.add_subparsers(dest="command", required=True)

    run_parser = subcommands.add_parser(
        "run", help="optimize one or all users now (what the weekly job does)"
    )
    run_parser.add_argument("--user-id", type=int, action="append", default=None)
    run_parser.add_argument("--preset", choices=(*TRAINED_PRESETS, "all"), default="all")
    run_parser.add_argument(
        "--all-users",
        action="store_true",
        help="iterate every user with review logs (default when --user-id is omitted)",
    )

    status_parser = subcommands.add_parser("status", help="parameter history/status")
    status_parser.add_argument("--user-id", type=int, action="append", required=True)
    status_parser.add_argument("--preset", choices=(*TRAINED_PRESETS, "all"), default="all")

    rollback_parser = subcommands.add_parser(
        "rollback",
        help="deactivate the preset (back to the library defaults) in one command",
    )
    rollback_parser.add_argument("--user-id", type=int, required=True)
    rollback_parser.add_argument("--preset", choices=TRAINED_PRESETS, required=True)
    rollback_parser.add_argument(
        "--to-id",
        type=int,
        default=None,
        help="activate this historical ep.fsrs_parameters row instead",
    )

    activate_parser = subcommands.add_parser(
        "activate", help="activate one historical ep.fsrs_parameters row"
    )
    activate_parser.add_argument("--user-id", type=int, required=True)
    activate_parser.add_argument("--preset", choices=TRAINED_PRESETS, required=True)
    activate_parser.add_argument("--parameter-id", type=int, required=True)

    reschedule_parser = subcommands.add_parser(
        "reschedule",
        help="replay the preset's cards with the active weights (no activation)",
    )
    reschedule_parser.add_argument("--user-id", type=int, required=True)
    reschedule_parser.add_argument("--preset", choices=TRAINED_PRESETS, required=True)
    reschedule_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report how many cards would be rescheduled without writing",
    )
    return parser


async def dispatch(args: argparse.Namespace, session: AsyncSession) -> int:
    """Execute one parsed command against ``session`` (test seam of :func:`main`)."""
    if args.command == "run":
        return await _dispatch_run(args, session)
    if args.command == "status":
        return await _dispatch_status(args, session)
    if args.command == "rollback":
        outcome = await rollback_parameters(
            session, args.user_id, args.preset, to_parameter_id=args.to_id
        )
        _emit(outcome.as_dict())
        return 0
    if args.command == "activate":
        record = await activate_parameter(
            session, args.user_id, args.preset, args.parameter_id
        )
        _emit(record.as_dict())
        return 0
    if args.command == "reschedule":
        report = await reschedule_preset(
            session, args.user_id, args.preset, dry_run=args.dry_run
        )
        _emit(report.as_dict())
        return 0
    raise SystemExit(f"unknown command {args.command!r}")  # pragma: no cover - argparse


async def _dispatch_run(args: argparse.Namespace, session: AsyncSession) -> int:
    presets = TRAINED_PRESETS if args.preset == "all" else (args.preset,)
    if args.all_users or not args.user_id:
        targets = await review_users(session)
        targets = {
            user_id: tuple(preset for preset in logged if preset in presets)
            for user_id, logged in targets.items()
        }
        targets = {user_id: logged for user_id, logged in targets.items() if logged}
    else:
        targets = {int(user_id): presets for user_id in args.user_id}
    report = await run_weekly(session, users=targets)
    for outcome in report.outcomes:
        _emit(outcome.as_dict())
    return 0


async def _dispatch_status(args: argparse.Namespace, session: AsyncSession) -> int:
    presets = TRAINED_PRESETS if args.preset == "all" else (args.preset,)
    for user_id in args.user_id:
        for preset in presets:
            status = await parameters_status(session, int(user_id), preset)
            _emit(status.as_dict())
    return 0


def _emit(payload: Mapping[str, Any]) -> None:
    """Print one JSON object (the CLI contract of this module)."""
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


async def _with_session(args: argparse.Namespace) -> int:
    async with session_scope() as session:
        return await dispatch(args, session)


def main(argv: list[str] | None = None) -> int:
    """``python -m app.ext.srs.optimizer <run|status|rollback|activate|reschedule> ...``."""
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    try:
        return asyncio.run(_with_session(args))
    except (SrsError, ConfigError) as error:
        print(f"Erro: {error} — Solução: corrija a configuração/estado indicado e repita.")
        return 1


if __name__ == "__main__":  # pragma: no cover - the console entrypoint
    raise SystemExit(main())


# --------------------------------------------------------------------------- #
# Small validators and helpers
# --------------------------------------------------------------------------- #
def _finite(value: object, *, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MeasurementError(f"{field} must be a number, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise MeasurementError(f"{field} must be finite, got {number}")
    return number


def _positive_int(value: object, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field} must be an integer, got {value!r}")
    if value < 1:
        raise ValueError(f"{field} must be >= 1, got {value}")
    return int(value)


def _growth(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"optimizer_reoptimize_growth must be a number, got {value!r}")
    number = float(value)
    if not math.isfinite(number) or number < 0.0:
        raise ValueError(
            f"optimizer_reoptimize_growth must be a finite number >= 0, got {number}"
        )
    return number


def _fraction(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"validation fraction must be a number, got {value!r}")
    number = float(value)
    if not 0.0 < number < 1.0:
        raise ValueError(f"validation fraction must be in (0, 1), got {number}")
    return number


def _check_report(report: object, *, label: str) -> LossReport:
    if not isinstance(report, LossReport):
        raise MeasurementError(
            f"the {label} loss evaluator returned {type(report).__name__}, expected LossReport"
        )
    if isinstance(report.events, bool) or not isinstance(report.events, int):
        raise MeasurementError(f"the {label} loss has a non-integer event count")
    if report.events < 1:
        raise MeasurementError(f"the {label} loss has no held-out review")
    return LossReport(
        log_loss=_finite(report.log_loss, field=f"{label} log-loss"), events=report.events
    )


def _iso(value: datetime) -> str:
    return as_utc(value).isoformat().replace("+00:00", "Z")


__all__ = [
    "DEFAULT_WEIGHTS",
    "EVENTS",
    "FALLBACK_KEPT",
    "FALLBACK_SOURCE",
    "GROUP",
    "INJECTED_SOURCE",
    "JOB_NAME",
    "LIBRARY_BATCH_MINIMUM",
    "MIN_VALIDATION_REVIEWS",
    "PYFSRS_SOURCE",
    "SPOKEN_EXCLUDED_MODES",
    "SPOKEN_TRAINING_MODES",
    "TRAINED_PRESETS",
    "VALIDATION_FRACTION",
    "WORD_TRAINING_MODES",
    "Candidate",
    "CandidateOptimizer",
    "InvalidCandidateError",
    "LossEvaluator",
    "LossReport",
    "MeasurementError",
    "OptimizationOutcome",
    "OptimizationStatus",
    "OptimizerError",
    "OptimizerUnavailableError",
    "ParameterNotFoundError",
    "ParameterRecord",
    "ParameterStatus",
    "RollbackOutcome",
    "TemporalSplit",
    "WeeklyReport",
    "activate_parameter",
    "build_evaluation_scheduler",
    "build_parser",
    "compute_candidate",
    "count_inter_day",
    "dispatch",
    "evaluate_log_loss",
    "handle",
    "inter_day_events",
    "library_optimizer_available",
    "load_training_logs",
    "main",
    "next_optimization_threshold",
    "parameters_status",
    "review_users",
    "rollback_parameters",
    "run_optimization",
    "run_weekly",
    "should_promote",
    "temporal_split",
    "validate_weights",
]

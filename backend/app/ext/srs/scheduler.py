"""py-fsrs wrapper: scheduler configuration, ratings and active weights.

ROADMAP §7 T3.2 and §3.6 (``config/flags.yaml → srs``) make the canonical YAML the
only source of the FSRS-6 configuration, so this module builds the
:class:`fsrs.Scheduler` from it and never repeats a value in code:

* ``desired_retention``, ``learning_steps``, ``relearning_steps`` and
  ``enable_fuzzing`` are passed to py-fsrs verbatim;
* ``new_cards_per_day`` and the optimizer keys belong to the same block and are
  loaded once here, so the queue (T3.2) and the optimizer (T8.1) read the same
  configuration;
* a missing or malformed key raises :class:`~app.ext.srs.errors.SrsConfigError`
  naming the key — nothing is defaulted silently.

``maximum_interval`` is deliberately *not* configured: §3.6 has no key for it and
the py-fsrs default (36 500 days) is the library contract.

Fuzzing is random in production (``enable_fuzzing: true``) and seeded in tests via
:func:`seeded_fuzz`, which saves and restores the global ``random`` state so one
test cannot leak determinism into another.
"""

from __future__ import annotations

import logging
import random
import re
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from fsrs import Card, Rating, ReviewLog, Scheduler
from fsrs.scheduler import DEFAULT_PARAMETERS
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core.config import flags
from app.ext.db.models import FsrsParameters
from app.ext.srs.cards import as_utc, card_id_for, require_utc
from app.ext.srs.errors import InvalidRatingError, SrsConfigError

logger = logging.getLogger(__name__)

#: Location of the canonical block, quoted verbatim in error messages.
SRS_CONFIG_PATH = "config/flags.yaml['srs']"

#: Number of FSRS-6 weights, taken from the library (never hardcoded).
FSRS_PARAMETER_COUNT = len(DEFAULT_PARAMETERS)

#: The library FSRS-6 weights: what a preset with no active version is scheduled with.
DEFAULT_WEIGHTS: tuple[float, ...] = tuple(float(weight) for weight in DEFAULT_PARAMETERS)

#: ``ep.fsrs_parameters.preset`` values (ROADMAP §3.5, ADR-011).
PRESETS: tuple[str, ...] = ("spoken", "words")

_DURATION_PATTERN = re.compile(r"^(?P<value>\d+)(?P<unit>[smhd])$")
_DURATION_SECONDS = {"s": 1, "m": 60, "h": 3_600, "d": 86_400}


@dataclass(frozen=True, slots=True)
class SrsConfig:
    """The ``srs`` block of ``config/flags.yaml`` as typed values."""

    desired_retention: float
    learning_steps: tuple[timedelta, ...]
    relearning_steps: tuple[timedelta, ...]
    enable_fuzzing: bool
    new_cards_per_day: int
    optimizer_min_reviews: int
    optimizer_reoptimize_growth: float

    def with_desired_retention(self, desired_retention: float) -> SrsConfig:
        """A copy at another retention target (the per-card value, §3.5)."""
        return replace(self, desired_retention=_check_retention(desired_retention))


def _missing(key: str) -> SrsConfigError:
    return SrsConfigError(
        f"missing required key {SRS_CONFIG_PATH}['{key}']; it is canonical in ROADMAP §3.6 "
        "(regenerate with `python scripts/roadmap_sync.py --write`)"
    )


def _require(data: Mapping[str, Any], key: str) -> Any:
    if key not in data:
        raise _missing(key)
    return data[key]


def _as_bool(data: Mapping[str, Any], key: str) -> bool:
    value = _require(data, key)
    if not isinstance(value, bool):
        raise SrsConfigError(f"{SRS_CONFIG_PATH}['{key}'] must be a boolean, got {value!r}")
    return value


def _as_int(data: Mapping[str, Any], key: str, *, minimum: int) -> int:
    value = _require(data, key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise SrsConfigError(f"{SRS_CONFIG_PATH}['{key}'] must be an integer, got {value!r}")
    if value < minimum:
        raise SrsConfigError(f"{SRS_CONFIG_PATH}['{key}'] must be >= {minimum}, got {value}")
    return value


def _as_float(data: Mapping[str, Any], key: str, *, minimum: float) -> float:
    value = _require(data, key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SrsConfigError(f"{SRS_CONFIG_PATH}['{key}'] must be a number, got {value!r}")
    number = float(value)
    if number < minimum:
        raise SrsConfigError(f"{SRS_CONFIG_PATH}['{key}'] must be >= {minimum}, got {number}")
    return number


def _check_retention(value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SrsConfigError(f"desired_retention must be a number, got {value!r}")
    retention = float(value)
    if not 0.0 < retention < 1.0:
        raise SrsConfigError(f"desired_retention must be in (0, 1), got {retention}")
    return retention


def _as_retention(data: Mapping[str, Any], key: str) -> float:
    return _check_retention(_require(data, key))


def parse_duration(value: object, *, where: str) -> timedelta:
    """Parse a canonical duration such as ``"1m"``, ``"10m"``, ``"90s"`` or ``"2h"``."""
    if isinstance(value, timedelta):
        seconds = value.total_seconds()
    elif isinstance(value, str):
        match = _DURATION_PATTERN.fullmatch(value.strip())
        if match is None:
            raise SrsConfigError(
                f"{where}: {value!r} is not a duration; use an integer followed by "
                's, m, h or d (for example "1m")'
            )
        seconds = int(match.group("value")) * _DURATION_SECONDS[match.group("unit")]
    else:
        raise SrsConfigError(f"{where}: expected a duration string, got {value!r}")
    if seconds <= 0:
        raise SrsConfigError(f"{where}: duration must be positive, got {value!r}")
    if seconds != int(seconds):
        raise SrsConfigError(f"{where}: duration must be whole seconds, got {value!r}")
    return timedelta(seconds=int(seconds))


def _as_steps(data: Mapping[str, Any], key: str) -> tuple[timedelta, ...]:
    value = _require(data, key)
    if not isinstance(value, (list, tuple)):
        raise SrsConfigError(
            f"{SRS_CONFIG_PATH}['{key}'] must be a list of duration strings "
            f'(for example ["1m", "10m"]), got {value!r}'
        )
    return tuple(
        parse_duration(item, where=f"{SRS_CONFIG_PATH}['{key}'][{index}]")
        for index, item in enumerate(value)
    )


def load_srs_config(data: Mapping[str, Any] | None = None) -> SrsConfig:
    """Load the ``srs`` block with strict key and type checking.

    ``data`` is injectable so a test can prove the strictness without rewriting
    the generated YAML.
    """
    source = data if data is not None else flags().get("srs")
    if not isinstance(source, Mapping):
        raise SrsConfigError(
            "config/flags.yaml has no 'srs' mapping; it is canonical in ROADMAP §3.6"
        )
    return SrsConfig(
        desired_retention=_as_retention(source, "desired_retention"),
        learning_steps=_as_steps(source, "learning_steps"),
        relearning_steps=_as_steps(source, "relearning_steps"),
        enable_fuzzing=_as_bool(source, "enable_fuzzing"),
        new_cards_per_day=_as_int(source, "new_cards_per_day", minimum=0),
        optimizer_min_reviews=_as_int(source, "optimizer_min_reviews", minimum=1),
        optimizer_reoptimize_growth=_as_float(source, "optimizer_reoptimize_growth", minimum=0.0),
    )


def build_scheduler(
    config: SrsConfig | None = None,
    *,
    desired_retention: float | None = None,
    parameters: Sequence[float] | None = None,
    enable_fuzzing: bool | None = None,
) -> Scheduler:
    """Build the FSRS-6 scheduler from config (+ per-card retention / weights).

    ``parameters`` is the seam for T8.1: once the optimizer activates a preset of
    ``ep.fsrs_parameters``, the review path rebuilds the scheduler with those 21
    weights, so the next review continues from the stored state under them.

    ``enable_fuzzing`` overrides the canonical flag for one call; the replay paths
    (:func:`build_replay_scheduler`) pass ``False`` so the same history always
    resolves to the same instants.
    """
    settings = config if config is not None else load_srs_config()
    retention = (
        settings.desired_retention
        if desired_retention is None
        else _check_retention(desired_retention)
    )
    fuzzing = settings.enable_fuzzing if enable_fuzzing is None else enable_fuzzing
    kwargs: dict[str, Any] = {
        "desired_retention": retention,
        "learning_steps": settings.learning_steps,
        "relearning_steps": settings.relearning_steps,
        "enable_fuzzing": fuzzing,
    }
    if parameters is not None:
        kwargs["parameters"] = _coerce_weights(parameters)
    try:
        return Scheduler(**kwargs)
    except ValueError as error:
        raise SrsConfigError(f"invalid FSRS scheduler configuration: {error}") from error


def build_replay_scheduler(
    weights: Sequence[float],
    *,
    config: SrsConfig | None = None,
    desired_retention: float | None = None,
) -> Scheduler:
    """A deterministic scheduler for replaying stored history (fuzzing off).

    The temporal validation of the optimizer (T8.1) and the reschedule step of
    issue #19 replay the same append-only logs; sharing this constructor keeps both
    on the production learning steps and makes the replay reproducible.
    """
    return build_scheduler(
        config,
        desired_retention=desired_retention,
        parameters=weights,
        enable_fuzzing=False,
    )


def _coerce_weights(values: object) -> tuple[float, ...]:
    if isinstance(values, (str, bytes)) or not isinstance(values, (list, tuple)):
        raise SrsConfigError(
            f"ep.fsrs_parameters.params must be a list of {FSRS_PARAMETER_COUNT} "
            f"weights, got {type(values).__name__}"
        )
    if len(values) != FSRS_PARAMETER_COUNT:
        raise SrsConfigError(
            f"ep.fsrs_parameters.params must hold {FSRS_PARAMETER_COUNT} weights "
            f"(FSRS-6), got {len(values)}"
        )
    try:
        return tuple(float(weight) for weight in values)
    except (TypeError, ValueError) as error:
        raise SrsConfigError(
            f"ep.fsrs_parameters.params holds a non-numeric weight: {error}"
        ) from error


def check_preset(preset: str) -> str:
    """Validate an ``ep.fsrs_parameters.preset`` value (ROADMAP §3.5, ADR-011)."""
    if preset not in PRESETS:
        raise SrsConfigError(f"unknown fsrs_parameters preset {preset!r}; known: {PRESETS}")
    return preset


async def load_active_parameters(
    session: AsyncSession,
    user_id: int,
    *,
    preset: str = "spoken",
) -> tuple[float, ...] | None:
    """The active FSRS-6 weights of a preset, or ``None`` for the library default.

    Read-only: T8.1 writes the rows, the scheduler only consumes the one flagged
    ``is_active`` (highest ``id`` wins if the flag was ever duplicated).
    """
    check_preset(preset)
    statement = (
        select(FsrsParameters.params)
        .where(
            FsrsParameters.user_id == user_id,
            FsrsParameters.preset == preset,
            FsrsParameters.is_active.is_(True),
        )
        .order_by(FsrsParameters.created_at.desc(), FsrsParameters.id.desc())
        .limit(1)
    )
    stored = (await session.execute(statement)).scalar_one_or_none()
    if stored is None:
        return None
    return _coerce_weights(stored)


def to_rating(value: int) -> Rating:
    """Validate the 1–4 integer of the API and map it to :class:`fsrs.Rating`."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidRatingError(f"rating must be an integer 1-4, got {value!r}")
    if not 1 <= value <= 4:
        raise InvalidRatingError(f"rating must be between 1 (Again) and 4 (Easy), got {value}")
    return Rating(value)


def to_review_log(
    card_id: uuid.UUID,
    rating: int,
    review_datetime_utc: datetime,
    *,
    review_duration: int | None = None,
) -> ReviewLog:
    """One append-only review row as the py-fsrs log the replays consume.

    ``card_id`` is the row id of ``ep.spoken_cards`` / ``ep.words``; py-fsrs works
    with the deterministic integer of :func:`~app.ext.srs.cards.card_id_for`, the
    same mapping :func:`~app.ext.srs.cards.load_card` applies to the stored state.
    """
    return ReviewLog(
        card_id=card_id_for(card_id),
        rating=to_rating(rating),
        review_datetime=as_utc(review_datetime_utc, field="review_datetime_utc"),
        review_duration=review_duration,
    )


def schedule(
    card: Card,
    rating: Rating,
    when: datetime,
    *,
    scheduler: Scheduler | None = None,
) -> tuple[Card, ReviewLog]:
    """Advance one card by one review (the pure step, no I/O)."""
    engine = scheduler if scheduler is not None else build_scheduler()
    instant = require_utc(when, field="review instant")
    return engine.review_card(card, rating, review_datetime=instant)


@contextmanager
def seeded_fuzz(seed: int) -> Iterator[None]:
    """Seed py-fsrs' fuzz for the duration of the block (deterministic tests).

    py-fsrs draws the fuzz offset from the ``random`` module, so the only way to
    make a fuzzed interval reproducible is to seed that generator; the previous
    state is restored on exit, which keeps the production path untouched.
    """
    state = random.getstate()
    random.seed(seed)
    try:
        yield
    finally:
        random.setstate(state)


__all__ = [
    "DEFAULT_WEIGHTS",
    "FSRS_PARAMETER_COUNT",
    "PRESETS",
    "SRS_CONFIG_PATH",
    "SrsConfig",
    "build_replay_scheduler",
    "build_scheduler",
    "check_preset",
    "load_active_parameters",
    "load_srs_config",
    "parse_duration",
    "schedule",
    "seeded_fuzz",
    "to_review_log",
    "to_rating",
]

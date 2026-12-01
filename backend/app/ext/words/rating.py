"""FSRS rating of one appearance in the word game (ROADMAP §4.5, §3.6, §7 T4.6).

Every appearance of a word becomes one review of the **FSRS-6 ``words`` preset**
(ADR-011): parameters and logs of their own, separate from the spoken cards. The
grade is not decided here — it comes from the canonical rubric
``content/rubrics/word_game_rubric.yaml`` (§3.6), quoted below as the ROADMAP
writes it:

    precedence: [again, hard, easy, good]
    default: good
    again: {any_of: {listen_correct: false, translate_correct: false}}
    hard:  {any_of: {replays_gte: 2, listen_rt_gt: 4.0, translate_rt_gt: 5.0}}
    easy:  {all_of: {replays_eq: 0, listen_rt_lte: 1.5, translate_rt_lte: 2.0}}
    good:  {all_of: {listen_correct: true, translate_correct: true}}

:func:`evaluate_rubric` is a small, general evaluator of that document
(``precedence`` order, ``any_of``/``all_of``, thresholds compared with the suffix
of the condition name), so changing a threshold in the YAML changes the game —
nothing is duplicated in Python and every boundary is testable.

This module then writes the two append-only artefacts of §3.5: the FSRS state of
the word (``ep.words.fsrs_state_json`` + ``due_at``) and one
``ep.word_review_logs`` row with a **UTC** ``review_datetime_utc`` (ADR-006).
"""

from __future__ import annotations

import logging
import math
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from fsrs import Card, Rating, State
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core import config as ext_config
from app.ext.core.clock import utcnow
from app.ext.db.models import Word, WordReviewLog
from app.ext.srs.cards import (
    STATE_KEYS,
    as_utc,
    new_card,
    parse_utc,
    require_utc,
    serialise_state,
)
from app.ext.srs.scheduler import build_scheduler, load_active_parameters, schedule
from app.ext.words.distractors import STEP_LISTEN, STEP_TRANSLATE
from app.ext.words.selection import Appearance, WordGameError

logger = logging.getLogger("app.ext.words.rating")

#: ``ep.fsrs_parameters.preset`` of the word game (§3.5, ADR-011).
PRESET: Final = "words"

#: ``ep.word_review_logs.mode`` accepted values (§3.5).
REVIEW_MODES: Final[tuple[str, ...]] = (
    "game_due",
    "game_new",
    "game_free",
    "spontaneous_live",
)

#: Rubric name → py-fsrs rating (``again``=1 … ``easy``=4).
RATINGS: Final[dict[str, Rating]] = {
    "again": Rating.Again,
    "hard": Rating.Hard,
    "good": Rating.Good,
    "easy": Rating.Easy,
}

#: Comparators understood by the rubric, longest suffix first.
COMPARATORS: Final[tuple[tuple[str, str], ...]] = (
    ("_between", "between"),
    ("_lte", "lte"),
    ("_gte", "gte"),
    ("_lt", "lt"),
    ("_gt", "gt"),
    ("_eq", "eq"),
)

#: Keys of the rubric that are not grades (§3.6).
RUBRIC_METADATA: Final[frozenset[str]] = frozenset({"precedence", "default", "rt_clock"})


class WordRatingError(WordGameError):
    """The appearance cannot be graded or scheduled."""


class RubricError(WordRatingError):
    """``word_game_rubric.yaml`` is malformed or names an unknown condition."""


class InvalidWordStateError(WordRatingError):
    """``ep.words.fsrs_state_json`` does not hold a readable card."""


@dataclass(frozen=True, slots=True)
class Facts:
    """The graded facts of one appearance (§4.5 table).

    ``listen_rt`` and ``translate_rt`` are **seconds** (the rubric says "Tempos em
    segundos"): step 1 counts from the end of the audio, step 2 from the moment
    the options appear (``word_game_rubric.yaml`` → ``rt_clock``).
    """

    listen_correct: bool = False
    translate_correct: bool = False
    replays: int = 0
    listen_rt: float | None = None
    translate_rt: float | None = None

    @classmethod
    def from_appearance(cls, appearance: Appearance) -> Facts:
        """Build the facts from the answers of one appearance."""
        listen = appearance.answer_for(STEP_LISTEN)
        translate = appearance.answer_for(STEP_TRANSLATE)
        return cls(
            listen_correct=bool(listen is not None and listen.is_correct),
            translate_correct=bool(translate is not None and translate.is_correct),
            replays=int(listen.replays) if listen is not None else 0,
            listen_rt=_seconds(listen.rt_ms) if listen is not None else None,
            translate_rt=_seconds(translate.rt_ms) if translate is not None else None,
        )

    def values(self) -> dict[str, Any]:
        """The namespace the rubric compares against."""
        return {
            "listen_correct": self.listen_correct,
            "translate_correct": self.translate_correct,
            "replays": self.replays,
            "listen_rt": self.listen_rt,
            "translate_rt": self.translate_rt,
        }

    def validate(self) -> Facts:
        """Reject impossible facts (a negative time or replay count)."""
        if isinstance(self.replays, bool) or not isinstance(self.replays, int):
            raise WordRatingError(f"replays must be an integer, got {self.replays!r}")
        if self.replays < 0:
            raise WordRatingError(f"replays must be >= 0, got {self.replays}")
        for name in ("listen_rt", "translate_rt"):
            value = getattr(self, name)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise WordRatingError(f"{name} must be a number of seconds, got {value!r}")
            if not math.isfinite(float(value)) or float(value) < 0:
                raise WordRatingError(f"{name} must be a finite number >= 0, got {value!r}")
        return self


def _seconds(rt_ms: int | None) -> float | None:
    if rt_ms is None:
        return None
    return round(float(rt_ms) / 1000.0, 3)


# --------------------------------------------------------------------------- #
# The rubric evaluator (pure)
# --------------------------------------------------------------------------- #
def load_rubric(data: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The canonical ``content/rubrics/word_game_rubric.yaml``."""
    rubric = data if data is not None else ext_config.word_game_rubric()
    if not isinstance(rubric, Mapping) or not rubric:
        raise RubricError("content/rubrics/word_game_rubric.yaml is empty or malformed")
    precedence = rubric.get("precedence")
    if not isinstance(precedence, Sequence) or isinstance(precedence, (str, bytes)):
        raise RubricError("word_game_rubric.yaml has no 'precedence' list")
    for name in precedence:
        if name not in RATINGS:
            raise RubricError(f"word_game_rubric.yaml names an unknown grade {name!r}")
        if name not in rubric:
            raise RubricError(f"word_game_rubric.yaml has no block for grade {name!r}")
    default = rubric.get("default")
    if default not in RATINGS:
        raise RubricError(f"word_game_rubric.yaml has an unknown default grade {default!r}")
    return dict(rubric)


def evaluate_rubric(rubric: Mapping[str, Any], facts: Facts) -> str:
    """Return the grade name (``again`` … ``easy``) the rubric assigns to ``facts``.

    The blocks are tried in ``precedence`` order and the first one that matches
    wins; no match falls back to ``default`` — exactly the rule stated at the top
    of the canonical YAML.
    """
    load_rubric(rubric)  # validates the document, cheap and idempotent
    values = facts.validate().values()
    for name in rubric["precedence"]:
        if _evaluate(rubric[name], values, combine="all"):
            return str(name)
    return str(rubric["default"])


def rating_for(facts: Facts, rubric: Mapping[str, Any] | None = None) -> Rating:
    """The py-fsrs rating of one appearance."""
    return RATINGS[evaluate_rubric(rubric or load_rubric(), facts)]


def _evaluate(block: object, values: Mapping[str, Any], *, combine: str) -> bool:
    """Evaluate one rubric block (``any_of`` / ``all_of`` / a leaf of conditions)."""
    if not isinstance(block, Mapping):
        raise RubricError(f"a rubric block must be a mapping, got {block!r}")
    for key, mode in (("all_of", "all"), ("any_of", "any")):
        if key in block:
            children = _as_blocks(block[key], key)
            results = [_evaluate(child, values, combine=mode) for child in children]
            return all(results) if mode == "all" else any(results)
    conditions = [key for key in block if key not in RUBRIC_METADATA]
    results = [_condition(name, block[name], values) for name in conditions]
    if not results:  # pragma: no cover - a block with no condition is a config error
        raise RubricError(f"a rubric block has no conditions: {block!r}")
    return all(results) if combine == "all" else any(results)


def _as_blocks(value: object, where: str) -> list[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        return [value]
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        blocks = list(value)
        if not all(isinstance(block, Mapping) for block in blocks):
            raise RubricError(f"'{where}' must hold mappings, got {value!r}")
        return blocks
    raise RubricError(f"'{where}' must be a mapping or a list of mappings, got {value!r}")


def _condition(name: str, expected: object, values: Mapping[str, Any]) -> bool:
    """Evaluate one condition such as ``listen_rt_gt: 4.0``."""
    field, comparator = _split(name)
    if field not in values:
        raise RubricError(f"word_game_rubric.yaml uses an unknown condition {name!r}")
    actual = values[field]
    if actual is None:
        # A step that was not played has no time: every numeric comparison is false.
        return False
    if comparator == "between":
        low, high = _as_pair(expected, name)
        return _comparable(actual) and low <= float(actual) <= high
    if comparator == "eq":
        return _equals(actual, expected)
    if not _comparable(actual):
        return False
    value = float(actual)
    target = _as_number(expected, name)
    if comparator == "lt":
        return value < target
    if comparator == "lte":
        return value <= target
    if comparator == "gt":
        return value > target
    return value >= target


def _split(name: str) -> tuple[str, str]:
    """Split ``listen_rt_gt`` into ``("listen_rt", "gt")``; no suffix means ``eq``."""
    for suffix, comparator in COMPARATORS:
        if name.endswith(suffix) and len(name) > len(suffix):
            return name[: -len(suffix)], comparator
    return name, "eq"


def _comparable(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _equals(actual: object, expected: object) -> bool:
    if isinstance(actual, bool) or isinstance(expected, bool):
        return bool(actual) is bool(expected)
    if _comparable(actual) and _comparable(expected):
        return float(actual) == float(expected)  # type: ignore[arg-type]
    return actual == expected


def _as_number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RubricError(f"the threshold of {name!r} must be a number, got {value!r}")
    return float(value)


def _as_pair(value: object, name: str) -> tuple[float, float]:
    if (
        not isinstance(value, Sequence)
        or isinstance(value, (str, bytes))
        or len(value) != 2
    ):
        raise RubricError(f"the threshold of {name!r} must be a pair, got {value!r}")
    low, high = float(_as_number(value[0], name)), float(_as_number(value[1], name))
    if low > high:
        raise RubricError(f"the threshold of {name!r} must be ascending, got {value!r}")
    return low, high


# --------------------------------------------------------------------------- #
# FSRS state of a word (preset 'words')
# --------------------------------------------------------------------------- #
def load_word_card(word: Word, *, now: datetime | None = None) -> Card:
    """Rebuild the ``fsrs.Card`` stored in ``ep.words.fsrs_state_json``."""
    stored = word.fsrs_state_json
    if not stored:
        due = as_utc(word.due_at, field="words.due_at") if word.due_at else None
        return new_card(word.id, now=due if due is not None else now)
    if not isinstance(stored, Mapping):
        raise InvalidWordStateError(
            f"words.fsrs_state_json of word {word.id} must be an object, "
            f"got {type(stored).__name__}"
        )
    missing = [key for key in STATE_KEYS if key not in stored]
    if missing:
        raise InvalidWordStateError(
            f"words.fsrs_state_json of word {word.id} is missing {missing}"
        )
    try:
        last_review = stored["last_review"]
        return Card(
            card_id=int(stored["card_id"]),
            state=State(int(stored["state"])),
            step=None if stored["step"] is None else int(stored["step"]),
            stability=None if stored["stability"] is None else float(stored["stability"]),
            difficulty=None if stored["difficulty"] is None else float(stored["difficulty"]),
            due=parse_utc(str(stored["due"]), field="words.fsrs_state_json['due']"),
            last_review=(
                None
                if last_review is None
                else parse_utc(str(last_review), field="words.fsrs_state_json['last_review']")
            ),
        )
    except (TypeError, ValueError) as error:
        raise InvalidWordStateError(
            f"words.fsrs_state_json of word {word.id} is invalid: {error}"
        ) from error


def store_word_card(word: Word, card: Card) -> None:
    """Persist the scheduled card: JSON state and the indexed ``due_at`` together."""
    word.fsrs_state_json = serialise_state(card)
    word.due_at = as_utc(card.due, field="word due instant")


def review_mode_for(word: Word, *, was_new: bool, now: datetime) -> str:
    """``ep.word_review_logs.mode`` of this appearance.

    Derived from the state instead of remembered, so the answer endpoint stays
    stateless: a word that never collected a review is ``game_new``; one whose
    ``due_at`` has already passed is ``game_due`` (the FSRS queue level); the rest
    is ``game_free`` (practice). ``spontaneous_live`` belongs to the reinjection of
    T4.5 and is never produced here.
    """
    if was_new:
        return "game_new"
    if word.due_at is not None and as_utc(word.due_at, field="words.due_at") <= now:
        return "game_due"
    return "game_free"


# --------------------------------------------------------------------------- #
# The write path
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class WordReviewOutcome:
    """What one graded appearance did, returned to the API layer."""

    word_id: uuid.UUID
    log_id: int
    entry: str
    rating: int
    mode: str
    was_new: bool
    state: str
    due_at: datetime
    interval_seconds: float
    stability: float | None
    difficulty: float | None

    def public(self) -> dict[str, Any]:
        """JSON-friendly shape for ``POST /word-game/answers``."""
        return {
            "word_id": str(self.word_id),
            "log_id": self.log_id,
            "entry": self.entry,
            "rating": self.rating,
            "mode": self.mode,
            "was_new": self.was_new,
            "state": self.state,
            "due_at": as_utc(self.due_at).isoformat().replace("+00:00", "Z"),
            "interval_seconds": self.interval_seconds,
            "stability": self.stability,
            "difficulty": self.difficulty,
        }


async def apply_rating(
    session: AsyncSession,
    word: Word,
    facts: Facts,
    *,
    now: datetime | None = None,
    mode: str | None = None,
    session_id: uuid.UUID | str | None = None,
    rubric: Mapping[str, Any] | None = None,
    parameters: Sequence[float] | None = None,
    commit: bool = False,
) -> WordReviewOutcome:
    """Grade one appearance, reschedule the word and append the review log.

    Returns the outcome; ``commit=False`` leaves the transaction to the caller (the
    answer endpoint writes the answer and the review in the same unit of work).
    """
    instant = require_utc(now, field="review instant") if now is not None else utcnow()
    grade = evaluate_rubric(rubric or load_rubric(), facts)
    card = load_word_card(word, now=instant)
    was_new = not word.fsrs_state_json
    resolved_mode = mode or review_mode_for(word, was_new=was_new, now=instant)
    if resolved_mode not in REVIEW_MODES:
        raise WordRatingError(
            f"unknown review mode {resolved_mode!r}; expected one of {list(REVIEW_MODES)}"
        )
    weights = (
        parameters
        if parameters is not None
        else await load_active_parameters(session, word.user_id, preset=PRESET)
    )
    engine = build_scheduler(parameters=weights)
    scheduled, _log = schedule(card, RATINGS[grade], instant, scheduler=engine)
    store_word_card(word, scheduled)
    logger.debug("word %s graded %s (%s)", word.id, grade, resolved_mode)

    review = WordReviewLog(
        word_id=word.id,
        user_id=word.user_id,
        rating=int(RATINGS[grade]),
        mode=resolved_mode,
        session_id=_uuid_or_none(session_id),
        review_datetime_utc=instant,
    )
    session.add(review)
    await session.flush()
    if commit:
        await session.commit()
    return WordReviewOutcome(
        word_id=word.id,
        log_id=int(review.id),
        entry=grade,
        rating=int(RATINGS[grade]),
        mode=resolved_mode,
        was_new=was_new,
        state=_state_name(scheduled),
        due_at=scheduled.due,
        interval_seconds=(scheduled.due - instant).total_seconds(),
        stability=scheduled.stability,
        difficulty=scheduled.difficulty,
    )


def _uuid_or_none(value: uuid.UUID | str | None) -> uuid.UUID | None:
    if value is None:
        return None
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError) as error:
        raise WordRatingError(f"{value!r} is not a session id") from error


def _state_name(card: Card) -> str:
    return card.state.name.lower()


__all__ = [
    "COMPARATORS",
    "PRESET",
    "RATINGS",
    "REVIEW_MODES",
    "RUBRIC_METADATA",
    "Facts",
    "InvalidWordStateError",
    "RubricError",
    "WordRatingError",
    "WordReviewOutcome",
    "apply_rating",
    "evaluate_rubric",
    "load_rubric",
    "load_word_card",
    "rating_for",
    "review_mode_for",
    "store_word_card",
]

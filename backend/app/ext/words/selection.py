"""The queue of one game match (ROADMAP §4.5, §7 T4.6).

ROADMAP §4.5 fixes the order in which a word enters a match:

1. **words that came back from an error** — the loser of a round returns after
   3–5 other words (``word_game.requeue_after_error``);
2. **due words**, the ones with the **lowest retrievability** first
   (:func:`retrievability`, FSRS-6 through :mod:`app.ext.srs`);
3. **new words**, up to the daily budget (``word_game.new_words_per_day``);
4. **free practice**, weighted by ``1 − retrievability``, with a
   ``word_game.mastered_check_rate`` (5 %) sample of the mastered words — a
   mastered word is otherwise never drawn again.

The same word never repeats closer than ``word_game.min_gap`` items (3), counted
in *appearances* (a word played through the two steps is one appearance).

Everything here is a **pure function of a snapshot** — the words, the answers of
the match and the clock — so the selector is exercised without a database and
answers in microseconds per item (the acceptance criterion is < 100 ms). The
database reads live in :mod:`app.ext.words.game`.

This module is also the single reader of ``config/flags.yaml['word_game']``
(:func:`load_config`): the audio, round, rating and ranking modules import
:class:`WordGameConfig` from here, so a knob is parsed in exactly one place
(ROADMAP §3.6, "no hardcoded thresholds").
"""

from __future__ import annotations

import hashlib
import logging
import math
import random
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from functools import lru_cache
from typing import Any, Final

from fsrs import Card, Scheduler, State

from app.ext.core import config as ext_config
from app.ext.core.clock import utcnow
from app.ext.db.models import Word
from app.ext.srs.cards import as_utc, parse_utc, require_utc
from app.ext.srs.scheduler import build_scheduler
from app.ext.words.distractors import STEP_LISTEN, STEP_TRANSLATE

logger = logging.getLogger("app.ext.words.selection")

#: Where the canonical knobs live (§3.6), quoted in every error message.
GAME_CONFIG_PATH: Final = "config/flags.yaml['word_game']"

#: Tier names of the ranking (§4.5) — shared with :mod:`app.ext.words.ranking`.
TIER_NEW: Final = "new"
TIER_LEARNING: Final = "learning"
TIER_CONSOLIDATING: Final = "consolidating"
TIER_MASTERED: Final = "mastered"

#: The two steps a word plays through, in order (§4.5).
STEPS: Final[tuple[str, ...]] = (STEP_LISTEN, STEP_TRANSLATE)

#: Floor of the ``1 − R`` sampling weight, so a mastered word still has a chance.
MIN_FREE_WEIGHT: Final = 1e-6


class WordGameError(RuntimeError):
    """The game cannot build the queue it was asked for."""


class WordGameConfigError(WordGameError):
    """``config/flags.yaml['word_game']`` is missing a value this package needs."""


# --------------------------------------------------------------------------- #
# Canonical configuration (§3.6)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class WordGameConfig:
    """The ``word_game`` block of ``config/flags.yaml`` as typed values."""

    options_per_step: int
    new_words_per_day: int
    requeue_after_error: tuple[int, int]
    min_gap: int
    mastered_check_rate: float
    time_attack_s: tuple[int, ...]
    hvpt_min_voices: int
    slow_replay_speed: float
    learning_days: float
    mastered_days: float
    pool_size: int
    drop_after_ambiguous_reports: int
    pronunciation_enabled: bool
    pronunciation_affects_rating: bool

    @property
    def distractors_per_set(self) -> int:
        """How many distractors sit behind one target (4 options → 3)."""
        return self.options_per_step - 1

    @property
    def modes(self) -> tuple[str, ...]:
        """``ep.word_game_sessions.mode`` values built from ``time_attack_s``."""
        attack = tuple(f"time_attack_{seconds}" for seconds in self.time_attack_s)
        return ("endless", *attack)

    def review_mode_for(self, queue: QueueKind, *, was_new: bool) -> str:
        """Map a queue level to ``ep.word_review_logs.mode`` (§3.5)."""
        if was_new or queue is QueueKind.NEW:
            return "game_new"
        if queue is QueueKind.DUE or queue is QueueKind.ERROR:
            return "game_due"
        return "game_free"


def _missing(key: str) -> WordGameConfigError:
    return WordGameConfigError(
        f"missing required key {GAME_CONFIG_PATH}['{key}']; it is canonical in ROADMAP §3.6 "
        "(regenerate with `python scripts/roadmap_sync.py --write`)"
    )


def _require(data: Mapping[str, Any], key: str) -> Any:
    if key not in data:
        raise _missing(key)
    return data[key]


def _as_int(data: Mapping[str, Any], key: str, *, minimum: int = 0) -> int:
    value = _require(data, key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise WordGameConfigError(f"{GAME_CONFIG_PATH}['{key}'] must be an integer, got {value!r}")
    if value < minimum:
        raise WordGameConfigError(f"{GAME_CONFIG_PATH}['{key}'] must be >= {minimum}, got {value}")
    return value


def _as_float(data: Mapping[str, Any], key: str, *, minimum: float = 0.0) -> float:
    value = _require(data, key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WordGameConfigError(f"{GAME_CONFIG_PATH}['{key}'] must be a number, got {value!r}")
    number = float(value)
    if not math.isfinite(number) or number < minimum:
        raise WordGameConfigError(f"{GAME_CONFIG_PATH}['{key}'] must be >= {minimum}, got {value}")
    return number


def _as_bool(data: Mapping[str, Any], key: str) -> bool:
    value = _require(data, key)
    if not isinstance(value, bool):
        raise WordGameConfigError(f"{GAME_CONFIG_PATH}['{key}'] must be a boolean, got {value!r}")
    return value


def _as_int_pair(data: Mapping[str, Any], key: str) -> tuple[int, int]:
    value = _require(data, key)
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 2
        or any(isinstance(item, bool) or not isinstance(item, int) for item in value)
    ):
        raise WordGameConfigError(
            f"{GAME_CONFIG_PATH}['{key}'] must be a pair of integers like [3, 5], got {value!r}"
        )
    low, high = int(value[0]), int(value[1])
    if low > high:
        raise WordGameConfigError(f"{GAME_CONFIG_PATH}['{key}'] must be ascending, got {value!r}")
    return low, high


def _as_positive_int_list(data: Mapping[str, Any], key: str) -> tuple[int, ...]:
    value = _require(data, key)
    if not isinstance(value, (list, tuple)) or not value:
        raise WordGameConfigError(
            f"{GAME_CONFIG_PATH}['{key}'] must be a non-empty list of integers, got {value!r}"
        )
    numbers: list[int] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int) or item <= 0:
            raise WordGameConfigError(
                f"{GAME_CONFIG_PATH}['{key}'] must hold positive integers, got {value!r}"
            )
        numbers.append(int(item))
    return tuple(numbers)


def _as_tier_days(data: Mapping[str, Any], key: str) -> tuple[float, float]:
    value = _require(data, key)
    if not isinstance(value, Mapping):
        raise WordGameConfigError(f"{GAME_CONFIG_PATH}['{key}'] must be a mapping, got {value!r}")
    learning = _as_float(dict(value), "learning", minimum=0.0)
    mastered = _as_float(dict(value), "mastered", minimum=0.0)
    if mastered <= learning:
        raise WordGameConfigError(
            f"{GAME_CONFIG_PATH}['{key}']['mastered'] must be greater than 'learning' "
            f"(got {mastered} <= {learning})"
        )
    return learning, mastered


def load_config(data: Mapping[str, Any] | None = None) -> WordGameConfig:
    """Read ``word_game`` from ``config/flags.yaml``; fail loudly when malformed."""
    source = data if data is not None else ext_config.flags().get("word_game")
    if not isinstance(source, Mapping):
        raise WordGameConfigError("config/flags.yaml has no 'word_game' block")
    game = dict(source)
    distractors = game.get("distractors")
    pronunciation = game.get("pronunciation")
    if not isinstance(distractors, Mapping):
        raise WordGameConfigError(f"{GAME_CONFIG_PATH} lacks 'distractors'")
    if not isinstance(pronunciation, Mapping):
        raise WordGameConfigError(f"{GAME_CONFIG_PATH} lacks 'pronunciation'")

    options = _as_int(game, "options_per_step", minimum=2)
    pool_size = _as_int(distractors, "pool_size", minimum=1)
    if pool_size < options - 1:
        raise WordGameConfigError(
            f"{GAME_CONFIG_PATH}['distractors']['pool_size'] must cover the options of a step"
        )
    learning_days, mastered_days = _as_tier_days(game, "tiers_stability_days")
    check_rate = _as_float(game, "mastered_check_rate")
    if check_rate > 1.0:
        raise WordGameConfigError(
            f"{GAME_CONFIG_PATH}['mastered_check_rate'] must be in [0, 1], got {check_rate}"
        )
    replay_speed = _as_float(game, "slow_replay_speed", minimum=0.01)
    if replay_speed >= 1.0:
        raise WordGameConfigError(
            f"{GAME_CONFIG_PATH}['slow_replay_speed'] must be below 1.0, got {replay_speed}"
        )
    return WordGameConfig(
        options_per_step=options,
        new_words_per_day=_as_int(game, "new_words_per_day"),
        requeue_after_error=_as_int_pair(game, "requeue_after_error"),
        min_gap=_as_int(game, "min_gap"),
        mastered_check_rate=check_rate,
        time_attack_s=_as_positive_int_list(game, "time_attack_s"),
        hvpt_min_voices=_as_int(game, "hvpt_min_voices", minimum=1),
        slow_replay_speed=replay_speed,
        learning_days=learning_days,
        mastered_days=mastered_days,
        pool_size=pool_size,
        drop_after_ambiguous_reports=_as_int(
            distractors, "drop_after_ambiguous_reports", minimum=1
        ),
        pronunciation_enabled=_as_bool(pronunciation, "enabled"),
        pronunciation_affects_rating=_as_bool(pronunciation, "affects_rating"),
    )


# --------------------------------------------------------------------------- #
# Seeds (recorded, reproducible)
# --------------------------------------------------------------------------- #
def stable_seed(*parts: object) -> int:
    """A reproducible 64-bit seed derived from ``parts`` (never ``hash()``)."""
    payload = "|".join(str(part) for part in parts)
    return int.from_bytes(hashlib.sha256(payload.encode("utf-8")).digest()[:8], "big")


def requeue_distance(
    config: WordGameConfig,
    *,
    word_id: uuid.UUID,
    appearance_index: int,
    seed: object = 0,
) -> int:
    """How many *other* words an error waits for (``requeue_after_error``, 3–5).

    Stable for one error: the same word, appearance and seed always draw the same
    distance, so asking for the next item twice without answering cannot move the
    requeue.
    """
    low, high = config.requeue_after_error
    if low == high:
        return low
    generator = random.Random(stable_seed(seed, word_id, appearance_index, "requeue"))  # noqa: S311
    return generator.randint(low, high)  # noqa: S311 - reproducible game randomness


# --------------------------------------------------------------------------- #
# Retrievability (FSRS-6)
# --------------------------------------------------------------------------- #
@lru_cache(maxsize=1)
def _shared_scheduler() -> Scheduler:
    """The scheduler behind :func:`retrievability` (built once, from ``flags.yaml``).

    T8.1 replaces the *weights* per user; retrievability only depends on the decay
    parameter of the preset, so the queue reads the canonical configuration.  The
    scheduler is cached because :func:`select_next` asks for the retrievability of
    every candidate (the < 100 ms per item criterion).
    """
    return build_scheduler()


def clear_scheduler_cache() -> None:
    """Drop the cached scheduler (tests that rewrite ``config/flags.yaml``)."""
    _shared_scheduler.cache_clear()


def retrievability(
    state: WordState, now: datetime, *, scheduler: Scheduler | None = None
) -> float:
    """Predicted probability that the learner recalls the word at ``now``.

    ``0.0`` for a word that was never played (no FSRS state yet), which is the
    neutral value for the ``1 − R`` weight of the free-practice level.
    """
    card = state.card()
    if card is None:
        return 0.0
    engine = scheduler if scheduler is not None else _shared_scheduler()
    try:
        value = float(engine.get_card_retrievability(card, now))
    except (ValueError, TypeError):  # pragma: no cover - defensive on corrupt state
        logger.warning("could not compute retrievability for word %s", state.word_id)
        return 0.0
    return min(max(value, 0.0), 1.0)


# --------------------------------------------------------------------------- #
# Snapshot of one word
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True, eq=False)
class WordState:
    """The selection-relevant fields of ``ep.words`` (one row, no ORM dependency)."""

    word_id: uuid.UUID
    due_at: datetime | None = None
    fsrs_state_json: Mapping[str, Any] | None = None
    created_at: datetime | None = None
    status: str = "ready"

    @classmethod
    def from_word(cls, word: Word) -> WordState:
        """Build the snapshot of an ORM row."""
        return cls(
            word_id=word.id,
            due_at=word.due_at,
            fsrs_state_json=word.fsrs_state_json,
            created_at=word.created_at,
            status=word.status,
        )

    @property
    def played(self) -> bool:
        """True once the word collected its first review (``fsrs_state_json`` set)."""
        return bool(self.fsrs_state_json)

    @property
    def stability(self) -> float | None:
        """FSRS stability in days, or ``None`` before the first review."""
        return _number(self.fsrs_state_json, "stability")

    @property
    def last_review(self) -> datetime | None:
        """UTC instant of the last review, or ``None``."""
        return _instant(self.fsrs_state_json, "last_review")

    def card(self) -> Card | None:
        """The ``fsrs.Card`` behind the word, or ``None`` when it was never played."""
        stored = self.fsrs_state_json
        if not stored:
            return None
        try:
            return Card(
                card_id=int(stored["card_id"]),
                state=State(int(stored["state"])),
                step=None if stored.get("step") is None else int(stored["step"]),
                stability=_number(stored, "stability"),
                difficulty=_number(stored, "difficulty"),
                due=_instant(stored, "due") or (self.due_at or utcnow()),
                last_review=_instant(stored, "last_review"),
            )
        except (KeyError, TypeError, ValueError):  # pragma: no cover - corrupt row
            logger.warning("word %s has an unreadable fsrs_state_json", self.word_id)
            return None

    def is_due(self, now: datetime) -> bool:
        """True when the word is played and its ``due_at`` has passed."""
        if not self.played or self.due_at is None:
            return False
        return as_utc(self.due_at, field="words.due_at") <= now

    def tier(self, config: WordGameConfig) -> str:
        """Ranking tier of the word (§4.5): new · learning · consolidating · mastered."""
        stability = self.stability
        if not self.played or stability is None:
            return TIER_NEW
        if stability < config.learning_days:
            return TIER_LEARNING
        if stability < config.mastered_days:
            return TIER_CONSOLIDATING
        return TIER_MASTERED


def _number(state: Mapping[str, Any] | None, key: str) -> float | None:
    if not state:
        return None
    value = state.get(key)
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):  # pragma: no cover - defensive on corrupt state
        return None


def _instant(state: Mapping[str, Any] | None, key: str) -> datetime | None:
    if not state:
        return None
    value = state.get(key)
    if not isinstance(value, str) or not value:
        return None
    try:
        return parse_utc(value, field=f"fsrs_state_json['{key}']")
    except Exception:  # noqa: BLE001 - a broken instant is "unknown", not fatal
        return None


# --------------------------------------------------------------------------- #
# History of the match
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class AnswerRecord:
    """One answered step of the match (``ep.word_game_answers``, append-only)."""

    word_id: uuid.UUID
    step: str
    is_correct: bool
    rt_ms: int | None = None
    replays: int = 0


@dataclass(frozen=True, slots=True)
class Appearance:
    """One showing of a word: its steps, in order."""

    word_id: uuid.UUID
    index: int
    answers: tuple[AnswerRecord, ...]

    @property
    def failed(self) -> bool:
        """True when a step was wrong: the round is over and the word requeues."""
        return any(not answer.is_correct for answer in self.answers)

    @property
    def complete(self) -> bool:
        """True when both steps were answered (or the round stopped on an error)."""
        return self.failed or len(self.answers) >= len(STEPS)

    @property
    def correct(self) -> bool:
        """True only when both steps are right (§4.5: the word counts as learned)."""
        return self.complete and not self.failed and len(self.answers) >= len(STEPS)

    def answer_for(self, step: str) -> AnswerRecord | None:
        """The last answer of one step, or ``None`` when it was not played."""
        found: AnswerRecord | None = None
        for answer in self.answers:
            if answer.step == step:
                found = answer
        return found


@dataclass(frozen=True, slots=True)
class PendingRequeue:
    """An in-match error that still has to come back (§4.5, level 1 of the queue)."""

    word_id: uuid.UUID
    appearance_index: int
    return_index: int


@dataclass(frozen=True, slots=True)
class MatchState:
    """What the answers of one match say about its progress."""

    appearances: tuple[Appearance, ...]

    @classmethod
    def from_answers(cls, answers: Iterable[AnswerRecord]) -> MatchState:
        """Collapse the append-only answer log into appearances, in order.

        Two consecutive answers of the same word belong to the same showing (the
        listen step and then the translate step); a word that comes back after
        other words starts a new appearance.
        """
        runs: list[Appearance] = []
        for record in answers:
            if runs and runs[-1].word_id == record.word_id:
                previous = runs[-1]
                runs[-1] = Appearance(previous.word_id, previous.index, (*previous.answers, record))
            else:
                runs.append(Appearance(record.word_id, len(runs), (record,)))
        return cls(tuple(runs))

    @property
    def position(self) -> int:
        """Index the next appearance will occupy (``len(appearances)``)."""
        return len(self.appearances)

    @property
    def words(self) -> tuple[uuid.UUID, ...]:
        """The words of the match, in appearance order."""
        return tuple(appearance.word_id for appearance in self.appearances)

    def recent(self, gap: int) -> frozenset[uuid.UUID]:
        """Words shown in the last ``gap`` appearances (``word_game.min_gap``)."""
        if gap <= 0:
            return frozenset()
        return frozenset(self.words[-gap:])

    def last_index(self, word_id: uuid.UUID) -> int | None:
        """Index of the last appearance of ``word_id``, or ``None``."""
        for appearance in reversed(self.appearances):
            if appearance.word_id == word_id:
                return appearance.index
        return None

    def pending_requeues(
        self, config: WordGameConfig, *, seed: object = 0
    ) -> tuple[PendingRequeue, ...]:
        """Errors that have not come back yet, earliest return first.

        An error is resolved as soon as the word appears again after the failed
        appearance, so a second failure schedules its own requeue.
        """
        last: dict[uuid.UUID, int] = {}
        scheduled: list[PendingRequeue] = []
        for appearance in self.appearances:
            last[appearance.word_id] = appearance.index
            if not appearance.failed:
                continue
            distance = requeue_distance(
                config,
                word_id=appearance.word_id,
                appearance_index=appearance.index,
                seed=seed,
            )
            scheduled.append(
                PendingRequeue(
                    word_id=appearance.word_id,
                    appearance_index=appearance.index,
                    return_index=appearance.index + 1 + distance,
                )
            )
        pending = [
            requeue for requeue in scheduled if last[requeue.word_id] <= requeue.appearance_index
        ]
        return tuple(
            sorted(pending, key=lambda item: (item.return_index, item.appearance_index))
        )


# --------------------------------------------------------------------------- #
# The selector
# --------------------------------------------------------------------------- #
class QueueKind(StrEnum):
    """Why a word is the next item of the match (§4.5, levels 1–4)."""

    ERROR = "error"
    DUE = "due"
    NEW = "new"
    FREE = "free"


@dataclass(frozen=True, slots=True)
class Selection:
    """The next word of the match, with the level that produced it."""

    word_id: uuid.UUID
    queue: QueueKind
    position: int
    reason: str
    retrievability: float | None = None


def select_next(
    words: Sequence[WordState],
    state: MatchState,
    *,
    config: WordGameConfig | None = None,
    now: datetime | None = None,
    introduced_today: int = 0,
    seed: object = 0,
    rng: random.Random | None = None,
) -> Selection | None:
    """Pick the next appearance of the match, or ``None`` when the bank is dry.

    ``introduced_today`` is the number of new words already introduced today
    (``ep.word_review_logs`` with ``mode = 'game_new'``); ``seed`` makes the free
    practice and the requeue distances reproducible per match.
    """
    active = config or load_config()
    instant = require_utc(now, field="selection instant") if now is not None else utcnow()
    position = state.position
    recent = state.recent(active.min_gap)
    by_id = {word.word_id: word for word in words}
    engine = _shared_scheduler()

    # 1. in-match errors, in the order they are due to come back.
    pending = state.pending_requeues(active, seed=seed)
    for requeue in pending:
        if requeue.return_index > position:
            continue
        if requeue.word_id in recent:
            continue
        word = by_id.get(requeue.word_id)
        if word is None or word.status != "ready":
            continue
        return Selection(
            word_id=word.word_id,
            queue=QueueKind.ERROR,
            position=position,
            reason=(
                f"returns after the error at item {requeue.appearance_index} "
                f"(scheduled for {requeue.return_index})"
            ),
            retrievability=retrievability(word, instant, scheduler=engine),
        )

    # A word waiting for its requeue is *only* reachable through level 1: another
    # level picking it now would break the 3–5 item distance of §4.5.
    waiting = frozenset(
        requeue.word_id for requeue in pending if requeue.return_index > position
    )

    # 2. due words, lowest retrievability first.
    due = [
        word
        for word in words
        if word.word_id not in recent and word.word_id not in waiting and word.is_due(instant)
    ]
    if due:
        ranked = sorted(
            due,
            key=lambda word: (
                retrievability(word, instant, scheduler=engine),
                as_utc(word.due_at, field="words.due_at") if word.due_at else instant,
                str(word.word_id),
            ),
        )
        weakest = ranked[0]
        return Selection(
            word_id=weakest.word_id,
            queue=QueueKind.DUE,
            position=position,
            reason="due now; lowest retrievability first",
            retrievability=retrievability(weakest, instant, scheduler=engine),
        )

    # 3. new words, up to the daily budget.
    if introduced_today < active.new_words_per_day:
        fresh = [
            word
            for word in words
            if not word.played
            and word.word_id not in recent
            and word.word_id not in waiting
            and word.status == "ready"
        ]
        if fresh:
            fresh.sort(key=lambda word: _created_key(word, instant))
            return Selection(
                word_id=fresh[0].word_id,
                queue=QueueKind.NEW,
                position=position,
                reason=f"new word ({introduced_today + 1}/{active.new_words_per_day} today)",
                retrievability=0.0,
            )

    # 4. free practice, weighted by 1 − R, with the 5 % check of the mastered ones.
    played = [
        word
        for word in words
        if word.played
        and word.word_id not in recent
        and word.word_id not in waiting
        and word.status == "ready"
    ]
    if not played:
        return None
    mastered = [word for word in played if word.tier(active) == TIER_MASTERED]
    rest = [word for word in played if word.tier(active) != TIER_MASTERED]
    generator = rng if rng is not None else random.Random(stable_seed(seed, position, "free"))  # noqa: S311
    if mastered and (not rest or generator.random() < active.mastered_check_rate):  # noqa: S311
        chosen = generator.choice(mastered)  # noqa: S311 - reproducible game randomness
        return Selection(
            word_id=chosen.word_id,
            queue=QueueKind.FREE,
            position=position,
            reason=(
                "sample of the mastered words "
                f"({active.mastered_check_rate:.0%} check of §4.5)"
            ),
            retrievability=retrievability(chosen, instant, scheduler=engine),
        )
    if not rest:
        return None
    weights = [
        max(MIN_FREE_WEIGHT, 1.0 - retrievability(word, instant, scheduler=engine))
        for word in rest
    ]
    chosen = generator.choices(rest, weights=weights, k=1)[0]  # noqa: S311
    return Selection(
        word_id=chosen.word_id,
        queue=QueueKind.FREE,
        position=position,
        reason="free practice weighted by 1 − retrievability",
        retrievability=retrievability(chosen, instant, scheduler=engine),
    )


def reset_scheduler_cache() -> None:
    """Alias of :func:`clear_scheduler_cache` (kept for symmetry with the tests)."""
    clear_scheduler_cache()


def _created_key(word: WordState, fallback: datetime) -> tuple[datetime, str]:
    """Ordering key of the new words: oldest first, then a stable id tie-break."""
    return (as_utc(word.created_at, field="words.created_at") if word.created_at else fallback,
            str(word.word_id))


__all__ = [
    "AnswerRecord",
    "Appearance",
    "GAME_CONFIG_PATH",
    "MIN_FREE_WEIGHT",
    "MatchState",
    "PendingRequeue",
    "QueueKind",
    "STEPS",
    "Selection",
    "TIER_CONSOLIDATING",
    "TIER_LEARNING",
    "TIER_MASTERED",
    "TIER_NEW",
    "WordGameConfig",
    "WordGameConfigError",
    "WordGameError",
    "WordState",
    "clear_scheduler_cache",
    "load_config",
    "requeue_distance",
    "reset_scheduler_cache",
    "retrievability",
    "select_next",
    "stable_seed",
]

"""Round assembly and answer checking of the word game (ROADMAP §4.5, §7 T4.6).

One *round* is one word played through the two steps of §4.5: **listen → word**
and **word → translation**. This module builds that round and grades the answer,
with two hard rules baked in:

* **the answer key stays on the server** — :class:`WordRound` carries the option
  texts in display order and the index of the right one, but :meth:`WordRound.public`
  (the only thing the API returns) drops the index, so the browser cannot read the
  solution before answering (acceptance criterion of T4.6);
* **the shuffle is seeded and recorded** — ``ep.word_game_answers.options_json``
  stores the options, the index of the right one and the seed, so every answer is
  auditable after the fact.

The three distractors of a step are drawn from the **validated** pool built by T3.6
(:mod:`app.ext.words.distractors`, ``validate_set`` runs again here), and the round
is rebuilt deterministically from ``(session_id, word_id, step, answer index)`` —
which is what lets ``POST /word-game/answers`` check an answer without a server
side round table.

The append-only log of §3.5 (``ep.word_game_answers``) is written here; the FSRS
grade and its log are written by :mod:`app.ext.words.rating`. A wrong step ends
the round, the word is requeued after 3–5 others and the appearance is graded
*Again* (``word_game_rubric.yaml``).
"""

from __future__ import annotations

import hashlib
import logging
import random
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core.clock import utcnow
from app.ext.db.models import Word, WordDistractor, WordGameAnswer, WordGameSession, WordReviewLog
from app.ext.srs.cards import as_utc, require_utc
from app.ext.tts.service import TTSService
from app.ext.words import audio as word_audio
from app.ext.words import bank, distractors, lexicon, rating, selection
from app.ext.words.selection import WordGameConfig

logger = logging.getLogger("app.ext.words.game")

STEP_LISTEN: Final = distractors.STEP_LISTEN
STEP_TRANSLATE: Final = distractors.STEP_TRANSLATE

#: Steps the game accepts today (``pronounce`` is the T6.5 upgrade, §4.5 step 3).
PLAYABLE_STEPS: Final[tuple[str, ...]] = (STEP_LISTEN, STEP_TRANSLATE)

#: How many words may be skipped because their pool is broken before giving up.
MAX_ROUND_ATTEMPTS: Final = 8

#: Longest reaction time accepted for one step (a stalled tab, not a game answer).
MAX_RT_MS: Final = 600_000

#: Longest ``chosen`` text stored in ``ep.word_game_answers.chosen``.
MAX_CHOSEN_LENGTH: Final = 200

#: Most replays recorded for one step (``replays`` is a ``smallint``).
MAX_REPLAYS: Final = 99


class GameError(selection.WordGameError):
    """The game cannot serve the request it was given."""


class RoundNotReadyError(GameError):
    """The word has no validated option set for the requested step."""


class InvalidGameState(GameError):
    """The session, the step or the measurements are not acceptable."""


@dataclass(frozen=True, slots=True)
class SessionStats:
    """The aggregate columns of ``ep.word_game_sessions`` (§3.5)."""

    words_seen: int = 0
    words_correct: int = 0
    best_streak: int = 0
    median_rt_ms: int | None = None

    def public(self) -> dict[str, Any]:
        """JSON-friendly shape for the API."""
        return {
            "words_seen": self.words_seen,
            "words_correct": self.words_correct,
            "best_streak": self.best_streak,
            "median_rt_ms": self.median_rt_ms,
        }


# --------------------------------------------------------------------------- #
# Seeded shuffle
# --------------------------------------------------------------------------- #
def round_seed(
    session_id: uuid.UUID | str,
    word_id: uuid.UUID | str,
    step: str,
    index: int,
) -> int:
    """The recorded seed of one step of one appearance.

    Deterministic on purpose: ``/next`` and ``/answers`` derive the same seed, so
    the options the browser shows are exactly the ones the server checks — and the
    seed stored in ``options_json`` reproduces the shuffle later.
    """
    payload = f"{session_id}|{word_id}|{step}|{int(index)}"
    return int.from_bytes(hashlib.sha256(payload.encode("utf-8")).digest()[:8], "big")


def answer_key_of(step: str, text: str) -> str:
    """Comparison key of an option (case/spacing/accents per step)."""
    if step == STEP_LISTEN:
        return lexicon.normalise_term(text)
    if step == STEP_TRANSLATE:
        return distractors.translation_norm(text)
    raise InvalidGameState(f"step {step!r} is not playable")


def check_answer(word: Word, step: str, chosen: str) -> bool:
    """True when ``chosen`` is the right option of ``step`` (§4.5 steps 1 and 2).

    Listen matches the word itself; translate accepts any of the accepted
    translations (``translation_main`` plus ``translations_accepted``), which are
    also the values the validator forbids as distractors — so the displayed set
    has exactly one option that can satisfy this check.
    """
    key = answer_key_of(step, chosen)
    if not key:
        return False
    if step == STEP_LISTEN:
        return key == answer_key_of(step, word.term)
    return key in distractors.accepted_translations(word)


@dataclass(frozen=True, slots=True)
class StepRound:
    """One step of a round: the options in display order and the hidden key."""

    step: str
    options: tuple[str, ...]
    correct_index: int
    seed: int

    @property
    def correct_option(self) -> str:
        """The right option (server side only)."""
        return self.options[self.correct_index]

    def as_options_json(self) -> dict[str, Any]:
        """The audit document stored in ``ep.word_game_answers.options_json``."""
        return {
            "step": self.step,
            "options": list(self.options),
            "correct_index": self.correct_index,
            "seed": self.seed,
            "correct_option": self.correct_option,
        }

    def public(self) -> dict[str, Any]:
        """The shape the browser gets: options in order, **no** answer key."""
        return {"options": list(self.options)}


@dataclass(frozen=True, slots=True)
class WordRound:
    """One appearance of one word: both steps, the drawn voice and the queue level."""

    word_id: uuid.UUID
    position: int
    steps: tuple[StepRound, ...]
    audio: tuple[word_audio.AudioChoice, ...]
    voice: word_audio.AudioChoice
    slow: word_audio.AudioChoice | None
    queue: selection.QueueKind
    config: WordGameConfig

    def step(self, step: str) -> StepRound:
        """The round of one step."""
        for item in self.steps:
            if item.step == step:
                return item
        raise InvalidGameState(f"step {step!r} is not part of this round")

    def public(self) -> dict[str, Any]:
        """The ``GET /word-game/next`` payload of §3.7 (audio + both option sets)."""
        return {
            "word_id": str(self.word_id),
            "position": self.position,
            "queue": str(self.queue),
            "audio": {
                "voice": self.voice.voice,
                "accent": self.voice.accent,
                "url": self.voice.url,
                "speed": self.voice.speed,
            },
            "slow": None if self.slow is None else {
                "voice": self.slow.voice,
                "accent": self.slow.accent,
                "url": self.slow.url,
                "speed": self.slow.speed,
            },
            "slow_speed": self.config.slow_replay_speed,
            "steps": [
                {"step": item.step, "options": list(item.options)} for item in self.steps
            ],
            "pronunciation": {
                # T6.5 owns the optional step 3; this only announces the flag the
                # rest of the game already reads (``word_game.pronunciation``).
                "enabled": self.config.pronunciation_enabled,
                "available_in": "T6.5",
                "affects_rating": self.config.pronunciation_affects_rating,
            },
        }


def build_round(
    word: Word,
    pools: Mapping[str, Sequence[distractors.Candidate]],
    *,
    session_id: uuid.UUID | str,
    position: int,
    attempt: int = 0,
    audio: Sequence[word_audio.AudioChoice] = (),
    queue: selection.QueueKind = selection.QueueKind.FREE,
    config: WordGameConfig | None = None,
) -> WordRound:
    """Assemble one appearance: seeded shuffle, 4 options per step, key server side.

    ``attempt`` is how many appearances of this word the match already graded: it
    is the seed input, so an error and its requeue never show the same shuffle,
    and ``/next`` and ``/answers`` derive the same options from
    :func:`app.ext.words.game.attempt_index`.  ``position`` is the slot the
    appearance occupies in the queue.  Raises :class:`RoundNotReadyError` when a
    step has no valid set of options, which is how a broken distractor pool
    surfaces instead of showing an unfair round.
    """
    active = config or selection.load_config()
    steps = tuple(
        _build_step(
            word,
            step,
            list(pools.get(step, ())),
            session_id=session_id,
            attempt=attempt,
            config=active,
        )
        for step in PLAYABLE_STEPS
    )
    if not audio:
        raise word_audio.WordAudioNotReady(f"word {word.id} has no audio to play in step 1")
    drawn = word_audio.voice_for_appearance(audio, seed=str(session_id), word_id=word.id)
    return WordRound(
        word_id=word.id,
        position=position,
        steps=steps,
        audio=tuple(audio),
        voice=drawn,
        slow=word_audio.slow_choice(audio, speed=active.slow_replay_speed),
        queue=queue,
        config=active,
    )


def _build_step(
    word: Word,
    step: str,
    pool: Sequence[distractors.Candidate],
    *,
    session_id: uuid.UUID | str,
    attempt: int,
    config: WordGameConfig,
) -> StepRound:
    """Pick the distractors of one step and shuffle them with the recorded seed."""
    seed = round_seed(session_id, word.id, step, attempt)
    chosen, validation = distractors.select_distractors(
        step, word, list(pool), count=config.distractors_per_set, seed=seed
    )
    if not validation.ok:
        raise RoundNotReadyError(
            f"word {word.id} has no valid {step} set: {validation.reason}"
        )
    correct_text = word.term if step == STEP_LISTEN else str(word.translation_main or "")
    if answer_key_of(step, correct_text) != validation.correct_option:
        raise RoundNotReadyError(
            f"word {word.id} disagrees with its own {step} answer key "
            f"({correct_text!r} vs {validation.correct_option!r})"
        )
    options = [correct_text, *(candidate.option_text for candidate in chosen)]
    generator = random.Random(seed)  # noqa: S311 - reproducible shuffle, not crypto
    generator.shuffle(options)  # noqa: S311
    try:
        correct_index = options.index(correct_text)
    except ValueError as error:  # pragma: no cover - defensive, the list is built above
        raise RoundNotReadyError(f"the {step} set lost its correct option") from error
    if len(options) != config.options_per_step:
        raise RoundNotReadyError(
            f"expected {config.options_per_step} options, got {len(options)}"
        )
    return StepRound(step=step, options=tuple(options), correct_index=correct_index, seed=seed)


# --------------------------------------------------------------------------- #
# Reading the database
# --------------------------------------------------------------------------- #
async def load_word(session: AsyncSession, word_id: uuid.UUID | str) -> Word:
    """One word by id, or :class:`GameError`."""
    try:
        identifier = word_id if isinstance(word_id, uuid.UUID) else uuid.UUID(str(word_id))
    except (TypeError, ValueError) as error:
        raise GameError(f"{word_id!r} is not a word id") from error
    word = await session.get(Word, identifier)
    if word is None:
        raise GameError(f"word {identifier} not found")
    return word


async def load_words(session: AsyncSession, user_id: int) -> list[Word]:
    """Every playable word of the learner (``status = 'ready'``, §3.5)."""
    result = await session.execute(
        select(Word).where(Word.user_id == user_id, Word.status == bank.STATUS_READY)
    )
    return list(result.scalars().all())


async def attempt_index(
    session: AsyncSession, session_id: uuid.UUID, word_id: uuid.UUID
) -> int:
    """How many appearances of this word the match already graded (seed input).

    One ``ep.word_review_logs`` row is appended per finished appearance, so the
    count is exactly "the first time" (0), "the requeue" (1) and so on — and it is
    the same number for the listen and the translate step of one appearance, which
    is what keeps ``/next`` and ``/answers`` in agreement.
    """
    total = (
        await session.execute(
            select(func.count())
            .select_from(WordReviewLog)
            .where(
                WordReviewLog.session_id == session_id,
                WordReviewLog.word_id == word_id,
            )
        )
    ).scalar_one()
    return int(total or 0)


async def load_pool(
    session: AsyncSession,
    word_id: uuid.UUID,
    step: str,
    *,
    config: WordGameConfig | None = None,
) -> tuple[distractors.Candidate, ...]:
    """The validated distractors of one step, ambiguous ones dropped (§4.5).

    ``word_game.distractors.drop_after_ambiguous_reports`` (2) takes a distractor
    out of the pool for good: the row stays (nothing is deleted) but it is no
    longer ``validated`` and never shows up again.
    """
    active = config or selection.load_config()
    result = await session.execute(
        select(WordDistractor)
        .where(
            WordDistractor.word_id == word_id,
            WordDistractor.step == step,
            WordDistractor.validated.is_(True),
            WordDistractor.reported_ambiguous < active.drop_after_ambiguous_reports,
        )
        .order_by(WordDistractor.similarity.desc(), WordDistractor.option_text)
    )
    return tuple(
        distractors.Candidate(
            option_text=row.option_text,
            kind=row.kind,
            similarity=float(row.similarity or 0.0),
        )
        for row in result.scalars().all()
    )


async def load_answers(session: AsyncSession, session_id: uuid.UUID) -> list[WordGameAnswer]:
    """The append-only answer log of one match, in the order it happened."""
    result = await session.execute(
        select(WordGameAnswer)
        .where(WordGameAnswer.session_id == session_id)
        .order_by(WordGameAnswer.id)
    )
    return list(result.scalars().all())


def answer_records(rows: Iterable[WordGameAnswer]) -> list[selection.AnswerRecord]:
    """Project the ORM rows onto the pure records :mod:`selection` consumes.

    Only the two steps of §4.5 take part in a round: the optional ``pronounce``
    row appended by T6.5 is part of the audit trail, never of the queue or of the
    match statistics (it is a display-only, indicative score).
    """
    return [
        selection.AnswerRecord(
            word_id=row.word_id,
            step=row.step,
            is_correct=bool(row.is_correct),
            rt_ms=row.rt_ms,
            replays=int(row.replays or 0),
        )
        for row in rows
        if row.step in PLAYABLE_STEPS
    ]


def session_stats(rows: Iterable[WordGameAnswer]) -> SessionStats:
    """Aggregate one match: appearances, fully-correct appearances and the streak.

    ``words_seen`` counts **appearances** (a requeued word counts again) and
    ``words_correct`` counts the appearances whose two steps were right — which is
    what "conta as palavras totalmente certas" means for *contra o relógio*
    (§4.5).  The streak is the longest run of correct appearances.

    Only the two playable steps are measured: the optional ``pronounce`` row of
    T6.5 is part of the audit trail and its reaction time (if any) is not a game
    reaction time, so it never feeds the session statistics (§4.5, T6.5).
    """
    records = answer_records(rows)
    state = selection.MatchState.from_answers(records)
    streak = 0
    best = 0
    for appearance in state.appearances:
        if appearance.correct:
            streak += 1
            best = max(best, streak)
        else:
            streak = 0
    measurements = [record.rt_ms for record in records if record.rt_ms is not None]
    return SessionStats(
        words_seen=len(state.appearances),
        words_correct=sum(1 for appearance in state.appearances if appearance.correct),
        best_streak=best,
        median_rt_ms=_median_int(measurements),
    )


def _median_int(values: Iterable[int]) -> int | None:
    ordered = sorted(int(value) for value in values)
    if not ordered:
        return None
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return int(round((ordered[middle - 1] + ordered[middle]) / 2))


async def refresh_session_stats(
    session: AsyncSession,
    session_row: WordGameSession,
    *,
    rows: Sequence[WordGameAnswer] | None = None,
) -> SessionStats:
    """Recompute the aggregate columns of the session from the append-only log."""
    log = list(rows) if rows is not None else await load_answers(session, session_row.id)
    stats = session_stats(log)
    session_row.words_seen = stats.words_seen
    session_row.words_correct = stats.words_correct
    session_row.best_streak = max(int(session_row.best_streak or 0), stats.best_streak)
    session_row.median_rt_ms = stats.median_rt_ms
    await session.flush()
    return stats


async def load_session(
    session: AsyncSession, session_id: uuid.UUID | str, *, user_id: int | None = None
) -> WordGameSession:
    """One match by id; ``user_id`` enforces ownership (no existence leak)."""
    try:
        identifier = session_id if isinstance(session_id, uuid.UUID) else uuid.UUID(str(session_id))
    except (TypeError, ValueError) as error:
        raise GameError(f"{session_id!r} is not a session id") from error
    row = await session.get(WordGameSession, identifier)
    if row is None or (user_id is not None and row.user_id != user_id):
        raise GameError(f"word game session {identifier} not found")
    return row


async def introduced_today(
    session: AsyncSession, user_id: int, now: datetime | None = None
) -> int:
    """New words already played today (``game_new`` logs, UTC day, §4.5 level 3)."""
    instant = require_utc(now, field="daily budget instant") if now is not None else utcnow()
    start = instant.replace(hour=0, minute=0, second=0, microsecond=0)
    total = (
        await session.execute(
            select(func.count(func.distinct(WordReviewLog.word_id))).where(
                WordReviewLog.user_id == user_id,
                WordReviewLog.mode == "game_new",
                WordReviewLog.review_datetime_utc >= start,
            )
        )
    ).scalar_one()
    return int(total or 0)


# --------------------------------------------------------------------------- #
# Session lifecycle
# --------------------------------------------------------------------------- #
async def start_session(
    session: AsyncSession,
    user_id: int,
    mode: str,
    *,
    now: datetime | None = None,
    config: WordGameConfig | None = None,
) -> WordGameSession:
    """Create ``ep.word_game_sessions`` for ``endless`` or ``time_attack_{60,120}``."""
    active = config or selection.load_config()
    if mode not in active.modes:
        raise InvalidGameState(f"unknown mode {mode!r}; expected one of {list(active.modes)}")
    instant = require_utc(now, field="session start") if now is not None else utcnow()
    row = WordGameSession(user_id=user_id, mode=mode, started_at=instant)
    session.add(row)
    await session.flush()
    return row


@dataclass(frozen=True, slots=True)
class SessionEnded:
    """Result of ``POST /word-game/sessions/{id}/end``."""

    session_id: uuid.UUID
    ended_at: datetime
    already_ended: bool
    stats: SessionStats

    def public(self) -> dict[str, Any]:
        """JSON-friendly shape for the API."""
        return {
            "session_id": str(self.session_id),
            "ended_at": as_utc(self.ended_at).isoformat().replace("+00:00", "Z"),
            "already_ended": self.already_ended,
            "stats": self.stats.public(),
        }


async def end_session(
    session: AsyncSession,
    session_row: WordGameSession,
    *,
    now: datetime | None = None,
) -> SessionEnded:
    """Close the match and refresh its records (idempotent, like T3.3 sessions)."""
    instant = require_utc(now, field="session end") if now is not None else utcnow()
    already = session_row.ended_at is not None
    if not already:
        session_row.ended_at = instant
    stats = await refresh_session_stats(session, session_row)
    return SessionEnded(
        session_id=session_row.id,
        ended_at=as_utc(session_row.ended_at or instant),
        already_ended=already,
        stats=stats,
    )


# --------------------------------------------------------------------------- #
# Next word
# --------------------------------------------------------------------------- #
async def next_word(
    session: AsyncSession,
    session_row: WordGameSession,
    *,
    now: datetime | None = None,
    service: TTSService | None = None,
    allow_audio_generation: bool = True,
    config: WordGameConfig | None = None,
) -> WordRound | None:
    """The next appearance of the match, or ``None`` when the bank is exhausted.

    The queue comes from :func:`app.ext.words.selection.select_next`; a word whose
    option pool is broken is skipped (and logged) instead of blocking the match.
    """
    active = config or selection.load_config()
    instant = require_utc(now, field="selection instant") if now is not None else utcnow()
    words = await load_words(session, session_row.user_id)
    log = await load_answers(session, session_row.id)
    state = selection.MatchState.from_answers(answer_records(log))
    introduced = await introduced_today(session, session_row.user_id, instant)
    remaining = list(words)
    for _attempt in range(MAX_ROUND_ATTEMPTS):
        choice = selection.select_next(
            [selection.WordState.from_word(word) for word in remaining],
            state,
            config=active,
            now=instant,
            introduced_today=introduced,
            seed=str(session_row.id),
        )
        if choice is None:
            return None
        word = next((item for item in remaining if item.id == choice.word_id), None)
        if word is None:  # pragma: no cover - defensive, the selector only returns ids we gave it
            return None
        try:
            pools = {
                step: await load_pool(session, word.id, step, config=active)
                for step in PLAYABLE_STEPS
            }
            clips = await word_audio.ensure_word_audio(
                session,
                word,
                service=service,
                config=active,
                allow_generation=allow_audio_generation,
            )
            return build_round(
                word,
                pools,
                session_id=session_row.id,
                position=choice.position,
                attempt=await attempt_index(session, session_row.id, word.id),
                audio=clips,
                queue=choice.queue,
                config=active,
            )
        except RoundNotReadyError as error:
            logger.warning("skipping word %s: %s", word.id, error)
            remaining = [item for item in remaining if item.id != word.id]
    logger.error("could not assemble a round after %d attempts", MAX_ROUND_ATTEMPTS)
    return None


# --------------------------------------------------------------------------- #
# Answers
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class AnswerOutcome:
    """Everything ``POST /word-game/answers`` returns (§3.7)."""

    answer_id: int
    word_id: uuid.UUID
    step: str
    is_correct: bool
    chosen: str
    correct_option: str
    round_finished: bool
    next_step: str | None
    review: rating.WordReviewOutcome | None
    requeue_after: int | None
    word: Mapping[str, Any] | None
    stats: SessionStats

    def public(self) -> dict[str, Any]:
        """JSON-friendly shape: the key is revealed **after** the answer."""
        return {
            "answer_id": self.answer_id,
            "word_id": str(self.word_id),
            "step": self.step,
            "is_correct": self.is_correct,
            "chosen": self.chosen,
            "correct_option": self.correct_option,
            "round_finished": self.round_finished,
            "next_step": self.next_step,
            "requeue_after": self.requeue_after,
            "review": None if self.review is None else self.review.public(),
            "word": None if self.word is None else dict(self.word),
            "stats": self.stats.public(),
        }


async def answer_step(
    session: AsyncSession,
    session_row: WordGameSession,
    *,
    word: Word,
    step: str,
    chosen: str,
    rt_ms: int | None,
    replays: int = 0,
    voice: str | None = None,
    now: datetime | None = None,
    config: WordGameConfig | None = None,
) -> AnswerOutcome:
    """Check one step, append ``ep.word_game_answers`` and grade the appearance.

    A wrong answer — or the second step of a correct round — closes the appearance:
    the word is graded through the canonical rubric and logged in
    ``ep.word_review_logs`` (§3.7), and an error also schedules the requeue
    distance of §4.5 (3–5 other words).
    """
    active = config or selection.load_config()
    instant = require_utc(now, field="answer instant") if now is not None else utcnow()
    if step not in PLAYABLE_STEPS:
        raise InvalidGameState(
            f"step {step!r} is not playable; the pronunciation step is the T6.5 upgrade"
        )
    if session_row.ended_at is not None:
        raise InvalidGameState(f"session {session_row.id} is already closed")
    _check_measurements(rt_ms, replays)
    text = str(chosen or "").strip()
    if not text:
        raise InvalidGameState("the chosen option cannot be empty")
    if len(text) > MAX_CHOSEN_LENGTH:
        raise InvalidGameState(f"the chosen option is longer than {MAX_CHOSEN_LENGTH} characters")

    attempt = await attempt_index(session, session_row.id, word.id)
    pool = await load_pool(session, word.id, step, config=active)
    step_round = _build_step(
        word, step, list(pool), session_id=session_row.id, attempt=attempt, config=active
    )
    is_correct = check_answer(word, step, text)
    answer = WordGameAnswer(
        session_id=session_row.id,
        word_id=word.id,
        step=step,
        options_json=step_round.as_options_json(),
        chosen=text,
        is_correct=is_correct,
        rt_ms=rt_ms,
        replays=int(replays),
        voice=(voice or None),
        answered_at=instant,
    )
    session.add(answer)
    await session.flush()

    round_finished = (not is_correct) or step == STEP_TRANSLATE
    review: rating.WordReviewOutcome | None = None
    requeue_after: int | None = None
    next_step: str | None = None
    log = await load_answers(session, session_row.id)
    if round_finished:
        state = selection.MatchState.from_answers(answer_records(log))
        appearance = state.appearances[-1]
        review = await rating.apply_rating(
            session,
            word,
            rating.Facts.from_appearance(appearance),
            now=instant,
            session_id=session_row.id,
        )
        if not appearance.correct:
            requeue_after = selection.requeue_distance(
                active,
                word_id=word.id,
                appearance_index=appearance.index,
                seed=str(session_row.id),
            )
    else:
        next_step = STEP_TRANSLATE
    stats = await refresh_session_stats(session, session_row, rows=log)
    return AnswerOutcome(
        answer_id=int(answer.id),
        word_id=word.id,
        step=step,
        is_correct=is_correct,
        chosen=text,
        correct_option=step_round.correct_option,
        round_finished=round_finished,
        next_step=next_step,
        review=review,
        requeue_after=requeue_after,
        # The word is revealed once it is no longer a secret: a correct listen
        # answer still needs it for step 2 (word → translation), and a finished
        # round shows the full feedback card of §4.5.
        word=_word_card(word) if (round_finished or is_correct) else None,
        stats=stats,
    )


def _check_measurements(rt_ms: int | None, replays: int) -> None:
    if rt_ms is not None:
        if isinstance(rt_ms, bool) or not isinstance(rt_ms, int):
            raise InvalidGameState(f"rt_ms must be an integer, got {rt_ms!r}")
        if rt_ms < 0 or rt_ms > MAX_RT_MS:
            raise InvalidGameState(f"rt_ms must be between 0 and {MAX_RT_MS}, got {rt_ms}")
    if isinstance(replays, bool) or not isinstance(replays, int):
        raise InvalidGameState(f"replays must be an integer, got {replays!r}")
    if replays < 0 or replays > MAX_REPLAYS:
        raise InvalidGameState(f"replays must be between 0 and {MAX_REPLAYS}, got {replays}")


def _word_card(word: Word) -> dict[str, Any]:
    """The factual feedback of §4.5: IPA, translation, example — nothing else."""
    return {
        "term": word.term,
        "ipa": word.ipa,
        "pos": word.pos,
        "translation_main": word.translation_main,
        "translations_accepted": list(word.translations_accepted or []),
        "example_en": word.example_en,
        "example_pt": word.example_pt,
        "false_friend_note": word.false_friend_note,
    }


# --------------------------------------------------------------------------- #
# "Ambiguous option" report (§4.5, acceptance criterion)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class AmbiguityOutcome:
    """Result of one ``option ambígua`` report."""

    word_id: uuid.UUID
    step: str
    option_text: str
    reported_ambiguous: int
    removed: bool

    def public(self) -> dict[str, Any]:
        """JSON-friendly shape for the API."""
        return {
            "word_id": str(self.word_id),
            "step": self.step,
            "option_text": self.option_text,
            "reported_ambiguous": self.reported_ambiguous,
            "removed": self.removed,
        }


async def report_ambiguous(
    session: AsyncSession,
    *,
    word_id: uuid.UUID | str,
    step: str,
    option: str,
    config: WordGameConfig | None = None,
) -> AmbiguityOutcome:
    """Count an "ambiguous option" report and drop the distractor after two.

    The row is never deleted (§3.5 keeps the pools auditable): the second report
    flips ``validated`` to false, which is what takes it out of the game
    (``load_pool`` only reads validated rows below the report threshold).
    """
    active = config or selection.load_config()
    word = await load_word(session, word_id)
    if step not in PLAYABLE_STEPS:
        raise InvalidGameState(f"step {step!r} has no distractors")
    text = str(option or "").strip()
    if not text:
        raise InvalidGameState("the reported option cannot be empty")
    result = await session.execute(
        select(WordDistractor).where(
            WordDistractor.word_id == word.id,
            WordDistractor.step == step,
            WordDistractor.option_text == text,
        )
    )
    row = result.scalar_one_or_none()
    if row is None:
        raise GameError(f"word {word.id} has no {step} distractor {text!r}")
    row.reported_ambiguous = int(row.reported_ambiguous or 0) + 1
    removed = row.reported_ambiguous >= active.drop_after_ambiguous_reports
    if removed:
        row.validated = False
    await session.flush()
    logger.info(
        "ambiguous %s option of word %s reported %d time(s)%s",
        step,
        word.id,
        row.reported_ambiguous,
        " → removed" if removed else "",
    )
    return AmbiguityOutcome(
        word_id=word.id,
        step=step,
        option_text=text,
        reported_ambiguous=int(row.reported_ambiguous),
        removed=removed,
    )


__all__ = [
    "MAX_CHOSEN_LENGTH",
    "MAX_REPLAYS",
    "MAX_ROUND_ATTEMPTS",
    "MAX_RT_MS",
    "PLAYABLE_STEPS",
    "STEP_LISTEN",
    "STEP_TRANSLATE",
    "AmbiguityOutcome",
    "AnswerOutcome",
    "GameError",
    "InvalidGameState",
    "RoundNotReadyError",
    "SessionEnded",
    "SessionStats",
    "StepRound",
    "WordRound",
    "answer_key_of",
    "answer_records",
    "answer_step",
    "build_round",
    "check_answer",
    "end_session",
    "introduced_today",
    "load_answers",
    "load_pool",
    "load_session",
    "load_word",
    "load_words",
    "next_word",
    "refresh_session_stats",
    "report_ambiguous",
    "round_seed",
    "session_stats",
    "start_session",
]

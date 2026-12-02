"""Tests of the word game (ROADMAP §4.5, §7 T4.6).

Every test is offline: the TTS service is :func:`app.ext.tts.memory_service` (fake
providers + in-memory store) and the distractor pools are seeded rows, because the
generation and its validation belong to T3.6 (``test_words.py``).

What this file proves, in the order of the acceptance criteria:

* the queue of §4.5 (errors → due → new → free), the 3-item gap, the requeue
  distance and the < 100 ms per item budget on a seeded bank;
* the uniform distribution of the correct position over 1 000 seeded draws, and
  that the answer key never reaches the browser;
* the rubric of ``word_game_rubric.yaml`` at every boundary;
* the FSRS ``words`` preset writing one append-only log per appearance;
* the HVPT audio (≥ 4 voices, one drawn per appearance, cache-aware);
* the Ranking tiers, per-word accuracy and the personal records.
"""

from __future__ import annotations

import random
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select

from app.ext.db.models import (
    FsrsParameters,
    Word,
    WordDistractor,
    WordGameAnswer,
    WordReviewLog,
)
from app.ext.tts import memory_service, set_service
from app.ext.tts.providers import FakeTTSAdapter, TTSProviderError
from app.ext.words import audio as word_audio
from app.ext.words import game, ranking, rating, selection
from app.ext.words.distractors import Candidate
from app.ext.words.selection import QueueKind

USER = 7
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def iso(instant: datetime) -> str:
    return instant.astimezone(UTC).isoformat().replace("+00:00", "Z")


def fsrs_state(
    *,
    stability: float | None = 5.0,
    difficulty: float = 5.0,
    last_review: datetime | None = None,
    due: datetime | None = None,
    state: int = 2,
    card_id: int = 1,
) -> dict[str, Any]:
    """A ``fsrs_state_json`` document (the layout of ``app.ext.srs.cards``)."""
    return {
        "schema_version": 1,
        "card_id": card_id,
        "state": state,
        "step": None if state == 2 else 0,
        "stability": stability,
        "difficulty": difficulty,
        "due": iso(due or NOW),
        "last_review": None if last_review is None else iso(last_review),
    }


def word_state(
    index: int,
    *,
    played: bool = True,
    stability: float | None = 5.0,
    due_at: datetime | None = None,
    last_review: datetime | None = None,
    created_at: datetime | None = None,
) -> selection.WordState:
    """A ``WordState`` snapshot without touching the database."""
    word_id = uuid.UUID(int=index + 1)
    state = (
        fsrs_state(
            stability=stability,
            last_review=last_review or NOW - timedelta(days=1),
            due=due_at or NOW,
            card_id=index + 1,
        )
        if played
        else None
    )
    return selection.WordState(
        word_id=word_id,
        due_at=due_at,
        fsrs_state_json=state,
        created_at=created_at or NOW - timedelta(days=30),
    )


def record(word_id: uuid.UUID, step: str, correct: bool, rt_ms: int = 1200) -> selection.AnswerRecord:
    return selection.AnswerRecord(
        word_id=word_id, step=step, is_correct=correct, rt_ms=rt_ms, replays=0
    )


def right(word_id: uuid.UUID, rt_ms: int = 1200) -> list[selection.AnswerRecord]:
    """The two answers of a correct appearance."""
    return [
        record(word_id, "listen", True, rt_ms),
        record(word_id, "translate", True, rt_ms),
    ]


def wrong(word_id: uuid.UUID, rt_ms: int = 6000) -> list[selection.AnswerRecord]:
    """A failed appearance: the listen step was wrong and the round stopped."""
    return [record(word_id, "listen", False, rt_ms)]


def match_state(*appearances: list[selection.AnswerRecord]) -> selection.MatchState:
    flattened = [answer for appearance in appearances for answer in appearance]
    return selection.MatchState.from_answers(flattened)


def candidates(texts: list[str]) -> tuple[Candidate, ...]:
    return tuple(Candidate(text, "user_bank", 0.5) for text in texts)


def listen_pool(term: str, count: int = 8) -> tuple[Candidate, ...]:
    return candidates([f"{term}-l{index}" for index in range(1, count + 1)])


def translate_pool(translation: str, count: int = 8) -> tuple[Candidate, ...]:
    return candidates([f"{translation}-t{index}" for index in range(1, count + 1)])


def clips(count: int = 4) -> tuple[word_audio.AudioChoice, ...]:
    return tuple(
        word_audio.AudioChoice(
            voice=f"voice-{index}",
            accent=("us", "uk", "au", "in")[index % 4],
            speed=1.0,
            url=f"https://signed.test/word/{index}.mp3",
            key=f"words/1/voice-{index}/1.0.mp3",
        )
        for index in range(count)
    )


async def seed_word(
    session,
    term: str,
    translation: str,
    *,
    user_id: int = USER,
    status: str = "ready",
    ipa: str | None = "/ʃɪp/",
    example_en: str | None = "The ship left the harbour.",
    example_pt: str | None = "O navio deixou o porto.",
    stability: float | None = None,
    due_at: datetime | None = None,
    last_review: datetime | None = None,
    audio: bool = True,
    listen_count: int = 8,
    translate_count: int = 8,
    created_at: datetime | None = None,
) -> Word:
    """One playable word with validated pools (the shape the game consumes)."""
    word = Word(
        user_id=user_id,
        term=term,
        term_norm=term.strip().casefold(),
        pos="noun",
        ipa=ipa,
        translation_main=translation,
        translations_accepted=[],
        homophones=[],
        example_en=example_en,
        example_pt=example_pt,
        status=status,
        source="manual",
        audio_json=[choice.as_dict() for choice in clips()] if audio else None,
        created_at=created_at or NOW - timedelta(days=1),
    )
    if stability is not None:
        word.fsrs_state_json = fsrs_state(stability=stability, due=due_at, last_review=last_review)
        word.due_at = due_at
    session.add(word)
    await session.flush()
    for step, texts in (
        ("listen", listen_pool(word.term_norm, listen_count)),
        ("translate", translate_pool(translation, translate_count)),
    ):
        for candidate in texts:
            session.add(
                WordDistractor(
                    word_id=word.id,
                    step=step,
                    option_text=candidate.option_text,
                    kind=candidate.kind,
                    similarity=candidate.similarity,
                    validated=True,
                )
            )
    await session.flush()
    return word


@pytest.fixture
def tts() -> Any:
    """Fake TTS providers behind the in-memory store (no network, no cost)."""
    adapter = FakeTTSAdapter(name="elevenlabs")
    service = memory_service(adapters={"elevenlabs": adapter})
    set_service(service)
    yield adapter, service
    set_service(None)


# --------------------------------------------------------------------------- #
# Configuration (§3.6)
# --------------------------------------------------------------------------- #
def test_word_game_config_comes_from_the_canonical_yaml() -> None:
    config = selection.load_config()
    assert config.options_per_step == 4
    assert config.distractors_per_set == 3
    assert config.requeue_after_error == (3, 5)
    assert config.min_gap == 3
    assert config.new_words_per_day == 15
    assert config.mastered_check_rate == pytest.approx(0.05)
    assert config.hvpt_min_voices == 4
    assert config.slow_replay_speed == pytest.approx(0.75)
    assert config.learning_days == pytest.approx(3)
    assert config.mastered_days == pytest.approx(21)
    assert config.drop_after_ambiguous_reports == 2
    assert config.pronunciation_enabled is False
    assert config.modes == ("endless", "time_attack_60", "time_attack_120")


def _game_block() -> dict[str, Any]:
    """A deep copy of the canonical ``word_game`` block, safe to mutate."""
    import copy

    return copy.deepcopy(dict(selection.ext_config.flags()["word_game"]))


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda game: game.pop("distractors"), "distractors"),
        (lambda game: game.update(options_per_step=1), "options_per_step"),
        (lambda game: game.update(min_gap=-1), "min_gap"),
        (lambda game: game.update(slow_replay_speed=1.0), "slow_replay_speed"),
        (lambda game: game.update(mastered_check_rate=2.0), "mastered_check_rate"),
        (lambda game: game.update(requeue_after_error=[5, 3]), "requeue_after_error"),
        (lambda game: game.update(tiers_stability_days={"learning": 21, "mastered": 3}),
         "tiers_stability_days"),
        (lambda game: game["pronunciation"].update(enabled="yes"), "enabled"),
        (lambda game: game["distractors"].update(pool_size=1), "pool_size"),
    ],
)
def test_broken_config_fails_loudly(mutate: Any, message: str) -> None:
    game = _game_block()
    mutate(game)
    with pytest.raises(selection.WordGameConfigError) as error:
        selection.load_config(game)
    assert message in str(error.value)


# --------------------------------------------------------------------------- #
# The queue (§4.5)
# --------------------------------------------------------------------------- #
def test_queue_order_is_errors_then_due_then_new_then_free() -> None:
    config = selection.load_config()
    err = word_state(0, played=True, stability=1.0, due_at=NOW + timedelta(days=3))
    due = word_state(1, played=True, stability=2.0, due_at=NOW - timedelta(days=2))
    new = word_state(2, played=False)
    free = word_state(3, played=True, stability=8.0, due_at=NOW + timedelta(days=9))
    filler = [uuid.UUID(int=100 + index) for index in range(6)]

    history = [wrong(err.word_id)]
    history.extend(right(word_id) for word_id in filler)
    state = match_state(*history)
    assert state.position == 7

    # 1. the in-match error comes back first.
    chosen = selection.select_next(
        [err, due, new, free], state, config=config, now=NOW, seed="s1"
    )
    assert chosen is not None
    assert chosen.queue is QueueKind.ERROR
    assert chosen.word_id == err.word_id

    # 2. with the error resolved, the due word goes before the new one.
    resolved = match_state(*history, right(err.word_id))
    chosen = selection.select_next(
        [err, due, new, free], resolved, config=config, now=NOW, seed="s1"
    )
    assert chosen is not None
    assert chosen.queue is QueueKind.DUE
    assert chosen.word_id == due.word_id

    # 3. with nothing due, the new word enters (daily budget available).
    not_due = word_state(1, played=True, stability=2.0, due_at=NOW + timedelta(days=2))
    chosen = selection.select_next(
        [err, not_due, new, free], resolved, config=config, now=NOW, seed="s1"
    )
    assert chosen is not None
    assert chosen.queue is QueueKind.NEW
    assert chosen.word_id == new.word_id

    # 4. with the budget spent, free practice is the last level.
    chosen = selection.select_next(
        [err, not_due, free],
        resolved,
        config=config,
        now=NOW,
        introduced_today=config.new_words_per_day,
        seed="s1",
    )
    assert chosen is not None
    assert chosen.queue is QueueKind.FREE
    assert chosen.word_id in {not_due.word_id, free.word_id}


def test_due_words_are_ordered_by_lowest_retrievability() -> None:
    config = selection.load_config()
    strong = word_state(
        0, stability=40.0, due_at=NOW - timedelta(days=1), last_review=NOW - timedelta(days=30)
    )
    weak = word_state(
        1, stability=1.0, due_at=NOW - timedelta(days=1), last_review=NOW - timedelta(days=30)
    )
    middle = word_state(
        2, stability=6.0, due_at=NOW - timedelta(days=1), last_review=NOW - timedelta(days=30)
    )
    assert selection.retrievability(weak, NOW) < selection.retrievability(middle, NOW)
    assert selection.retrievability(middle, NOW) < selection.retrievability(strong, NOW)

    chosen = selection.select_next(
        [strong, weak, middle], match_state(), config=config, now=NOW, seed="r"
    )
    assert chosen is not None
    assert chosen.word_id == weak.word_id
    assert chosen.retrievability == pytest.approx(selection.retrievability(weak, NOW))


def test_new_words_respect_the_daily_budget() -> None:
    config = selection.load_config()
    new = word_state(0, played=False)
    played = word_state(1, due_at=NOW + timedelta(days=4))
    state = match_state()
    assert (
        selection.select_next([new, played], state, config=config, now=NOW, introduced_today=0)
        is not None
    )
    blocked = selection.select_next(
        [new], state, config=config, now=NOW, introduced_today=config.new_words_per_day
    )
    assert blocked is None


def test_a_word_never_repeats_within_three_items() -> None:
    config = selection.load_config()
    words = [word_state(index) for index in range(4)]
    first, second, third = words[0], words[1], words[2]
    state = match_state(right(first.word_id), right(second.word_id), right(third.word_id))

    # The last three appearances are blocked, so the fourth word is the only option.
    chosen = selection.select_next(words, state, config=config, now=NOW, seed="g")
    assert chosen is not None
    assert chosen.word_id == words[3].word_id

    # After exactly three other items the first word is allowed again.
    fourth = match_state(
        right(first.word_id), right(second.word_id), right(third.word_id),
        right(words[3].word_id),
    )
    chosen = selection.select_next(words, fourth, config=config, now=NOW, seed="g")
    assert chosen is not None
    assert chosen.word_id == first.word_id


def test_requeue_distance_is_between_three_and_five_and_stable() -> None:
    config = selection.load_config()
    err = word_state(0)
    state = match_state(wrong(err.word_id))
    requeues = state.pending_requeues(config, seed="stable")
    assert len(requeues) == 1
    distance = requeues[0].return_index - requeues[0].appearance_index - 1
    assert 3 <= distance <= 5
    assert state.pending_requeues(config, seed="stable") == requeues

    # The word is not available before its scheduled return…
    for position in range(1, requeues[0].return_index):
        history = [wrong(err.word_id)]
        history.extend(right(uuid.UUID(int=200 + index)) for index in range(position - 1))
        early = match_state(*history)
        assert early.position == position
        chosen = selection.select_next([err], early, config=config, now=NOW, seed="stable")
        assert chosen is None

    # …and is the first option exactly when it is due.
    history = [wrong(err.word_id)]
    history.extend(right(uuid.UUID(int=200 + index)) for index in range(requeues[0].return_index - 1))
    ready = match_state(*history)
    chosen = selection.select_next([err], ready, config=config, now=NOW, seed="stable")
    assert chosen is not None
    assert chosen.queue is QueueKind.ERROR


def test_a_resolved_requeue_is_not_scheduled_again() -> None:
    config = selection.load_config()
    err = word_state(0)
    history = [wrong(err.word_id)]
    history.extend(right(uuid.UUID(int=300 + index)) for index in range(5))
    history.append(right(err.word_id))
    state = match_state(*history)
    assert state.pending_requeues(config, seed="s") == ()


def test_free_practice_weights_the_weak_words_and_samples_the_mastered() -> None:
    config = selection.load_config()
    weak = word_state(
        0, stability=1.0, due_at=NOW + timedelta(days=2), last_review=NOW - timedelta(days=40)
    )
    mastered = word_state(
        1, stability=90.0, due_at=NOW + timedelta(days=60), last_review=NOW - timedelta(days=1)
    )
    assert weak.tier(config) == selection.TIER_LEARNING
    assert mastered.tier(config) == selection.TIER_MASTERED

    # `recent` is empty, so only the table above decides: the mastered word may
    # appear only through the 5 % check.
    state = match_state()
    picks = [
        selection.select_next([weak, mastered], state, config=config, now=NOW, seed=index)
        for index in range(1000)
    ]
    chosen_mastered = sum(1 for pick in picks if pick is not None and pick.word_id == mastered.word_id)
    assert 20 <= chosen_mastered <= 90, chosen_mastered
    assert sum(1 for pick in picks if pick is not None) == 1000


def test_selection_answers_in_less_than_a_hundred_milliseconds_per_item() -> None:
    config = selection.load_config()
    bank = [
        word_state(
            index,
            stability=1.0 + (index % 40),
            due_at=NOW - timedelta(days=1) if index % 2 else NOW + timedelta(days=index % 30 + 1),
            last_review=NOW - timedelta(days=1 + index % 20),
        )
        for index in range(800)
    ]
    state = match_state(*(right(word_id) for word_id in [word.word_id for word in bank[:50]]))
    samples: list[float] = []
    for seed in range(200):
        started = time.perf_counter()
        chosen = selection.select_next(bank, state, config=config, now=NOW, seed=seed)
        samples.append((time.perf_counter() - started) * 1000.0)
        assert chosen is not None
    samples.sort()
    mean = sum(samples) / len(samples)
    p95 = samples[int(len(samples) * 0.95)]
    assert samples[-1] < 100.0, f"slowest item took {samples[-1]:.2f} ms"
    assert mean < 100.0
    print(
        f"\nselector: {len(bank)} words, 200 draws — "
        f"mean {mean:.3f} ms, p95 {p95:.3f} ms, max {samples[-1]:.3f} ms"
    )


def test_an_empty_bank_selects_nothing() -> None:
    assert selection.select_next([], match_state(), now=NOW) is None


# --------------------------------------------------------------------------- #
# Round assembly (§4.5 steps 1 and 2)
# --------------------------------------------------------------------------- #
def test_the_correct_position_is_uniform_over_one_thousand_seeded_draws() -> None:
    session_id = uuid.uuid4()
    word = Word(
        user_id=USER,
        term="ship",
        term_norm="ship",
        translation_main="navio",
        translations_accepted=[],
        homophones=[],
        status="ready",
        source="manual",
    )
    word.id = uuid.uuid4()
    pools = {"listen": listen_pool("ship"), "translate": translate_pool("navio")}
    counts = [0, 0, 0, 0]
    draws = 1000
    for index in range(draws):
        round_ = game.build_round(
            word,
            pools,
            session_id=session_id,
            position=index,
            attempt=index,
            audio=clips(),
            config=selection.load_config(),
        )
        for step in round_.steps:
            assert step.options[step.correct_index] in {"ship", "navio"}
        counts[round_.step("listen").correct_index] += 1

    expected = draws / 4
    chi_square = sum((observed - expected) ** 2 / expected for observed in counts)
    assert chi_square < 16.27, f"chi-square {chi_square:.3f} rejects uniformity: {counts}"
    for observed in counts:
        assert abs(observed - expected) <= expected * 0.25, counts
    print(f"\ncorrect-position distribution over {draws} draws: {counts} (chi²={chi_square:.3f})")


def test_the_two_steps_do_not_share_a_shuffle() -> None:
    word = Word(
        user_id=USER,
        term="ship",
        term_norm="ship",
        translation_main="navio",
        translations_accepted=[],
        homophones=[],
        status="ready",
        source="manual",
    )
    word.id = uuid.uuid4()
    round_ = game.build_round(
        word,
        {"listen": listen_pool("ship"), "translate": translate_pool("navio")},
        session_id=uuid.uuid4(),
        position=0,
        audio=clips(),
    )
    listen, translate = round_.step("listen"), round_.step("translate")
    assert listen.seed != translate.seed
    assert len(listen.options) == 4
    assert len(translate.options) == 4
    assert len(set(listen.options)) == 4
    assert len(set(translate.options)) == 4


def test_the_answer_key_never_reaches_the_browser() -> None:
    word = Word(
        user_id=USER,
        term="ship",
        term_norm="ship",
        translation_main="navio",
        translations_accepted=[],
        homophones=[],
        status="ready",
        source="manual",
    )
    word.id = uuid.uuid4()
    round_ = game.build_round(
        word,
        {"listen": listen_pool("ship"), "translate": translate_pool("navio")},
        session_id=uuid.uuid4(),
        position=3,
        audio=clips(),
    )
    payload = round_.public()
    assert set(payload) == {
        "word_id",
        "position",
        "queue",
        "audio",
        "slow",
        "slow_speed",
        "steps",
        "pronunciation",
    }
    assert payload["word_id"] == str(word.id)
    assert payload["steps"][0].keys() == {"step", "options"}
    assert "correct_index" not in str(payload)
    assert "correct_option" not in str(payload)
    assert payload["pronunciation"] == {
        "enabled": False,
        "available_in": "T6.5",
        "affects_rating": False,
    }
    # The key exists on the server side only.
    assert round_.step("listen").correct_option == "ship"
    assert round_.step("translate").correct_option == "navio"


def test_a_word_without_audio_cannot_be_played() -> None:
    word = Word(
        user_id=USER,
        term="ship",
        term_norm="ship",
        translation_main="navio",
        translations_accepted=[],
        homophones=[],
        status="ready",
        source="manual",
    )
    word.id = uuid.uuid4()
    with pytest.raises(word_audio.WordAudioNotReady):
        game.build_round(
            word,
            {"listen": listen_pool("ship"), "translate": translate_pool("navio")},
            session_id=uuid.uuid4(),
            position=0,
        )


def test_a_word_without_a_valid_pool_is_not_played() -> None:
    word = Word(
        user_id=USER,
        term="ship",
        term_norm="ship",
        translation_main="navio",
        translations_accepted=[],
        homophones=[],
        status="ready",
        source="manual",
    )
    word.id = uuid.uuid4()
    with pytest.raises(game.RoundNotReadyError):
        game.build_round(
            word,
            {"listen": listen_pool("ship", count=2), "translate": translate_pool("navio")},
            session_id=uuid.uuid4(),
            position=0,
            audio=clips(),
        )


# --------------------------------------------------------------------------- #
# Answer checking and the append-only log
# --------------------------------------------------------------------------- #
async def test_listen_then_translate_flow(session) -> None:
    word = await seed_word(session, "ship", "navio")
    session_row = await game.start_session(session, USER, "endless", now=NOW)

    first = await game.answer_step(
        session, session_row, word=word, step="listen", chosen="ship", rt_ms=900, now=NOW
    )
    assert first.is_correct is True
    assert first.round_finished is False
    assert first.next_step == "translate"
    assert first.review is None
    assert first.correct_option == "ship"
    # The word is revealed once it stopped being a secret: step 2 needs it.
    assert first.word is not None
    assert first.word["term"] == "ship"

    second = await game.answer_step(
        session,
        session_row,
        word=word,
        step="translate",
        chosen="navio",
        rt_ms=900,
        now=NOW + timedelta(seconds=2),
    )
    assert second.is_correct is True
    assert second.round_finished is True
    assert second.next_step is None
    assert second.review is not None
    assert second.review.entry == "easy"  # 0.9 s and 0.9 s, no replay
    assert second.review.mode == "game_new"
    assert second.review.was_new is True
    assert second.word is not None
    assert second.word["ipa"] == "/ʃɪp/"
    assert second.stats.words_seen == 1
    assert second.stats.words_correct == 1
    assert second.stats.best_streak == 1

    rows = (await session.execute(select(WordGameAnswer))).scalars().all()
    assert [row.step for row in rows] == ["listen", "translate"]
    assert all(row.options_json["correct_index"] in range(4) for row in rows)
    assert all(row.options_json["seed"] == game.round_seed(session_row.id, word.id, row.step, 0)
               for row in rows)

    logs = (await session.execute(select(WordReviewLog))).scalars().all()
    assert len(logs) == 1
    assert logs[0].rating == 4
    assert logs[0].review_datetime_utc.replace(tzinfo=UTC) == NOW + timedelta(seconds=2)
    assert word.fsrs_state_json is not None
    assert word.due_at is not None


async def test_a_wrong_answer_ends_the_round_and_requeues_the_word(session) -> None:
    word = await seed_word(session, "ship", "navio")
    session_row = await game.start_session(session, USER, "endless", now=NOW)

    outcome = await game.answer_step(
        session, session_row, word=word, step="listen", chosen="ship-l1", rt_ms=6000, now=NOW
    )
    assert outcome.is_correct is False
    assert outcome.round_finished is True
    assert outcome.review is not None
    assert outcome.review.entry == "again"
    assert outcome.review.rating == 1
    assert outcome.requeue_after is not None
    assert 3 <= outcome.requeue_after <= 5
    assert outcome.correct_option == "ship"
    assert outcome.word is not None
    assert outcome.word["translation_main"] == "navio"
    assert outcome.stats.words_correct == 0


async def test_the_requeued_appearance_gets_a_new_shuffle(session) -> None:
    word = await seed_word(session, "ship", "navio")
    session_row = await game.start_session(session, USER, "endless", now=NOW)
    await game.answer_step(
        session, session_row, word=word, step="listen", chosen="ship-l1", rt_ms=3000, now=NOW
    )
    await game.answer_step(
        session,
        session_row,
        word=word,
        step="listen",
        chosen="ship",
        rt_ms=1200,
        now=NOW + timedelta(minutes=2),
    )
    rows = (
        (await session.execute(select(WordGameAnswer).order_by(WordGameAnswer.id)))
        .scalars()
        .all()
    )
    assert len(rows) == 2
    assert rows[0].options_json["seed"] != rows[1].options_json["seed"]
    assert await game.attempt_index(session, session_row.id, word.id) == 1


async def test_pronounce_is_not_implemented(session) -> None:
    word = await seed_word(session, "ship", "navio")
    session_row = await game.start_session(session, USER, "endless", now=NOW)
    with pytest.raises(game.InvalidGameState):
        await game.answer_step(
            session, session_row, word=word, step="pronounce", chosen="ship", rt_ms=1000
        )


async def test_measurements_are_validated(session) -> None:
    word = await seed_word(session, "ship", "navio")
    session_row = await game.start_session(session, USER, "endless", now=NOW)
    with pytest.raises(game.InvalidGameState):
        await game.answer_step(
            session, session_row, word=word, step="listen", chosen="ship", rt_ms=-1
        )
    with pytest.raises(game.InvalidGameState):
        await game.answer_step(
            session, session_row, word=word, step="listen", chosen="ship", rt_ms=1, replays=-1
        )
    with pytest.raises(game.InvalidGameState):
        await game.answer_step(
            session, session_row, word=word, step="listen", chosen="   ", rt_ms=1
        )


async def test_an_ambiguous_option_leaves_the_pool_after_two_reports(session) -> None:
    word = await seed_word(session, "ship", "navio")
    first = await game.report_ambiguous(
        session, word_id=word.id, step="listen", option="ship-l1"
    )
    assert first.reported_ambiguous == 1
    assert first.removed is False
    assert len(await game.load_pool(session, word.id, "listen")) == 8

    second = await game.report_ambiguous(
        session, word_id=word.id, step="listen", option="ship-l1"
    )
    assert second.reported_ambiguous == 2
    assert second.removed is True
    pool = await game.load_pool(session, word.id, "listen")
    assert len(pool) == 7
    assert "ship-l1" not in {candidate.option_text for candidate in pool}

    with pytest.raises(game.GameError):
        await game.report_ambiguous(session, word_id=word.id, step="listen", option="nope")


async def test_session_lifecycle_and_stats(session) -> None:
    word = await seed_word(session, "ship", "navio")
    session_row = await game.start_session(session, USER, "time_attack_60", now=NOW)
    with pytest.raises(game.InvalidGameState):
        await game.start_session(session, USER, "marathon", now=NOW)

    await game.answer_step(
        session, session_row, word=word, step="listen", chosen="ship", rt_ms=1000, now=NOW
    )
    await game.answer_step(
        session,
        session_row,
        word=word,
        step="translate",
        chosen="navio",
        rt_ms=3000,
        now=NOW + timedelta(seconds=1),
    )
    ended = await game.end_session(session, session_row, now=NOW + timedelta(minutes=1))
    assert ended.already_ended is False
    assert ended.stats.words_seen == 1
    assert ended.stats.words_correct == 1
    assert ended.stats.median_rt_ms == 2000
    assert session_row.best_streak == 1

    again = await game.end_session(session, session_row, now=NOW + timedelta(minutes=2))
    assert again.already_ended is True
    assert again.ended_at == ended.ended_at


async def test_answers_cannot_land_in_a_closed_session(session) -> None:
    word = await seed_word(session, "ship", "navio")
    session_row = await game.start_session(session, USER, "endless", now=NOW)
    await game.end_session(session, session_row, now=NOW + timedelta(minutes=1))
    with pytest.raises(game.InvalidGameState):
        await game.answer_step(
            session, session_row, word=word, step="listen", chosen="ship", rt_ms=1000
        )


async def test_next_word_plays_the_queue_and_skips_a_broken_pool(session, tts) -> None:
    _adapter, service = tts
    # `shed` is older (so the queue level of new words reaches it first) but its
    # listen pool is too small to build a round: it must be skipped, not block.
    await seed_word(session, "shed", "galpão", listen_count=2, created_at=NOW - timedelta(days=3))
    word = await seed_word(session, "ship", "navio", created_at=NOW - timedelta(days=1))
    session_row = await game.start_session(session, USER, "endless", now=NOW)

    round_ = await game.next_word(session, session_row, now=NOW, service=service)
    assert round_ is not None
    assert round_.word_id == word.id
    assert round_.queue is QueueKind.NEW
    assert round_.voice.speed == 1.0
    payload = round_.public()
    assert payload["steps"][0]["options"] == list(round_.step("listen").options)

    # Answer the round: the word is played now, so the 3-item gap keeps it out of
    # the queue and the only other candidate (`shed`) has no playable round.
    await game.answer_step(
        session, session_row, word=word, step="listen", chosen="ship", rt_ms=1000, now=NOW
    )
    await game.answer_step(
        session,
        session_row,
        word=word,
        step="translate",
        chosen="navio",
        rt_ms=1000,
        now=NOW + timedelta(seconds=1),
    )
    blocked = await game.next_word(
        session, session_row, now=NOW + timedelta(minutes=2), service=service
    )
    assert blocked is None


async def test_a_broken_pool_alone_does_not_crash_the_match(session, tts) -> None:
    _adapter, service = tts
    await seed_word(session, "shed", "galpão", listen_count=2)
    session_row = await game.start_session(session, USER, "endless", now=NOW)
    assert await game.next_word(session, session_row, now=NOW, service=service) is None
    assert await game.next_word(session, session_row, now=NOW, service=service) is None


async def test_next_word_returns_none_on_an_empty_bank(session, tts) -> None:
    _adapter, service = tts
    session_row = await game.start_session(session, USER, "endless", now=NOW)
    assert await game.next_word(session, session_row, now=NOW, service=service) is None


# --------------------------------------------------------------------------- #
# The rubric (§3.6 word_game_rubric.yaml)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "facts, entry",
    [
        # again — either step wrong.
        (rating.Facts(listen_correct=False, translate_correct=False), "again"),
        (rating.Facts(listen_correct=True, translate_correct=False), "again"),
        # hard — a replay, or a slow step.
        (rating.Facts(True, True, replays=2, listen_rt=1.0, translate_rt=1.0), "hard"),
        (rating.Facts(True, True, replays=0, listen_rt=4.001, translate_rt=1.0), "hard"),
        (rating.Facts(True, True, replays=0, listen_rt=1.0, translate_rt=5.001), "hard"),
        # …but not *exactly* at the threshold (`gt`, not `gte`).
        (rating.Facts(True, True, replays=0, listen_rt=4.0, translate_rt=1.0), "good"),
        (rating.Facts(True, True, replays=0, listen_rt=1.0, translate_rt=5.0), "good"),
        # easy — both boundaries included (`lte`).
        (rating.Facts(True, True, replays=0, listen_rt=1.5, translate_rt=2.0), "easy"),
        (rating.Facts(True, True, replays=0, listen_rt=0.0, translate_rt=0.0), "easy"),
        # one millisecond over the easy boundary falls to good.
        (rating.Facts(True, True, replays=0, listen_rt=1.501, translate_rt=2.0), "good"),
        (rating.Facts(True, True, replays=0, listen_rt=1.5, translate_rt=2.001), "good"),
        (rating.Facts(True, True, replays=1, listen_rt=1.0, translate_rt=1.0), "good"),
        # an unmeasured step cannot satisfy `easy`.
        (rating.Facts(True, True, replays=0, listen_rt=None, translate_rt=2.0), "good"),
        # hard wins over easy because of the precedence order.
        (rating.Facts(True, True, replays=2, listen_rt=1.0, translate_rt=1.0), "hard"),
    ],
)
def test_rubric_boundaries(facts: rating.Facts, entry: str) -> None:
    assert rating.evaluate_rubric(rating.load_rubric(), facts) == entry
    assert int(rating.rating_for(facts)) == {"again": 1, "hard": 2, "good": 3, "easy": 4}[entry]


def test_rubric_reads_its_thresholds_from_the_canonical_file() -> None:
    rubric = rating.load_rubric()
    assert rubric["precedence"] == ["again", "hard", "easy", "good"]
    assert rubric["default"] == "good"
    assert rubric["hard"]["any_of"]["replays_gte"] == 2
    assert rubric["hard"]["any_of"]["listen_rt_gt"] == pytest.approx(4.0)
    assert rubric["hard"]["any_of"]["translate_rt_gt"] == pytest.approx(5.0)
    assert rubric["easy"]["all_of"]["listen_rt_lte"] == pytest.approx(1.5)
    assert rubric["easy"]["all_of"]["translate_rt_lte"] == pytest.approx(2.0)
    assert rubric["pronunciation_step"]["affects_rating"] is False


def test_a_stricter_rubric_changes_the_grade() -> None:
    custom = {
        "precedence": ["hard", "good"],
        "default": "good",
        "hard": {"any_of": {"listen_rt_gt": 1.0}},
        "good": {"all_of": {"listen_correct": True}},
    }
    facts = rating.Facts(True, True, replays=0, listen_rt=2.0, translate_rt=1.0)
    assert rating.evaluate_rubric(custom, facts) == "hard"
    assert rating.evaluate_rubric(rating.load_rubric(), facts) == "good"


def test_the_default_grade_is_used_when_nothing_matches() -> None:
    custom = {
        "precedence": ["easy"],
        "default": "good",
        "easy": {"all_of": {"listen_rt_lte": 0.1}},
    }
    assert rating.evaluate_rubric(custom, rating.Facts(True, True, listen_rt=9.0)) == "good"


@pytest.mark.parametrize(
    "rubric",
    [
        {},
        {"precedence": ["again"], "default": "good"},
        {"precedence": ["nope"], "default": "good", "nope": {}},
        {"precedence": ["good"], "default": "nope", "good": {}},
    ],
)
def test_a_malformed_rubric_is_rejected(rubric: dict[str, Any]) -> None:
    with pytest.raises(rating.RubricError):
        rating.load_rubric(rubric)


def test_an_unknown_condition_is_rejected() -> None:
    rubric = {
        "precedence": ["good"],
        "default": "good",
        "good": {"all_of": {"pitch_lt": 1.0}},
    }
    with pytest.raises(rating.RubricError):
        rating.evaluate_rubric(rubric, rating.Facts(True, True, listen_rt=0.5))


# --------------------------------------------------------------------------- #
# FSRS preset 'words' → the append-only log
# --------------------------------------------------------------------------- #
async def test_rating_uses_the_words_preset_and_appends_one_log(
    session, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    async def fake_parameters(session_, user_id, *, preset="spoken"):
        seen["preset"] = preset
        seen["user_id"] = user_id
        return None

    monkeypatch.setattr(rating, "load_active_parameters", fake_parameters)
    word = await seed_word(session, "ship", "navio")
    outcome = await rating.apply_rating(
        session,
        word,
        rating.Facts(True, True, listen_rt=1.0, translate_rt=1.0),
        now=NOW,
        session_id=None,
    )
    assert seen == {"preset": "words", "user_id": USER}
    assert outcome.entry == "easy"
    assert outcome.mode == "game_new"
    assert outcome.was_new is True
    logs = (await session.execute(select(WordReviewLog))).scalars().all()
    assert len(logs) == 1
    assert logs[0].word_id == word.id
    assert logs[0].user_id == USER
    assert logs[0].rating == 4
    assert logs[0].review_datetime_utc.replace(tzinfo=UTC) == NOW


async def test_the_second_appearance_is_not_new(session) -> None:
    word = await seed_word(session, "ship", "navio")
    await rating.apply_rating(session, word, rating.Facts(True, True, 0, 1.0, 1.0), now=NOW)
    later = NOW + timedelta(days=10)
    outcome = await rating.apply_rating(
        session, word, rating.Facts(True, True, 0, 1.0, 1.0), now=later
    )
    assert outcome.was_new is False
    assert outcome.mode == "game_due"  # its due date has passed
    assert outcome.state in {"learning", "review", "relearning"}
    logs = (await session.execute(select(WordReviewLog).order_by(WordReviewLog.id))).scalars().all()
    assert [log.mode for log in logs] == ["game_new", "game_due"]


async def test_the_active_words_weights_are_used(session) -> None:
    words_params = [0.4, 1.2, 3.0, 8.0, 6.0, 1.5, 0.8, 0.05, 1.2, 0.6, 1.4, 1.9, 0.05,
                    0.35, 1.6, 0.25, 2.8, 0.6, 0.9, 0.15, 0.15]
    session.add(
        FsrsParameters(
            user_id=USER,
            preset="words",
            params=words_params,
            n_reviews=600,
            is_active=True,
        )
    )
    await session.flush()
    word = await seed_word(session, "ship", "navio")
    outcome = await rating.apply_rating(
        session, word, rating.Facts(True, True, 0, 1.0, 1.0), now=NOW
    )
    assert outcome.entry == "easy"
    assert outcome.stability is not None and outcome.stability > 0
    assert word.fsrs_state_json is not None


async def test_review_mode_follows_the_state(session) -> None:
    word = await seed_word(session, "ship", "navio")
    assert rating.review_mode_for(word, was_new=True, now=NOW) == "game_new"
    word.fsrs_state_json = fsrs_state(due=NOW - timedelta(days=1))
    word.due_at = NOW - timedelta(days=1)
    assert rating.review_mode_for(word, was_new=False, now=NOW) == "game_due"
    word.due_at = NOW + timedelta(days=3)
    assert rating.review_mode_for(word, was_new=False, now=NOW) == "game_free"


# --------------------------------------------------------------------------- #
# HVPT audio (T3.4 service)
# --------------------------------------------------------------------------- #
async def test_audio_has_four_voices_and_a_drawn_voice_per_appearance(session, tts) -> None:
    adapter, service = tts
    word = await seed_word(session, "ship", "navio", audio=False)
    choices = await word_audio.generate_word_audio(session, word, service=service)
    voices = word_audio.native_voices(choices)
    assert len(voices) == 4
    assert {choice.accent for choice in voices} == {"us", "uk", "au", "in"}
    assert len(adapter.calls) == 8  # 4 voices x 2 speeds
    assert word.audio_json is not None
    assert len(word.audio_json) == 8
    assert word_audio.slow_choice(choices) is not None
    assert word_audio.slow_choice(choices).speed == pytest.approx(0.75)

    drawn = {
        word_audio.voice_for_appearance(choices, seed=index, word_id=word.id).voice
        for index in range(40)
    }
    assert len(drawn) > 1, "the voice must be drawn again on every appearance"
    assert word_audio.voice_for_appearance(choices, seed=3, word_id=word.id) == (
        word_audio.voice_for_appearance(choices, seed=3, word_id=word.id)
    )


async def test_audio_is_cache_aware(session, tts) -> None:
    adapter, service = tts
    word = await seed_word(session, "ship", "navio", audio=False)
    first = await word_audio.ensure_word_audio(session, word, service=service)
    calls = len(adapter.calls)
    assert calls == 8
    second = await word_audio.ensure_word_audio(session, word, service=service)
    assert len(adapter.calls) == calls, "a cache hit must not reach the provider"
    assert [choice.url for choice in second] == [choice.url for choice in first]

    blank = await seed_word(session, "sheep", "ovelha", audio=False)
    with pytest.raises(word_audio.WordAudioNotReady):
        await word_audio.ensure_word_audio(
            session, blank, service=service, allow_generation=False
        )


async def test_a_failing_provider_raises_a_word_audio_error(session, tts) -> None:
    adapter, service = tts
    word = await seed_word(session, "ship", "navio", audio=False)
    adapter.queue_failure(TTSProviderError("elevenlabs", "provider down"))
    with pytest.raises(word_audio.WordAudioError):
        await word_audio.generate_word_audio(session, word, service=service)


def test_the_audio_worker_is_registered() -> None:
    from app.ext.workers.__main__ import GROUPS

    assert GROUPS["words_audio"] == (
        ("word.enriched",),
        "app.ext.words.audio:handle_word_enriched",
    )


async def test_the_audio_worker_ignores_an_empty_payload() -> None:
    from app.ext.events import Envelope

    await word_audio.handle_word_enriched(
        Envelope(id="1", event="word.enriched", key="k", payload={})
    )


# --------------------------------------------------------------------------- #
# Ranking (§4.5)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "stability, tier",
    [
        (None, selection.TIER_NEW),
        (0.0, selection.TIER_LEARNING),
        (2.999, selection.TIER_LEARNING),
        (3.0, selection.TIER_CONSOLIDATING),
        (20.999, selection.TIER_CONSOLIDATING),
        (21.0, selection.TIER_MASTERED),
        (400.0, selection.TIER_MASTERED),
    ],
)
def test_ranking_tiers_at_every_boundary(stability: float | None, tier: str) -> None:
    assert ranking.tier_for(stability) == tier


def test_tier_of_a_word_that_was_never_played_is_new() -> None:
    assert word_state(0, played=False).tier(selection.load_config()) == selection.TIER_NEW


async def test_ranking_orders_by_mastery_and_counts_the_tiers(session) -> None:
    mastered = await seed_word(
        session, "ship", "navio", stability=90.0, due_at=NOW + timedelta(days=60),
        last_review=NOW - timedelta(days=1),
    )
    consolidating = await seed_word(
        session, "sheep", "ovelha", stability=8.0, due_at=NOW + timedelta(days=5),
        last_review=NOW - timedelta(days=3),
    )
    learning = await seed_word(
        session, "shed", "galpão", stability=1.0, due_at=NOW + timedelta(days=1),
        last_review=NOW - timedelta(days=1),
    )
    fresh = await seed_word(session, "shin", "canela")

    report = await ranking.build_ranking(session, USER, now=NOW)
    assert [item.word_id for item in report.items] == [
        mastered.id,
        consolidating.id,
        learning.id,
        fresh.id,
    ]
    assert report.counts == {"mastered": 1, "consolidating": 1, "learning": 1, "new": 1}
    assert report.items[0].tier == "mastered"
    assert report.items[0].stability_days == pytest.approx(90.0)
    assert report.items[-1].tier == "new"
    assert report.items[-1].stability_days is None


async def test_ranking_accuracy_over_the_last_ten_appearances(session) -> None:
    word = await seed_word(session, "ship", "navio", stability=5.0, due_at=NOW)
    # 12 appearances; the last 10 (indices 2..11) hold 7 right and 3 wrong.
    ratings = [1, 1, 1, 3, 3, 1, 3, 3, 3, 1, 3, 3]
    for index, value in enumerate(ratings):
        session.add(
            WordReviewLog(
                word_id=word.id,
                user_id=USER,
                rating=value,
                mode="game_due",
                review_datetime_utc=NOW - timedelta(days=30 - index),
            )
        )
    await session.flush()
    report = await ranking.build_ranking(session, USER, now=NOW)
    item = next(entry for entry in report.items if entry.word_id == word.id)
    assert item.appearances == ranking.ACCURACY_WINDOW
    assert item.accuracy == pytest.approx(0.7)
    assert report.needs_attention == ()


async def test_ranking_flags_the_words_that_need_attention(session) -> None:
    word = await seed_word(session, "ship", "navio", stability=2.0, due_at=NOW)
    for _ in range(4):
        session.add(
            WordReviewLog(
                word_id=word.id,
                user_id=USER,
                rating=1,
                mode="game_due",
                review_datetime_utc=NOW - timedelta(days=1),
            )
        )
    await session.flush()
    report = await ranking.build_ranking(session, USER, now=NOW)
    assert report.needs_attention == (word.id,)


async def test_ranking_records_words_per_minute_and_median(session) -> None:
    word = await seed_word(session, "ship", "navio")
    session_row = await game.start_session(session, USER, "endless", now=NOW)
    session_row.words_seen = 4
    session_row.words_correct = 3
    session_row.best_streak = 2
    session_row.ended_at = NOW + timedelta(minutes=2)
    await session.flush()
    for index, rt in enumerate((1000, 2000, 3000)):
        session.add(
            WordGameAnswer(
                session_id=session_row.id,
                word_id=word.id,
                step="listen",
                chosen="ship",
                is_correct=True,
                rt_ms=rt,
                replays=0,
                answered_at=NOW + timedelta(seconds=index),
            )
        )
    await session.flush()

    report = await ranking.build_ranking(session, USER, now=NOW)
    assert report.records.sessions == 1
    assert report.records.words_correct == 3
    assert report.records.minutes_played == pytest.approx(2.0)
    assert report.records.words_per_minute == pytest.approx(1.5)
    assert report.records.best_streak == 2
    assert report.records.median_rt_ms == 2000


async def test_ranking_counts_the_audio_voices(session, tts) -> None:
    _adapter, service = tts
    word = await seed_word(session, "ship", "navio", audio=False)
    await word_audio.generate_word_audio(session, word, service=service)
    report = await ranking.build_ranking(session, USER, now=NOW)
    item = next(entry for entry in report.items if entry.word_id == word.id)
    assert item.audio_voices == 4


async def test_ranking_payload_is_json_ready(session) -> None:
    word = await seed_word(session, "ship", "navio", stability=5.0, due_at=NOW)
    report = await ranking.build_ranking(session, USER, now=NOW)
    payload = report.public()
    assert payload["items"][0]["word_id"] == str(word.id)
    assert payload["generated_at"].endswith("Z")
    assert set(payload) == {"items", "counts", "records", "needs_attention", "generated_at"}


def test_accuracy_helper() -> None:
    assert ranking.accuracy_of([]) is None
    assert ranking.accuracy_of([3, 4]) == 1.0
    assert ranking.accuracy_of([1, 1]) == 0.0
    assert ranking.accuracy_of([1, 3, 4, 4]) == pytest.approx(0.75)


def test_median_helper() -> None:
    assert ranking.median([]) is None
    assert ranking.median([5]) == 5
    assert ranking.median([1, 2, 3, 4]) == pytest.approx(2.5)


async def test_selection_is_deterministic_for_a_seeded_bank() -> None:
    """A fixed bank and seed must replay the same match (a recorded generator)."""
    config = selection.load_config()
    words = [word_state(index) for index in range(12)]
    picks: list[list[int]] = []
    for _run in range(2):
        history: list[list[selection.AnswerRecord]] = []
        run: list[int] = []
        for _item in range(20):
            state = match_state(*history)
            chosen = selection.select_next(
                words, state, config=config, now=NOW, seed="replay", rng=random.Random(len(run))
            )
            assert chosen is not None
            run.append(word_state_index(chosen.word_id))
            history.append(right(chosen.word_id))
        picks.append(run)
    assert picks[0] == picks[1]


def word_state_index(word_id: uuid.UUID) -> int:
    return word_id.int - 1


# --------------------------------------------------------------------------- #
# HTTP contract (§3.7)
# --------------------------------------------------------------------------- #
def _api_app(*, authenticated: bool = True) -> Any:
    from fastapi import FastAPI

    from app.ext.api import PUBLIC_PREFIX, build_router
    from app.ext.api.deps import CurrentUser, current_user

    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("word_game",)))
    if authenticated:
        application.dependency_overrides[current_user] = lambda: CurrentUser(id=USER)
    return application


def _client(application: Any) -> Any:
    import httpx

    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application), base_url="http://test"
    )


@pytest.fixture
def api_session(session, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Point the router at the test session (the app owns the transaction)."""
    from contextlib import asynccontextmanager

    from app.ext.api import word_game as api

    @asynccontextmanager
    async def scope() -> Any:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        await session.commit()

    monkeypatch.setattr(api, "session_scope", scope)
    return session


async def test_http_requires_the_bearer_token(api_session) -> None:
    async with _client(_api_app(authenticated=False)) as client:
        response = await client.post(
            "/api/ext/word-game/sessions", json={"mode": "endless"}
        )
    assert response.status_code == 401


async def test_http_rejects_an_unverifiable_jwt(api_session) -> None:
    async with _client(_api_app(authenticated=False)) as client:
        response = await client.post(
            "/api/ext/word-game/sessions",
            json={"mode": "endless"},
            headers={"Authorization": "Bearer token"},
        )
    assert response.status_code == 401


async def test_http_rejects_an_unknown_mode(api_session) -> None:
    async with _client(_api_app()) as client:
        response = await client.post(
            "/api/ext/word-game/sessions", json={"mode": "marathon"}
        )
    assert response.status_code == 422


async def test_http_round_never_carries_the_answer_key(api_session, tts) -> None:
    await seed_word(api_session, "ship", "navio")
    async with _client(_api_app()) as client:
        start = await client.post("/api/ext/word-game/sessions", json={"mode": "endless"})
        assert start.status_code == 201
        session_id = start.json()["session_id"]

        nxt = await client.get(f"/api/ext/word-game/next?session_id={session_id}")
        assert nxt.status_code == 200
        body = nxt.json()["word"]
        assert set(body) == {
            "word_id",
            "position",
            "queue",
            "audio",
            "slow",
            "slow_speed",
            "steps",
            "pronunciation",
        }
        assert set(body["steps"][0]) == {"step", "options"}
        assert "correct_index" not in nxt.text
        assert "correct_option" not in nxt.text

        answer = await client.post(
            "/api/ext/word-game/answers",
            json={
                "session_id": session_id,
                "word_id": body["word_id"],
                "step": "listen",
                "chosen": "ship",
                "rt_ms": 900,
                "replays": 0,
                "voice": body["audio"]["voice"],
            },
        )
        assert answer.status_code == 200
        payload = answer.json()
        assert payload["is_correct"] is True
        assert payload["correct_option"] == "ship"
        assert payload["round_finished"] is False
        assert payload["next_step"] == "translate"
        assert payload["word"]["term"] == "ship"

        closing = await client.post(
            "/api/ext/word-game/answers",
            json={
                "session_id": session_id,
                "word_id": body["word_id"],
                "step": "translate",
                "chosen": "navio",
                "rt_ms": 1000,
                "replays": 0,
            },
        )
        assert closing.status_code == 200
        assert closing.json()["review"]["mode"] == "game_new"

        ended = await client.post(f"/api/ext/word-game/sessions/{session_id}/end")
        assert ended.status_code == 200
        assert ended.json()["already_ended"] is False
        again = await client.post(f"/api/ext/word-game/sessions/{session_id}/end")
        assert again.json()["already_ended"] is True


async def test_http_ranking_and_ambiguous_report(api_session, tts) -> None:
    word = await seed_word(api_session, "ship", "navio")
    async with _client(_api_app()) as client:
        ranking_response = await client.get("/api/ext/words/ranking")
        assert ranking_response.status_code == 200
        payload = ranking_response.json()
        assert payload["counts"] == {
            "mastered": 0,
            "consolidating": 0,
            "learning": 0,
            "new": 1,
        }
        assert payload["items"][0]["term"] == "ship"

        first = await client.post(
            "/api/ext/word-game/ambiguous",
            json={"word_id": str(word.id), "step": "listen", "option": "ship-l1"},
        )
        assert first.status_code == 200
        assert first.json()["reported_ambiguous"] == 1
        second = await client.post(
            "/api/ext/word-game/ambiguous",
            json={"word_id": str(word.id), "step": "listen", "option": "ship-l1"},
        )
        assert second.json()["removed"] is True


async def test_http_unknown_word_is_a_404(api_session, tts) -> None:
    async with _client(_api_app()) as client:
        response = await client.post(
            "/api/ext/word-game/ambiguous",
            json={
                "word_id": "99999999-9999-9999-9999-999999999999",
                "step": "listen",
                "option": "ship-l1",
            },
        )
    assert response.status_code == 404

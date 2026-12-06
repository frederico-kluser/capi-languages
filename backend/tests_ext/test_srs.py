"""Tests for the FSRS-6 spoken-card scheduler (ROADMAP §7 T3.2).

What is proven here, in the order of the acceptance criteria:

* the scheduler configuration comes from ``config/flags.yaml['srs']`` and a missing
  or malformed key fails loudly instead of defaulting;
* Good/Easy sequences never shorten an interval, ``Again`` goes through
  relearning, and the learning steps are the configured ones;
* the daily new-card limit is real, configurable and self-healing;
* every instant is UTC and the review log is append-only (no ``UPDATE``/``DELETE``
  statement ever reaches ``ep.spoken_review_logs``);
* fuzzing is deterministic under :func:`app.ext.srs.scheduler.seeded_fuzz`;
* the SM-2 decision of ADR-016 is the implemented one and inspecting the upstream
  cards is read-only.
"""

from __future__ import annotations

import random
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fsrs import Card, Rating, State
from fsrs.scheduler import DEFAULT_PARAMETERS
from sqlalchemy import event, select, text

from app.ext.core import config as ext_config
from app.ext.core.clock import frozen_time
from app.ext.db import repo
from app.ext.db.models import FsrsParameters, SpokenCard, SpokenReviewLog
from app.ext.srs import cards as card_state
from app.ext.srs import migration, queue
from app.ext.srs import scheduler as srs_scheduler
from app.ext.srs.errors import (
    CardNotFoundError,
    CardNotReviewableError,
    CardStateError,
    InvalidMetricError,
    InvalidModeError,
    InvalidRatingError,
    InvalidTimestampError,
    SrsConfigError,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SRS_PACKAGE = Path(__file__).resolve().parents[1] / "app" / "ext" / "srs"

#: Fixed review instant; every test pins time explicitly (no wall clock).
NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
USER = 42
PROMPT_CUE = "Recuse o prazo do cliente sem parecer evasivo"
TARGET_SENTENCE = "I would push back on that deadline, if I were you."


def srs_flags() -> dict[str, Any]:
    """The canonical ``srs`` block, as generated from ROADMAP §3.6."""
    return dict(ext_config.flags()["srs"])


def fuzzless_config() -> srs_scheduler.SrsConfig:
    """The canonical configuration with fuzzing off (deterministic intervals)."""
    return replace(srs_scheduler.load_srs_config(), enable_fuzzing=False)


def trace(
    ratings: list[Rating],
    *,
    config: srs_scheduler.SrsConfig | None = None,
    retention: float | None = None,
    start: datetime = NOW,
) -> list[tuple[State, timedelta, float | None]]:
    """Review one fresh card exactly at each due instant; return the trace."""
    engine = srs_scheduler.build_scheduler(
        config if config is not None else fuzzless_config(), desired_retention=retention
    )
    card = card_state.new_card(uuid.uuid4(), now=start)
    when = start
    steps: list[tuple[State, timedelta, float | None]] = []
    for rating in ratings:
        card, _log = engine.review_card(card, rating, review_datetime=when)
        steps.append((card.state, card.due - when, card.stability))
        when = card.due
    return steps


async def make_card(
    session: Any,
    *,
    user_id: int = USER,
    status: str = "active",
    due_at: datetime | None = None,
    state: dict[str, Any] | None = None,
    retention: float = 0.90,
    created_at: datetime | None = None,
) -> SpokenCard:
    """Insert one ``ep.spoken_cards`` row (the API layer is T4.4, not this task)."""
    card = SpokenCard(
        user_id=user_id,
        source="manual",
        prompt_cue=PROMPT_CUE,
        target_sentence=TARGET_SENTENCE,
        status=status,
        due_at=due_at,
        desired_retention=retention,
        fsrs_state_json=state,
    )
    if created_at is not None:
        card.created_at = created_at
    session.add(card)
    await session.flush()
    return card


async def log_rows(session: Any, *, fresh: bool = False) -> list[dict[str, Any]]:
    """Snapshot of ``spoken_review_logs`` (optionally re-read from the database)."""
    if fresh:
        session.expire_all()
    rows = (
        (await session.execute(select(SpokenReviewLog).order_by(SpokenReviewLog.id)))
        .scalars()
        .all()
    )
    return [
        {
            "id": int(row.id),
            "card_id": row.card_id,
            "user_id": row.user_id,
            "rating": int(row.rating),
            "mode": row.mode,
            "datetime": card_state.as_utc(row.review_datetime_utc),
            "pron_score": None if row.pron_score is None else float(row.pron_score),
        }
        for row in rows
    ]


# ---------------------------------------------------------------------------
# Configuration (flags.yaml → Scheduler)
# ---------------------------------------------------------------------------


def test_srs_config_comes_from_flags_yaml() -> None:
    flags = srs_flags()
    config = srs_scheduler.load_srs_config()

    assert config.desired_retention == pytest.approx(flags["desired_retention"])
    assert config.learning_steps == (timedelta(minutes=1), timedelta(minutes=10))
    assert config.relearning_steps == (timedelta(minutes=10),)
    assert config.enable_fuzzing is flags["enable_fuzzing"]
    assert config.new_cards_per_day == flags["new_cards_per_day"]
    assert config.optimizer_min_reviews == flags["optimizer_min_reviews"]
    assert config.optimizer_reoptimize_growth == pytest.approx(flags["optimizer_reoptimize_growth"])

    engine = srs_scheduler.build_scheduler(config)
    assert engine.desired_retention == config.desired_retention
    assert engine.learning_steps == config.learning_steps
    assert engine.relearning_steps == config.relearning_steps
    assert engine.enable_fuzzing is config.enable_fuzzing


@pytest.mark.parametrize(
    "missing",
    [
        "desired_retention",
        "learning_steps",
        "relearning_steps",
        "enable_fuzzing",
        "new_cards_per_day",
        "optimizer_min_reviews",
        "optimizer_reoptimize_growth",
    ],
)
def test_missing_config_key_raises_and_names_the_key(missing: str) -> None:
    data = srs_flags()
    del data[missing]

    with pytest.raises(SrsConfigError) as error:
        srs_scheduler.load_srs_config(data)

    message = str(error.value)
    assert missing in message
    assert "config/flags.yaml['srs']" in message
    assert "ROADMAP §3.6" in message


def test_missing_whole_block_raises() -> None:
    with pytest.raises(SrsConfigError, match="no 'srs' mapping"):
        srs_scheduler.load_srs_config(["srs"])  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("desired_retention", "0.9"),
        ("desired_retention", 0.0),
        ("desired_retention", 1.0),
        ("learning_steps", "1m"),
        ("learning_steps", [1, 10]),
        ("learning_steps", ["1m", "soon"]),
        ("relearning_steps", [0]),
        ("enable_fuzzing", "yes"),
        ("new_cards_per_day", -1),
        ("new_cards_per_day", True),
        ("optimizer_min_reviews", 0),
    ],
)
def test_malformed_config_value_raises(key: str, value: Any) -> None:
    data = srs_flags()
    data[key] = value

    with pytest.raises(SrsConfigError):
        srs_scheduler.load_srs_config(data)


@pytest.mark.parametrize(
    ("text_value", "expected"),
    [
        ("90s", timedelta(seconds=90)),
        ("1m", timedelta(minutes=1)),
        ("10m", timedelta(minutes=10)),
        ("2h", timedelta(hours=2)),
        ("1d", timedelta(days=1)),
        (timedelta(minutes=5), timedelta(minutes=5)),
    ],
)
def test_parse_duration(text_value: Any, expected: timedelta) -> None:
    assert srs_scheduler.parse_duration(text_value, where="test") == expected


@pytest.mark.parametrize("bad", ["", "10", "1w", "m", "-1m", "0m", "1.5m", None, 10])
def test_parse_duration_rejects_garbage(bad: Any) -> None:
    with pytest.raises(SrsConfigError, match="duration|expected"):
        srs_scheduler.parse_duration(bad, where="test")


def test_build_scheduler_rejects_bad_weights() -> None:
    with pytest.raises(SrsConfigError, match="out of bounds"):
        srs_scheduler.build_scheduler(parameters=[0.0] * len(DEFAULT_PARAMETERS))
    with pytest.raises(SrsConfigError, match="must hold"):
        srs_scheduler.build_scheduler(parameters=[0.212, 1.2931])
    with pytest.raises(SrsConfigError, match="must be a list"):
        srs_scheduler.build_scheduler(parameters="0.212,1.2931")


def test_rating_mapping_and_validation() -> None:
    assert srs_scheduler.to_rating(1) is Rating.Again
    assert srs_scheduler.to_rating(3) is Rating.Good
    assert srs_scheduler.to_rating(4) is Rating.Easy
    for bad in (0, 5, -1, "3", 3.0, True, None):
        with pytest.raises(InvalidRatingError):
            srs_scheduler.to_rating(bad)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Interval behaviour (pure scheduling, no database)
# ---------------------------------------------------------------------------


def test_good_sequence_intervals_never_regress() -> None:
    steps = trace([Rating.Good] * 5)

    states = [state for state, _interval, _stability in steps]
    intervals = [interval for _state, interval, _stability in steps]

    assert intervals == sorted(intervals), "Good must never shorten the interval"
    assert states[0] is State.Learning
    assert states[1] is State.Review
    assert all(state is State.Review for state in states[1:])
    assert intervals[0] == timedelta(minutes=10), "the last learning step of flags.yaml"
    assert intervals[1] >= timedelta(days=1)
    assert len(set(steps)) == len(steps), "every review must schedule a new due date"


def test_easy_is_never_shorter_than_good() -> None:
    history = [Rating.Good, Rating.Good, Rating.Good]
    good = trace([*history, Rating.Good])[-1][1]
    easy = trace([*history, Rating.Easy])[-1][1]

    assert easy > good


def test_again_sends_a_review_card_back_to_relearning() -> None:
    relearning_step = srs_scheduler.load_srs_config().relearning_steps[0]
    steps = trace([Rating.Good, Rating.Good, Rating.Again])

    state, interval, _stability = steps[-1]
    assert steps[-2][0] is State.Review
    assert state is State.Relearning
    assert interval == relearning_step


def test_learning_steps_follow_the_configuration() -> None:
    learning = srs_scheduler.load_srs_config().learning_steps

    again = trace([Rating.Again])[0]
    assert again[0] is State.Learning
    assert again[1] == learning[0]

    first_good = trace([Rating.Good])[0]
    assert first_good[0] is State.Learning
    assert first_good[1] == learning[1]

    hard = trace([Rating.Hard])[0]
    assert hard[0] is State.Learning, "Hard keeps the card in the same step"
    assert hard[1] == (learning[0] + learning[1]) / 2

    easy = trace([Rating.Easy])[0]
    assert easy[0] is State.Review, "Easy graduates immediately"
    assert easy[1] >= timedelta(days=1)


def test_desired_retention_changes_the_interval() -> None:
    # A higher retention target means shorter intervals (review more often).
    assert (
        trace([Rating.Good, Rating.Good, Rating.Good], retention=0.90)[-1][1]
        < trace([Rating.Good, Rating.Good, Rating.Good], retention=0.80)[-1][1]
    )


@pytest.mark.parametrize("seed", range(40))
def test_property_good_easy_sequences_never_regress(seed: int) -> None:
    """Property test: intervals do not decrease in a Good/Easy-only sequence."""
    rng = random.Random(seed)
    ratings = [rng.choice((Rating.Good, Rating.Easy)) for _ in range(rng.randint(4, 9))]

    steps = trace(ratings)
    intervals = [interval for _state, interval, _stability in steps]
    dues = [sum(intervals[: index + 1], timedelta()) for index in range(len(intervals))]

    assert all(
        later >= earlier for earlier, later in zip(intervals, intervals[1:], strict=False)
    ), ratings
    assert dues == sorted(dues) and len(set(dues)) == len(dues)
    assert all(state is not State.Relearning for state, _interval, _stability in steps)


def test_fuzzing_is_deterministic_with_a_seed() -> None:
    def run(seed: int) -> list[datetime]:
        with srs_scheduler.seeded_fuzz(seed):
            engine = srs_scheduler.build_scheduler(srs_scheduler.load_srs_config())
            card = card_state.new_card(uuid.uuid4(), now=NOW)
            when = NOW
            dues: list[datetime] = []
            for _ in range(8):
                card, _log = engine.review_card(card, Rating.Good, review_datetime=when)
                dues.append(card.due)
                when = card.due
            return dues

    first = run(20261201)
    second = run(20261201)
    other = run(20261202)

    assert first == second, "same seed must reproduce the same fuzzed schedule"
    assert first != other, "a different seed must produce different fuzz"
    assert srs_scheduler.load_srs_config().enable_fuzzing is True, "fuzz is on by default"


def test_seeded_fuzz_restores_the_global_generator() -> None:
    before = random.getstate()
    with srs_scheduler.seeded_fuzz(7):
        random.random()
    assert random.getstate() == before


def test_fuzz_never_shrinks_below_the_configured_floor() -> None:
    """Fuzz is applied to Review-state intervals only, never below one day."""
    dues = []
    with srs_scheduler.seeded_fuzz(99):
        engine = srs_scheduler.build_scheduler(srs_scheduler.load_srs_config())
        card = card_state.new_card(uuid.uuid4(), now=NOW)
        when = NOW
        for _ in range(6):
            card, _log = engine.review_card(card, Rating.Good, review_datetime=when)
            dues.append(card.due - when)
            when = card.due
    review_intervals = dues[1:]
    assert all(interval >= timedelta(days=1) for interval in review_intervals)


# ---------------------------------------------------------------------------
# Card state, UTC and the database
# ---------------------------------------------------------------------------


def test_time_helpers_are_strict_about_utc() -> None:
    naive = datetime(2026, 12, 1, 9, 0)
    assert card_state.require_utc(NOW) == NOW
    with pytest.raises(InvalidTimestampError, match="timezone-aware"):
        card_state.require_utc(naive)
    with pytest.raises(InvalidTimestampError, match="must be UTC"):
        card_state.require_utc(NOW.astimezone(timezone(timedelta(hours=3))))
    with pytest.raises(InvalidTimestampError, match="must be a datetime"):
        card_state.require_utc("2026-12-01T09:00:00Z")  # type: ignore[arg-type]

    # A database round trip may drop tzinfo; the wall clock is still UTC.
    assert card_state.as_utc(naive) == NOW
    assert card_state.as_utc(NOW) == NOW
    assert card_state.iso_utc(NOW) == "2026-12-01T09:00:00Z"
    assert card_state.parse_utc("2026-12-01T09:00:00Z") == NOW
    with pytest.raises(InvalidTimestampError):
        card_state.parse_utc("not-a-date")


def test_card_id_is_derived_from_the_uuid() -> None:
    card_uuid = uuid.UUID("0f8fad5b-d9cb-469f-a165-70867728950e")
    derived = card_state.card_id_for(card_uuid)
    assert derived == card_state.card_id_for(card_uuid)
    assert 0 < derived <= card_state.CARD_ID_MASK
    assert card_state.card_id_for(uuid.uuid4()) != derived


def test_new_card_starts_in_learning_step_zero() -> None:
    card = card_state.new_card(uuid.uuid4(), now=NOW)
    assert card.state is State.Learning
    assert card.step == 0
    assert card.due == NOW
    assert card.last_review is None
    assert card.stability is None and card.difficulty is None


async def test_state_round_trip_and_py_fsrs_compatibility(session: Any) -> None:
    card = await make_card(session, status="proposed", due_at=NOW)

    outcome = await queue.review(session, card.id, 3, "active_drill", user_id=USER, now=NOW)

    await session.refresh(card)
    stored = card.fsrs_state_json
    assert isinstance(stored, dict)
    assert stored["schema_version"] == 1
    assert stored["due"].endswith("Z")
    assert stored["last_review"] == "2026-12-01T09:00:00Z"

    rebuilt = Card.from_dict(stored)  # type: ignore[arg-type]  # T8.1 reads this column
    loaded = card_state.load_card(card)
    assert loaded.card_id == rebuilt.card_id
    assert loaded.stability == rebuilt.stability
    assert loaded.difficulty == rebuilt.difficulty
    assert loaded.due == rebuilt.due

    assert outcome.interval_seconds == 600
    assert card_state.as_utc(card.due_at) == outcome.due_at
    assert card.status == "active", "the first review activates a proposed card"
    assert outcome.state == "learning"
    assert outcome.was_new is True


async def test_review_metrics_are_persisted(session: Any) -> None:
    card = await make_card(session, due_at=NOW)

    outcome = await queue.review(
        session,
        card.id,
        4,
        "shadowing_take",
        user_id=USER,
        pron_score=91.5,
        prosody_score=88.0,
        fluency_score=76.25,
        recall_latency_ms=1_400,
        heard_ipa="aɪ wʊd pʊʃ bæk",
        semantic_json={"meaning_ok": True, "target_structure_present": True},
        now=NOW,
    )

    assert outcome.rating == 4
    assert outcome.mode == "shadowing_take"
    [row] = await log_rows(session, fresh=True)
    assert row["id"] == outcome.log_id
    assert row["rating"] == 4
    assert row["mode"] == "shadowing_take"
    assert row["pron_score"] == pytest.approx(91.5)
    assert row["datetime"] == NOW


async def test_utterance_id_is_normalised_to_a_uuid(session: Any) -> None:
    card = await make_card(session, due_at=NOW)
    utterance = uuid.uuid4()

    outcome = await queue.review(
        session, card.id, 3, "spontaneous_live", utterance_id=str(utterance), now=NOW
    )

    row = await session.get(SpokenReviewLog, outcome.log_id)
    assert row.utterance_id == utterance


async def test_review_timestamps_are_utc(session: Any) -> None:
    card = await make_card(session, due_at=NOW)
    card_id = card.id

    with frozen_time(NOW):
        outcome = await queue.review(session, card_id, 3, "active_drill")

    assert outcome.due_at.utcoffset() == timedelta(0)
    [row] = await log_rows(session, fresh=True)
    assert row["datetime"] == NOW, "the log keeps the frozen UTC instant"

    for bad in (datetime(2026, 12, 1, 9, 0), NOW.astimezone(timezone(timedelta(hours=3)))):
        with pytest.raises(InvalidTimestampError):
            await queue.review(session, card_id, 3, "active_drill", now=bad)

    assert len(await log_rows(session)) == 1, "a rejected timestamp writes nothing"


async def test_invalid_rating_mode_and_metrics(session: Any) -> None:
    card = await make_card(session, due_at=NOW)

    with pytest.raises(InvalidRatingError):
        await queue.review(session, card.id, 0, "active_drill", now=NOW)
    with pytest.raises(InvalidModeError):
        await queue.review(session, card.id, 3, "listening", now=NOW)
    with pytest.raises(InvalidMetricError):
        await queue.review(session, card.id, 3, "active_drill", recall_latency_ms=-1, now=NOW)
    with pytest.raises(InvalidMetricError):
        await queue.review(
            session, card.id, 3, "active_drill", pron_score="high", now=NOW  # type: ignore[arg-type]
        )
    with pytest.raises(InvalidMetricError):
        await queue.review(session, card.id, 3, "active_drill", is_override="yes", now=NOW)  # type: ignore[arg-type]

    assert await log_rows(session) == []


async def test_unknown_card_and_foreign_user(session: Any) -> None:
    card = await make_card(session, due_at=NOW)

    with pytest.raises(CardNotFoundError):
        await queue.review(session, uuid.uuid4(), 3, "active_drill", now=NOW)
    with pytest.raises(CardNotFoundError):
        await queue.review(session, "not-a-uuid", 3, "active_drill", now=NOW)
    with pytest.raises(CardNotFoundError):
        await queue.review(session, card.id, 3, "active_drill", user_id=USER + 1, now=NOW)

    assert await log_rows(session) == []


async def test_suspended_and_archived_cards_are_untouched(session: Any) -> None:
    for status in ("suspended", "archived"):
        card = await make_card(session, status=status, due_at=NOW - timedelta(days=1))
        before = (card.status, card_state.as_utc(card.due_at), card.fsrs_state_json)

        with pytest.raises(CardNotReviewableError, match=status):
            await queue.review(session, card.id, 3, "active_drill", now=NOW)

        await session.refresh(card)
        assert (card.status, card_state.as_utc(card.due_at), card.fsrs_state_json) == before
        assert await queue.due_cards(session, USER, 10, now=NOW) == []

    assert await log_rows(session) == []


async def test_malformed_card_state_is_rejected(session: Any) -> None:
    broken = await make_card(session, due_at=NOW, state={"card_id": 1})
    with pytest.raises(CardStateError, match="missing"):
        card_state.load_card(broken)
    with pytest.raises(CardStateError):
        await queue.review(session, broken.id, 3, "active_drill", now=NOW)

    invalid = await make_card(session, due_at=NOW, state={"card_id": 1, "state": 99})
    with pytest.raises(CardStateError):
        card_state.load_card(invalid)

    assert await log_rows(session) == []


def test_invalid_card_retention_is_rejected() -> None:
    card = SpokenCard(
        user_id=USER,
        source="manual",
        prompt_cue=PROMPT_CUE,
        target_sentence=TARGET_SENTENCE,
        status="active",
        desired_retention=1.0,
    )
    with pytest.raises(CardStateError, match="must be in"):
        card_state.desired_retention_of(card)
    card.desired_retention = None  # type: ignore[assignment]
    with pytest.raises(CardStateError, match="null"):
        card_state.desired_retention_of(card)


# ---------------------------------------------------------------------------
# Queue: due cards and the daily new-card limit
# ---------------------------------------------------------------------------


async def test_due_cards_are_ordered_by_due_at_and_skip_frozen_statuses(
    session: Any,
) -> None:
    overdue = await make_card(session, due_at=NOW - timedelta(days=1))
    later = await make_card(session, due_at=NOW - timedelta(hours=1))
    await make_card(session, due_at=NOW + timedelta(hours=1))
    await make_card(session, due_at=NOW + timedelta(days=1))
    await make_card(session, status="suspended", due_at=NOW - timedelta(days=2))
    await make_card(session, status="archived", due_at=NOW - timedelta(days=3))

    due = await queue.due_cards(session, USER, 10, now=NOW)
    assert [card.id for card in due] == [overdue.id, later.id]

    limited = await queue.due_cards(session, USER, 1, now=NOW)
    assert [card.id for card in limited] == [overdue.id]
    assert await queue.due_cards(session, USER, 0, now=NOW) == []
    assert await queue.due_cards(session, USER + 1, 10, now=NOW) == []


async def test_daily_new_card_limit(session: Any) -> None:
    budget = srs_scheduler.load_srs_config().new_cards_per_day
    cards = [
        await make_card(session, status="proposed", created_at=NOW + timedelta(seconds=index))
        for index in range(budget + 5)
    ]

    assert await queue.next_new_count(session, USER, now=NOW) == budget
    fresh = await queue.new_cards(session, USER, 100, now=NOW)
    assert len(fresh) == budget, "the daily limit caps the new-card queue"
    assert [card.id for card in fresh] == [card.id for card in cards[:budget]]

    # The first review spends one unit and activates the card.
    await queue.review(session, cards[0].id, 3, "active_drill", now=NOW)
    assert await queue.next_new_count(session, USER, now=NOW) == budget - 1

    # Reviewing it again the same day does not spend another unit.
    await queue.review(session, cards[0].id, 3, "active_drill", now=NOW + timedelta(minutes=10))
    assert await queue.next_new_count(session, USER, now=NOW) == budget - 1
    assert len(await queue.new_cards(session, USER, 100, now=NOW)) == budget - 1

    # The next UTC day resets the budget.
    assert await queue.next_new_count(session, USER, now=NOW + timedelta(days=1)) == budget


async def test_new_card_limit_is_configurable(session: Any, monkeypatch: Any) -> None:
    config = replace(srs_scheduler.load_srs_config(), new_cards_per_day=2)
    monkeypatch.setattr(queue, "load_srs_config", lambda: config)

    for _ in range(4):
        await make_card(session, status="proposed")

    assert await queue.next_new_count(session, USER, now=NOW) == 2
    assert len(await queue.new_cards(session, USER, 100, now=NOW)) == 2

    exhausted = replace(config, new_cards_per_day=0)
    monkeypatch.setattr(queue, "load_srs_config", lambda: exhausted)
    assert await queue.next_new_count(session, USER, now=NOW) == 0
    assert await queue.new_cards(session, USER, 100, now=NOW) == []


async def test_review_queue_lists_due_before_new(session: Any) -> None:
    due = await make_card(session, due_at=NOW - timedelta(hours=1))
    fresh = await make_card(session, status="proposed")

    items = await queue.review_queue(session, USER, 10, now=NOW)
    assert [(item.card.id, item.kind) for item in items] == [
        (due.id, queue.QueueKind.REVIEW),
        (fresh.id, queue.QueueKind.NEW),
    ]

    only_due = await queue.review_queue(session, USER, 10, now=NOW, include_new=False)
    assert [item.card.id for item in only_due] == [due.id]


async def test_new_cards_survive_an_explicit_json_null_state(session: Any) -> None:
    """A creator may pass ``fsrs_state_json=None``; JSON null must still be "new"."""
    card = await make_card(session, status="proposed", state=None)
    await session.refresh(card)

    assert card.fsrs_state_json is None
    assert card_state.is_new(card) is True

    items = await queue.review_queue(session, USER, 10, now=NOW)
    assert [(item.card.id, item.kind) for item in items] == [(card.id, queue.QueueKind.NEW)]


async def test_review_uses_the_card_desired_retention(session: Any, monkeypatch: Any) -> None:
    recorded: dict[str, Any] = {}
    real_build = queue.build_scheduler

    def spy(
        config: Any = None, *, desired_retention: float | None = None, parameters: Any = None
    ) -> Any:
        recorded["retention"] = desired_retention
        recorded["parameters"] = parameters
        return real_build(config, desired_retention=desired_retention, parameters=parameters)

    monkeypatch.setattr(queue, "build_scheduler", spy)
    card = await make_card(session, due_at=NOW, retention=0.82)

    await queue.review(session, card.id, 3, "active_drill", now=NOW)

    assert recorded["retention"] == pytest.approx(0.82)
    assert recorded["parameters"] is None, "no active optimizer preset yet (T8.1)"


# ---------------------------------------------------------------------------
# Append-only log
# ---------------------------------------------------------------------------


async def test_review_logs_are_append_only(session: Any) -> None:
    card = await make_card(session, due_at=NOW)

    await queue.review(session, card.id, 2, "active_drill", pron_score=70.0, now=NOW)
    first = await log_rows(session)

    await queue.review(
        session, card.id, 4, "active_drill", pron_score=95.0, now=NOW + timedelta(minutes=10)
    )
    after = await log_rows(session, fresh=True)

    assert len(after) == len(first) + 1
    assert after[0] == first[0], "an earlier log row may never change"
    assert [row["rating"] for row in after] == [2, 4]
    assert [row["datetime"] for row in after] == [NOW, NOW + timedelta(minutes=10)]


async def test_no_update_or_delete_statement_touches_the_review_log(
    session: Any, engine: Any
) -> None:
    card = await make_card(session, due_at=NOW)
    statements: list[str] = []

    def capture(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", capture)
    try:
        await queue.review(session, card.id, 3, "active_drill", now=NOW)
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", capture)

    touching = [statement for statement in statements if "spoken_review_logs" in statement]
    assert touching, "the review must append to the log"
    assert any(statement.lstrip().upper().startswith("INSERT") for statement in touching)
    mutations = [
        statement
        for statement in touching
        if statement.lstrip().upper().split()[0] in {"UPDATE", "DELETE"}
    ]
    assert mutations == [], "the review log is append-only"


# ---------------------------------------------------------------------------
# Optimizer seam (T8.1) and the event contract
# ---------------------------------------------------------------------------


async def test_active_optimizer_parameters_drive_the_scheduler(session: Any) -> None:
    weights = list(DEFAULT_PARAMETERS)
    weights[2] = 30.0  # initial stability of Good = parameters[rating - 1]
    session.add(
        FsrsParameters(user_id=USER, preset="spoken", params=weights, n_reviews=512, is_active=True)
    )
    await session.commit()

    assert await srs_scheduler.load_active_parameters(session, USER) == tuple(weights)

    card = await make_card(session, due_at=NOW)
    outcome = await queue.review(session, card.id, 3, "active_drill", now=NOW)

    assert outcome.stability == pytest.approx(30.0)
    assert outcome.stability != pytest.approx(DEFAULT_PARAMETERS[2]), "not the library default"


async def test_inactive_or_corrupt_parameters(session: Any) -> None:
    assert await srs_scheduler.load_active_parameters(session, USER) is None

    session.add(
        FsrsParameters(
            user_id=USER,
            preset="spoken",
            params=list(DEFAULT_PARAMETERS),
            n_reviews=512,
            is_active=False,
        )
    )
    await session.commit()
    assert (
        await srs_scheduler.load_active_parameters(session, USER) is None
    ), "only is_active counts"

    session.add(
        FsrsParameters(
            user_id=USER, preset="spoken", params=[1.0, 2.0], n_reviews=9, is_active=True
        )
    )
    await session.commit()
    with pytest.raises(SrsConfigError, match="must hold"):
        await srs_scheduler.load_active_parameters(session, USER)
    with pytest.raises(SrsConfigError, match="unknown fsrs_parameters preset"):
        await srs_scheduler.load_active_parameters(session, USER, preset="cards")

    card = await make_card(session, due_at=NOW)
    with pytest.raises(SrsConfigError):
        await queue.review(session, card.id, 3, "active_drill", now=NOW)


async def test_save_fsrs_parameters_stores_the_canonical_weight_array(session: Any) -> None:
    weights = [float(weight) for weight in DEFAULT_PARAMETERS]

    row = await repo.save_fsrs_parameters(
        session, user_id=USER, params=weights, n_reviews=512, log_loss=0.31
    )

    await session.refresh(row)
    assert row.params == weights, "params is the 21-weight JSON array of §3.5, not a mapping"
    assert isinstance(row.params, list)
    assert len(row.params) == 21
    assert await srs_scheduler.load_active_parameters(session, USER) == tuple(weights)


async def test_save_fsrs_parameters_refuses_a_mapping_or_a_non_canonical_array(
    session: Any,
) -> None:
    weights = [float(weight) for weight in DEFAULT_PARAMETERS]
    for bad in (
        {"w": weights},
        weights[:-1],
        [*weights, 0.1],
        [True, *weights[1:]],
        [float("nan"), *weights[1:]],
        "0.212,1.2931",
    ):
        with pytest.raises(repo.RepoValidationError):
            await repo.save_fsrs_parameters(
                session,
                user_id=USER,
                params=bad,  # type: ignore[arg-type]
                n_reviews=512,
            )
    assert (await session.execute(select(FsrsParameters))).scalars().all() == []


async def test_review_publishes_review_logged(session: Any, bus: Any) -> None:
    card = await make_card(session, due_at=NOW)

    outcome = await queue.review(session, card.id, 4, "spontaneous_live", now=NOW)

    seen: list[Any] = []

    async def handler(envelope: Any) -> None:
        seen.append(envelope)

    assert await bus.consume(["review.logged"], "cefr", handler, block_ms=0) == 1
    assert seen[0].payload == {
        "log_id": outcome.log_id,
        "card_id": str(card.id),
        "mode": "spontaneous_live",
    }
    assert seen[0].key == str(outcome.log_id)


async def test_uncommitted_review_is_not_published(session: Any, bus: Any) -> None:
    card = await make_card(session, due_at=NOW)

    outcome = await queue.review(session, card.id, 3, "active_drill", now=NOW, commit=False)

    seen: list[Any] = []

    async def handler(envelope: Any) -> None:
        seen.append(envelope)

    assert await bus.consume(["review.logged"], "cefr", handler, block_ms=0) == 0

    await session.commit()
    assert await queue.publish_review_logged(outcome) is not None
    published = await bus.consume(["review.logged"], "cefr", handler, block_ms=0)
    assert published == 1
    assert seen[0].payload["log_id"] == outcome.log_id


# ---------------------------------------------------------------------------
# Contract: the canonical §3.5 schema and the SM-2 decision (ADR-016)
# ---------------------------------------------------------------------------


def test_review_modes_match_the_canonical_schema() -> None:
    schema = (REPO_ROOT / "packages" / "contracts" / "sql" / "ep_schema.sql").read_text(
        encoding="utf-8"
    )
    log_block = schema.split("CREATE TABLE ep.spoken_review_logs")[1].split("CREATE TABLE")[0]
    for mode in queue.REVIEW_MODES:
        assert f"'{mode}'" in log_block
    assert "'listening'" not in log_block

    card_block = schema.split("CREATE TABLE ep.spoken_cards")[1].split("CREATE TABLE")[0]
    for status in ("proposed", "active", "suspended", "archived"):
        assert f"'{status}'" in card_block


def test_review_modes_match_the_model_constraint() -> None:
    constraint = next(
        constraint
        for constraint in SpokenReviewLog.__table__.constraints
        if getattr(constraint, "name", "") == "spoken_review_logs_mode_check"
    )
    sql = str(constraint.sqltext)
    assert all(f"'{mode}'" in sql for mode in queue.REVIEW_MODES)
    assert len(queue.REVIEW_MODES) == 4


def test_srs_never_wires_the_sm2_path() -> None:
    """SM-2 stays outside the spoken-card scheduler (ADR-016)."""
    # ``migration.py`` documents the decision; ``__init__.py`` only re-exports it.
    scheduling_modules = ["cards.py", "errors.py", "queue.py", "scheduler.py", "service.py"]
    for name in scheduling_modules:
        path = SRS_PACKAGE / name
        source = path.read_text(encoding="utf-8").lower()
        assert "sm2" not in source, f"{name} references SM-2"
        assert "flashcard" not in source, f"{name} references the upstream flashcards"

    package_source = (SRS_PACKAGE / "__init__.py").read_text(encoding="utf-8").lower()
    assert "flashcard" not in package_source
    assert "sm2inventory" in package_source and "inspect_upstream_sm2" in package_source


def test_sm2_decision_is_recorded() -> None:
    decided = migration.decision()

    assert decided.adr == "ADR-016"
    assert decided.decision == "sm2-disabled-upstream-untouched"
    assert decided.status == "aceito"

    row = decided.adr_row()
    assert row.startswith("| ADR-016 |")
    assert row.endswith(" |")
    assert row.count("|") == 5, "a §R3 row has four columns"
    assert "**aceito**" in row
    assert "SM-2 fica restrito" in row
    assert "**não** é migrado" in row
    assert migration.UPSTREAM_MODEL in decided.upstream_files
    assert migration.UPSTREAM_SCHEDULER in decided.upstream_files
    assert decided.as_dict()["migrates_sm2_cards"] is False


async def test_sm2_inventory_is_read_only(session: Any, engine: Any) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("""
                CREATE TABLE flashcards (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    word TEXT NOT NULL,
                    definition TEXT NOT NULL,
                    example_sentence TEXT NOT NULL,
                    translation TEXT NOT NULL,
                    ease_factor REAL NOT NULL,
                    interval INTEGER NOT NULL,
                    repetitions INTEGER NOT NULL,
                    next_review DATE NOT NULL
                )
                """))
        rows = [
            (1, "push back", "d", "s", "recusar", 2.5, 6, 4, "2026-11-30"),
            (1, "deadline", "d", "s", "prazo", 2.36, 1, 0, "2026-12-02"),
            (1, "scope", "d", "s", "escopo", 2.7, 3, 2, "2026-12-01"),
        ]
        for row in rows:
            await connection.execute(
                text(
                    "INSERT INTO flashcards (user_id, word, definition, example_sentence, "
                    "translation, ease_factor, interval, repetitions, next_review) "
                    "VALUES (:user_id, :word, :definition, :example_sentence, :translation, "
                    ":ease_factor, :interval, :repetitions, :next_review)"
                ),
                {
                    "user_id": row[0],
                    "word": row[1],
                    "definition": row[2],
                    "example_sentence": row[3],
                    "translation": row[4],
                    "ease_factor": row[5],
                    "interval": row[6],
                    "repetitions": row[7],
                    "next_review": row[8],
                },
            )

    inventory = await migration.inspect_upstream_sm2(session, today=NOW.date())

    assert inventory.table_present is True
    assert inventory.total_cards == 3
    assert inventory.cards_due == 2, "next_review <= today"
    assert inventory.cards_with_history == 2, "reviews happened but left no rating behind"
    assert inventory.as_dict()["total_cards"] == 3

    async with engine.connect() as connection:
        remaining = (await connection.execute(text("SELECT count(*) FROM flashcards"))).scalar()
        kept = (
            (await connection.execute(text("SELECT word FROM flashcards ORDER BY id")))
            .scalars()
            .all()
        )
    assert remaining == 3, "inspection must not modify the upstream table"
    assert list(kept) == ["push back", "deadline", "scope"]


async def test_sm2_inventory_without_the_upstream_table(session: Any) -> None:
    inventory = await migration.inspect_upstream_sm2(session, today=NOW.date())
    assert inventory.table_present is False
    assert (inventory.total_cards, inventory.cards_due, inventory.cards_with_history) == (0, 0, 0)


# ---------------------------------------------------------------------------
# Service layer (what the API calls)
# ---------------------------------------------------------------------------


async def test_service_layer_round_trip(session: Any) -> None:
    from app.ext.srs import service

    card = await make_card(session, status="proposed", due_at=NOW)

    queue_items = await service.get_due(session, USER, 10, now=NOW)
    assert [item.card.id for item in queue_items] == [card.id]
    assert await service.next_new_count(session, USER, now=NOW) >= 0
    assert (await service.get_card(session, card.id)).id == card.id
    assert await service.get_card(session, "nope") is None

    outcome = await service.log_review(session, card.id, 3, "anki_mobile", user_id=USER, now=NOW)
    assert outcome.mode == "anki_mobile"
    assert (
        await service.get_due(session, USER, 10, now=NOW) == []
    ), "the card is not due again for 10 minutes"

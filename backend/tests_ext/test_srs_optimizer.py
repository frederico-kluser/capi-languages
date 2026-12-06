"""Tests for the personal FSRS-6 optimizer (ROADMAP §7 T8.1, §3.5 ep.fsrs_parameters).

What is proven here, in the order of the acceptance criteria and the task's
required test list:

* **threshold behaviour** — under 512 inter-day reviews the job skips and the panel
  reports ``dados insuficientes``; at exactly 512 the pipeline runs; after a version
  it waits for +20 % new inter-day reviews and the redelivery is a no-op;
* **input assembly** — both presets read their own append-only log, the mode policy
  includes ``spontaneous_live``/``anki_mobile`` and excludes ``shadowing_take``, the
  manual override rows are corrections of the same review (never double evidence),
  and the sum of same-day reviews is not counted as inter-day;
* **candidate vs active selection guard** — strictly lower held-out log-loss wins;
  a tie or a regression is rejected and kept as inactive history; the first
  candidate is compared against the library defaults;
* **persistence/history/activation** — the row stores the canonical 21-weight array
  and its metrics, the earlier versions are never mutated, exactly one version is
  active, the review path reads it through ``load_active_parameters``;
* **failure isolation** — an unavailable optional optimizer, a crashing optimizer,
  an invalid candidate and a failed measurement all leave the active weights
  untouched; ``run_weekly`` isolates one learner's failure;
* **determinism with injected seams** — the same logs + the same injected optimizer
  and evaluator produce the same split, loss, weights and persisted row;
* **words preset separation** — the words logs only feed the ``words`` preset and
  each preset has its own active version.
* **reschedule on activation (issue #19)** — a promotion, a re-activation and a
  rollback replay the preset's stored cards under the new active weights; only the
  target user/preset is touched, a card without logs is skipped, an unreadable one
  is counted and left untouched, and ``reschedule --dry-run`` writes nothing.
"""

from __future__ import annotations

import json
import sys
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
import yaml
from fsrs import Card, Rating, ReviewLog
from fsrs.scheduler import DEFAULT_PARAMETERS
from sqlalchemy import event, select

from app.ext.core import config as ext_config
from app.ext.db.models import FsrsParameters, SpokenCard, SpokenReviewLog, Word, WordReviewLog
from app.ext.events import Envelope
from app.ext.srs import optimizer as opt
from app.ext.srs import reschedule as reschedule_module
from app.ext.srs import scheduler as srs_scheduler
from app.ext.srs.cards import as_utc, card_id_for, new_card, parse_utc, store_state
from app.ext.words.rating import store_word_card

REPO_ROOT = Path(opt.__file__).resolve().parents[4]
NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
USER = 42
OTHER_USER = 7

#: The 21 weights used as the "candidate" in the guard tests (in bounds, ≠ defaults).
CANDIDATE_WEIGHTS: tuple[float, ...] = tuple(
    [10.0, *DEFAULT_PARAMETERS[1:]]
)

#: A second candidate used when a test needs two different versions.
SECOND_CANDIDATE: tuple[float, ...] = tuple(
    [DEFAULT_PARAMETERS[0], 2.0, *DEFAULT_PARAMETERS[2:]]
)


# --------------------------------------------------------------------------- #
# Builders and fakes
# --------------------------------------------------------------------------- #
async def seed_spoken(
    session: Any,
    *,
    user_id: int = USER,
    cards: int = 128,
    days: tuple[int, ...] = (0, 2, 5, 9, 14),
    ratings: tuple[int, ...] = (3, 3, 3, 3, 3),
    mode: str = "active_drill",
    start: datetime = NOW,
) -> list[SpokenCard]:
    """Insert ``cards`` spoken cards with one review per ``days`` entry.

    ``cards=128`` with five review days is exactly 512 inter-day reviews
    (4 per card), the ROADMAP §7 T8.1 threshold.
    """
    created: list[SpokenCard] = []
    for _index in range(cards):
        card = SpokenCard(
            user_id=user_id,
            source="manual",
            prompt_cue="Recuse o prazo do cliente",
            target_sentence="I would push back on that deadline.",
            status="active",
            desired_retention=0.90,
        )
        session.add(card)
        created.append(card)
    await session.flush()
    await add_spoken_reviews(
        session,
        created,
        days=days,
        ratings=ratings,
        mode=mode,
        user_id=user_id,
        start=start,
    )
    return created


async def add_spoken_reviews(
    session: Any,
    cards: Sequence[SpokenCard],
    *,
    days: Sequence[int],
    ratings: Sequence[int] = (3,),
    mode: str = "active_drill",
    user_id: int | None = None,
    start: datetime = NOW,
    offset: int = 0,
) -> None:
    """Append one review per card/day (the minute offset keeps instants unique)."""
    rows: list[SpokenReviewLog] = []
    for index, card in enumerate(cards):
        for position, day in enumerate(days):
            rows.append(
                SpokenReviewLog(
                    card_id=card.id,
                    user_id=int(user_id if user_id is not None else card.user_id),
                    rating=int(ratings[position % len(ratings)]),
                    mode=mode,
                    review_datetime_utc=start + timedelta(days=day, minutes=offset + index),
                )
            )
    session.add_all(rows)
    await session.flush()


async def seed_words(
    session: Any,
    *,
    user_id: int = USER,
    words: int = 128,
    days: tuple[int, ...] = (0, 2, 5, 9, 14),
    ratings: tuple[int, ...] = (3, 3, 3, 3, 3),
    mode: str = "game_due",
    start: datetime = NOW,
) -> list[Word]:
    """Insert ``words`` vocabulary items with one ``words``-preset review per day."""
    created: list[Word] = []
    for index in range(words):
        word = Word(
            user_id=user_id,
            term=f"term {index}",
            term_norm=f"term-{index}",
            status="ready",
        )
        session.add(word)
        created.append(word)
    await session.flush()
    rows: list[WordReviewLog] = []
    for index, word in enumerate(created):
        for position, day in enumerate(days):
            rows.append(
                WordReviewLog(
                    word_id=word.id,
                    user_id=user_id,
                    rating=int(ratings[position % len(ratings)]),
                    mode=mode,
                    review_datetime_utc=start + timedelta(days=day, minutes=index),
                )
            )
    session.add_all(rows)
    await session.flush()
    return created


async def seed_active_parameters(
    session: Any,
    *,
    user_id: int = USER,
    preset: str = "spoken",
    weights: Sequence[float] = DEFAULT_PARAMETERS,
    log_loss: float = 0.30,
    n_reviews: int = 100,
) -> FsrsParameters:
    """Insert one active historical version (the baseline of the guard)."""
    row = FsrsParameters(
        user_id=user_id,
        preset=preset,
        params=[float(weight) for weight in weights],
        log_loss=log_loss,
        n_reviews=n_reviews,
        is_active=True,
    )
    session.add(row)
    await session.flush()
    return row


class CaptureOptimizer:
    """Deterministic optimizer fake: returns fixed weights and records its input."""

    def __init__(self, weights: Sequence[float] = CANDIDATE_WEIGHTS) -> None:
        self.weights = tuple(float(weight) for weight in weights)
        self.seen: list[tuple[ReviewLog, ...]] = []

    def __call__(self, logs: Sequence[ReviewLog]) -> list[float]:
        self.seen.append(tuple(logs))
        return list(self.weights)


class LossTable:
    """Deterministic loss fake: one loss for the candidate, another for the rest."""

    def __init__(
        self, candidate: Sequence[float], candidate_loss: float, active_loss: float
    ) -> None:
        self.marker = tuple(float(weight) for weight in candidate)
        self.candidate_loss = float(candidate_loss)
        self.active_loss = float(active_loss)
        self.seen: list[tuple[float, ...]] = []

    def __call__(
        self, logs: Sequence[ReviewLog], weights: Sequence[float], cutoff: datetime
    ) -> opt.LossReport:
        observed = tuple(float(weight) for weight in weights)
        self.seen.append(observed)
        loss = self.candidate_loss if observed == self.marker else self.active_loss
        events = max(1, len(opt.inter_day_events(logs)))
        return opt.LossReport(log_loss=loss, events=events)


def exploding_optimizer(logs: Sequence[ReviewLog]) -> list[float]:
    raise RuntimeError("the optimizer crashed")


def exploding_evaluator(
    logs: Sequence[ReviewLog], weights: Sequence[float], cutoff: datetime
) -> opt.LossReport:
    raise RuntimeError("the measurement crashed")


def review_logs(
    *, cards: int = 3, days: Sequence[int] = (0, 2, 5, 9), rating: Rating = Rating.Good
) -> list[ReviewLog]:
    """A pure, deterministic in-memory log set (no database needed)."""
    logs: list[ReviewLog] = []
    for card in range(cards):
        for day in days:
            logs.append(
                ReviewLog(
                    card_id=card + 1,
                    rating=rating,
                    review_datetime=NOW + timedelta(days=day),
                    review_duration=None,
                )
            )
    return logs


@pytest_asyncio.fixture
async def patched_scope(session: Any, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    """Point the worker/CLI entrypoint at the test session (like a worker scope)."""

    @asynccontextmanager
    async def scope() -> AsyncIterator[Any]:
        yield session
        await session.commit()

    monkeypatch.setattr(opt, "session_scope", scope)
    yield


# --------------------------------------------------------------------------- #
# Configuration and policy
# --------------------------------------------------------------------------- #
def test_the_threshold_and_growth_come_from_the_canonical_flags() -> None:
    flags = dict(ext_config.flags()["srs"])
    config = srs_scheduler.load_srs_config()

    assert config.optimizer_min_reviews == flags["optimizer_min_reviews"] == 512
    assert config.optimizer_reoptimize_growth == flags["optimizer_reoptimize_growth"] == 0.20
    assert opt.VALIDATION_FRACTION == 0.20
    assert opt.MIN_VALIDATION_REVIEWS == 32


def test_the_spoken_training_policy_includes_the_recommended_modes() -> None:
    # ROADMAP §7 T8.1: include spontaneous_live and anki_mobile, exclude shadowing_take.
    assert "spontaneous_live" in opt.SPOKEN_TRAINING_MODES
    assert "anki_mobile" in opt.SPOKEN_TRAINING_MODES
    assert "active_drill" in opt.SPOKEN_TRAINING_MODES
    assert "shadowing_take" not in opt.SPOKEN_TRAINING_MODES
    assert opt.SPOKEN_EXCLUDED_MODES == ("shadowing_take",)
    spoken = set(opt.SPOKEN_TRAINING_MODES) | set(opt.SPOKEN_EXCLUDED_MODES)
    assert spoken == {
        "active_drill",
        "shadowing_take",
        "spontaneous_live",
        "anki_mobile",
    }, "every canonical mode has a documented policy"


def test_the_word_training_policy_covers_the_four_game_modes() -> None:
    assert set(opt.WORD_TRAINING_MODES) == {
        "game_due",
        "game_new",
        "game_free",
        "spontaneous_live",
    }
    constraint = next(
        constraint
        for constraint in WordReviewLog.__table__.constraints
        if getattr(constraint, "name", "") == "word_review_logs_mode_check"
    )
    sql = str(constraint.sqltext)
    for mode in opt.WORD_TRAINING_MODES:
        assert f"'{mode}'" in sql


def test_the_trained_presets_are_the_canonical_fsrs_parameters_presets() -> None:
    assert opt.TRAINED_PRESETS == ("spoken", "words")
    constraint = next(
        constraint
        for constraint in FsrsParameters.__table__.constraints
        if getattr(constraint, "name", "") == "fsrs_parameters_preset_check"
    )
    sql = str(constraint.sqltext)
    for preset in opt.TRAINED_PRESETS:
        assert f"'{preset}'" in sql


def test_the_worker_group_matches_the_canonical_event_contract() -> None:
    from app.ext.workers.__main__ import GROUPS

    assert GROUPS["fsrs_optimizer"] == (("weekly.tick",), "app.ext.srs.optimizer:handle")
    assert opt.GROUP == "fsrs_optimizer"
    assert opt.JOB_NAME == "fsrs_optimize"
    contract = yaml.safe_load(
        (REPO_ROOT / "packages" / "contracts" / "events.yaml").read_text(encoding="utf-8")
    )
    weekly = contract["events"]["weekly.tick"]
    assert "fsrs_optimizer" in weekly["consumers"]
    assert weekly["key"] == "week_start"


def test_the_parameters_are_the_canonical_weight_array() -> None:
    assert len(opt.DEFAULT_WEIGHTS) == len(DEFAULT_PARAMETERS) == 21
    schema = (
        REPO_ROOT / "packages" / "contracts" / "sql" / "ep_schema.sql"
    ).read_text(encoding="utf-8")
    block = schema.split("CREATE TABLE ep.fsrs_parameters")[1].split("CREATE TABLE")[0]
    assert "params      jsonb NOT NULL" in block
    assert "21 pesos FSRS-6" in block
    assert "is_active   boolean NOT NULL DEFAULT false" in block


def test_the_documented_fallback_keeps_the_library_defaults() -> None:
    assert opt.FALLBACK_SOURCE == "library-defaults-fallback"
    assert opt.FALLBACK_KEPT == "library-defaults"
    assert opt.LIBRARY_BATCH_MINIMUM == 512
    assert opt.DEFAULT_WEIGHTS == tuple(float(weight) for weight in DEFAULT_PARAMETERS)


# --------------------------------------------------------------------------- #
# Weight validation and the guard
# --------------------------------------------------------------------------- #
def test_the_candidate_needs_exactly_21_weights() -> None:
    assert opt.validate_weights(DEFAULT_PARAMETERS) == opt.DEFAULT_WEIGHTS
    for bad in (
        list(DEFAULT_PARAMETERS[:-1]),
        [*DEFAULT_PARAMETERS, 0.1],
        "0.212,1.2931",
        {"weights": list(DEFAULT_PARAMETERS)},
        None,
        0.5,
    ):
        with pytest.raises(opt.InvalidCandidateError):
            opt.validate_weights(bad)  # type: ignore[arg-type]


def test_non_numeric_non_finite_or_boolean_weights_are_refused() -> None:
    for index, bad in ((0, "0.2"), (0, True), (0, float("nan")), (3, float("inf"))):
        weights = list(DEFAULT_PARAMETERS)
        weights[index] = bad
        with pytest.raises(opt.InvalidCandidateError):
            opt.validate_weights(weights)


def test_out_of_bounds_weights_are_refused() -> None:
    # parameters[4] has a lower bound of 1.0; parameters[0] must be >= 0.001.
    low = list(DEFAULT_PARAMETERS)
    low[4] = 0.5
    with pytest.raises(opt.InvalidCandidateError, match="out of bounds"):
        opt.validate_weights(low)
    negative = list(DEFAULT_PARAMETERS)
    negative[0] = -0.5
    with pytest.raises(opt.InvalidCandidateError, match="out of bounds"):
        opt.validate_weights(negative)


def test_the_activation_guard_is_strictly_better() -> None:
    assert opt.should_promote(0.20, 0.30) is True
    assert opt.should_promote(0.30, 0.30) is False, "a tie is not evidence"
    assert opt.should_promote(0.31, 0.30) is False
    for bad in (float("nan"), float("inf"), "0.2", True):
        with pytest.raises(opt.MeasurementError):
            opt.should_promote(bad, 0.3)  # type: ignore[arg-type]


def test_the_next_threshold_starts_at_512_and_grows_by_20_percent() -> None:
    assert opt.next_optimization_threshold(512, 0.20, None) == 512
    assert opt.next_optimization_threshold(512, 0.20, 512) == 615
    assert opt.next_optimization_threshold(512, 0.20, 640) == 768
    assert opt.next_optimization_threshold(512, 0.0, 640) == 640
    for bad_growth in (-0.1, float("nan"), "0.2"):
        with pytest.raises(ValueError):
            opt.next_optimization_threshold(512, bad_growth, 512)
    for bad_reviews in (0, -1, True, 1.5):
        with pytest.raises(ValueError):
            opt.next_optimization_threshold(512, 0.2, bad_reviews)


def test_the_split_rejects_an_invalid_fraction() -> None:
    for bad in (0.0, 1.0, -0.1, 1.5, "0.2", True):
        with pytest.raises(ValueError):
            opt.temporal_split(review_logs(), fraction=bad)


def test_temporal_split_holds_out_the_last_fifth() -> None:
    logs = review_logs(cards=1, days=(0, 2, 5, 9, 14, 21))

    split = opt.temporal_split(logs)

    assert split is not None
    assert split.training_reviews + split.validation_reviews == 5
    assert split.validation_reviews == 1, "round(5 * 0.2) = 1"
    events = opt.inter_day_events(logs)
    assert all(item.review_datetime < split.cutoff for item in events[:4])
    assert all(item.review_datetime >= split.cutoff for item in events[4:])


def test_temporal_split_needs_two_inter_day_reviews() -> None:
    assert opt.temporal_split(review_logs(cards=1, days=(0,))) is None
    assert opt.temporal_split([]) is None


def test_temporal_split_considers_the_whole_chronology_of_every_card() -> None:
    first = review_logs(cards=4, days=(0, 2, 5, 9, 14, 21))
    second = list(first)
    second.reverse()

    split_a = opt.temporal_split(first)
    split_b = opt.temporal_split(second)

    assert split_a == split_b, "the split depends on the instants, not on insertion order"


# --------------------------------------------------------------------------- #
# Held-out log-loss (temporal validation)
# --------------------------------------------------------------------------- #
def test_the_held_out_log_loss_is_bounded_and_deterministic() -> None:
    logs = review_logs(cards=20, days=(0, 2, 5, 9, 14))
    split = opt.temporal_split(logs)
    assert split is not None

    first = opt.evaluate_log_loss(logs, opt.DEFAULT_WEIGHTS, split.cutoff)
    second = opt.evaluate_log_loss(logs, opt.DEFAULT_WEIGHTS, split.cutoff)

    assert 0.0 <= first.log_loss < 2.0
    assert first.events == split.validation_reviews
    assert first == second


def test_a_missed_recall_after_a_day_costs_more_than_a_remembered_one() -> None:
    def loss_for(rating: Rating) -> float:
        logs = [
            ReviewLog(
                card_id=1,
                rating=Rating.Good,
                review_datetime=NOW,
                review_duration=None,
            ),
            ReviewLog(
                card_id=1,
                rating=rating,
                review_datetime=NOW + timedelta(days=2),
                review_duration=None,
            ),
        ]
        return opt.evaluate_log_loss(logs, opt.DEFAULT_WEIGHTS, NOW + timedelta(days=2)).log_loss

    assert loss_for(Rating.Again) > loss_for(Rating.Good)


def test_an_empty_held_out_window_is_unmeasured() -> None:
    logs = review_logs(cards=2, days=(0, 2, 5))
    with pytest.raises(opt.MeasurementError, match="no held-out inter-day review"):
        opt.evaluate_log_loss(logs, opt.DEFAULT_WEIGHTS, NOW + timedelta(days=30))


def test_evaluate_refuses_an_invalid_weight_set() -> None:
    logs = review_logs(cards=2)
    split = opt.temporal_split(logs)
    assert split is not None
    weights = list(DEFAULT_PARAMETERS)
    weights[4] = 0.5
    with pytest.raises(opt.InvalidCandidateError):
        opt.evaluate_log_loss(logs, weights, split.cutoff)


def test_the_evaluation_uses_the_production_learning_steps_without_fuzzing() -> None:
    config = srs_scheduler.load_srs_config()
    engine = opt.build_evaluation_scheduler(opt.DEFAULT_WEIGHTS, config)
    assert engine.learning_steps == config.learning_steps
    assert engine.relearning_steps == config.relearning_steps
    assert engine.enable_fuzzing is False


# --------------------------------------------------------------------------- #
# Log assembly: both presets, mode policy, overrides, inter-day counter
# --------------------------------------------------------------------------- #
async def test_spoken_logs_become_py_fsrs_review_logs(session: Any) -> None:
    cards = await seed_spoken(session, cards=2, days=(0, 2, 5))

    logs = await opt.load_training_logs(session, USER, "spoken")

    assert len(logs) == 6
    card_ids = {log.card_id for log in logs}
    assert card_ids == {card_id_for(card.id) for card in cards}
    for log in logs:
        assert isinstance(log, ReviewLog)
        assert log.rating is Rating.Good
        assert log.review_datetime.tzinfo is not None
        assert log.review_duration is None


async def test_shadowing_and_manual_overrides_are_not_training_evidence(session: Any) -> None:
    [card] = await seed_spoken(session, cards=1, days=(0, 2), mode="active_drill")
    await add_spoken_reviews(
        session, [card], days=(5,), ratings=(4,), mode="spontaneous_live"
    )
    await add_spoken_reviews(session, [card], days=(9,), ratings=(3,), mode="anki_mobile")
    await add_spoken_reviews(session, [card], days=(14,), ratings=(2,), mode="shadowing_take")
    session.add(
        SpokenReviewLog(
            card_id=card.id,
            user_id=USER,
            rating=4,
            mode="active_drill",
            is_override=True,
            review_datetime_utc=NOW + timedelta(days=20),
        )
    )
    await session.flush()

    logs = await opt.load_training_logs(session, USER, "spoken")

    modes_in_db = {
        row.mode
        for row in (await session.execute(select(SpokenReviewLog))).scalars().all()
    }
    assert "shadowing_take" in modes_in_db, "the row exists; it is the training that excludes it"
    assert len(logs) == 4, "active_drill (2) + spontaneous_live + anki_mobile; no shadowing/override"


async def test_same_day_reviews_do_not_count_as_inter_day(session: Any) -> None:
    [card] = await seed_spoken(session, cards=1, days=(0, 2))
    await add_spoken_reviews(session, [card], days=(2,), offset=30)  # same day as the 2nd
    await add_spoken_reviews(session, [card], days=(5, 5), offset=45)

    logs = await opt.load_training_logs(session, USER, "spoken")

    # day 0 → day 2 (inter-day), day 2 second row (same day), day 5 (inter-day),
    # day 5 second row (same day).
    assert len(logs) == 5
    assert opt.count_inter_day(logs) == 2


async def test_word_logs_become_review_logs_of_the_words_preset(session: Any) -> None:
    words = await seed_words(session, words=2, days=(0, 2, 5))

    logs = await opt.load_training_logs(session, USER, "words")

    assert len(logs) == 6
    assert {log.card_id for log in logs} == {card_id_for(word.id) for word in words}
    assert all(log.rating is Rating.Good for log in logs)


async def test_unknown_preset_is_refused(session: Any) -> None:
    with pytest.raises(srs_scheduler.SrsConfigError, match="unknown fsrs_parameters preset"):
        await opt.load_training_logs(session, USER, "cards")


async def test_review_users_maps_each_user_to_the_presets_they_trained(session: Any) -> None:
    await seed_spoken(session, user_id=USER, cards=1, days=(0, 2))
    await seed_words(session, user_id=OTHER_USER, words=1, days=(0, 2))
    [shared_card] = await seed_spoken(session, user_id=99, cards=1, days=(0, 2))
    await seed_words(session, user_id=99, words=1, days=(0, 2))
    assert shared_card.user_id == 99

    users = await opt.review_users(session)

    assert sorted(users) == sorted([USER, OTHER_USER, 99])
    assert users[USER] == ("spoken",)
    assert users[OTHER_USER] == ("words",)
    assert users[99] == ("spoken", "words")


async def test_shadowing_only_users_have_no_training_data(session: Any) -> None:
    await seed_spoken(session, cards=1, days=(0, 2), mode="shadowing_take")
    assert await opt.review_users(session) == {}
    logs = await opt.load_training_logs(session, USER, "spoken")
    assert logs == ()


# --------------------------------------------------------------------------- #
# Threshold behaviour
# --------------------------------------------------------------------------- #
async def test_below_512_inter_day_reviews_is_insufficient_data(session: Any) -> None:
    await seed_spoken(session, cards=127, days=(0, 2, 5, 9, 14))  # 508 inter-day
    evaluator = LossTable(CANDIDATE_WEIGHTS, 0.2, 0.3)

    outcome = await opt.run_optimization(
        session, USER, "spoken", optimizer=CaptureOptimizer(), loss_evaluator=evaluator
    )

    assert outcome.status is opt.OptimizationStatus.INSUFFICIENT_DATA
    assert outcome.inter_day_reviews == 508
    assert outcome.threshold == 512
    assert outcome.measured is False
    assert "dados insuficientes" in str(outcome.reason)
    assert (await session.execute(select(FsrsParameters))).scalars().all() == []
    assert evaluator.seen == [], "the guard must not run below the threshold"


async def test_exactly_512_inter_day_reviews_runs_the_whole_pipeline(session: Any) -> None:
    await seed_spoken(session, cards=128, days=(0, 2, 5, 9, 14))  # 512 inter-day
    evaluator = LossTable(CANDIDATE_WEIGHTS, 0.2, 0.3)

    outcome = await opt.run_optimization(
        session, USER, "spoken", optimizer=CaptureOptimizer(), loss_evaluator=evaluator
    )

    assert outcome.status is opt.OptimizationStatus.ACTIVATED
    assert outcome.inter_day_reviews == 512
    assert outcome.validation_reviews is not None
    assert outcome.validation_reviews >= opt.MIN_VALIDATION_REVIEWS
    assert outcome.candidate_source == opt.INJECTED_SOURCE
    assert outcome.measured is True
    assert outcome.candidate_log_loss == pytest.approx(0.2)
    assert outcome.active_log_loss == pytest.approx(0.3)
    assert outcome.parameter_id is not None


async def test_the_panel_reports_insufficient_data_before_the_threshold(session: Any) -> None:
    await seed_spoken(session, cards=10, days=(0, 2, 5))  # 20 inter-day

    status = await opt.parameters_status(session, USER, "spoken")

    assert status.sufficient_data is False
    assert status.inter_day_reviews == 20
    assert status.threshold == 512
    assert status.next_optimization_at == 512
    assert status.reviews_until_next == 492
    assert status.versions == 0
    assert status.active is None
    payload = status.as_dict()
    assert payload["message_pt"] == "dados insuficientes"
    assert payload["sufficient_data"] is False


async def test_the_words_preset_waits_for_its_own_512_inter_day_reviews(session: Any) -> None:
    await seed_words(session, words=127, days=(0, 2, 5, 9, 14))  # 508 inter-day

    outcome = await opt.run_optimization(
        session,
        USER,
        "words",
        optimizer=CaptureOptimizer(),
        loss_evaluator=LossTable(CANDIDATE_WEIGHTS, 0.2, 0.3),
    )

    assert outcome.status is opt.OptimizationStatus.INSUFFICIENT_DATA
    assert outcome.inter_day_reviews == 508
    assert (await session.execute(select(FsrsParameters))).scalars().all() == []


# --------------------------------------------------------------------------- #
# Growth gate (every +20 %)
# --------------------------------------------------------------------------- #
async def test_a_second_attempt_waits_for_20_percent_new_reviews(session: Any) -> None:
    cards = await seed_spoken(session, cards=160, days=(0, 2, 5, 9, 14))  # 640 inter-day
    optimizer = CaptureOptimizer()
    evaluator = LossTable(CANDIDATE_WEIGHTS, 0.2, 0.3)

    first = await opt.run_optimization(
        session, USER, "spoken", optimizer=optimizer, loss_evaluator=evaluator
    )
    assert first.status is opt.OptimizationStatus.ACTIVATED
    assert first.inter_day_reviews == 640

    second = await opt.run_optimization(
        session, USER, "spoken", optimizer=optimizer, loss_evaluator=evaluator
    )
    assert second.status is opt.OptimizationStatus.NOT_GROWN
    assert "768" in str(second.reason), "ceil(640 * 1.2) = 768"
    rows = (await session.execute(select(FsrsParameters))).scalars().all()
    assert len(rows) == 1, "a redelivery is a no-op (idempotency)"

    await add_spoken_reviews(session, cards, days=(21,), offset=0)  # +160 → 800
    third = await opt.run_optimization(
        session, USER, "spoken", optimizer=optimizer, loss_evaluator=evaluator
    )
    assert third.status in {
        opt.OptimizationStatus.ACTIVATED,
        opt.OptimizationStatus.REJECTED,
    }
    assert third.inter_day_reviews == 800


async def test_the_growth_gate_is_idempotent_for_the_weekly_job(session: Any) -> None:
    cards = await seed_spoken(session, cards=160, days=(0, 2, 5, 9, 14))
    evaluator = LossTable(CANDIDATE_WEIGHTS, 0.2, 0.3)
    first = await opt.run_weekly(
        session,
        users={USER: ("spoken",)},
        optimizer=CaptureOptimizer(),
        loss_evaluator=evaluator,
        commit=False,
    )
    second = await opt.run_weekly(
        session,
        users={USER: ("spoken",)},
        optimizer=CaptureOptimizer(),
        loss_evaluator=evaluator,
        commit=False,
    )
    assert first.activated == 1
    assert second.activated == 0
    assert second.outcomes[0].status is opt.OptimizationStatus.NOT_GROWN
    rows = (await session.execute(select(FsrsParameters))).scalars().all()
    assert len(rows) == 1
    assert len(cards) == 160


# --------------------------------------------------------------------------- #
# Candidate vs active selection guard
# --------------------------------------------------------------------------- #
async def test_a_better_candidate_is_persisted_and_activated(session: Any) -> None:
    await seed_spoken(session, cards=128, days=(0, 2, 5, 9, 14))
    previous = await seed_active_parameters(
        session, weights=DEFAULT_PARAMETERS, log_loss=0.30
    )
    outcome = await opt.run_optimization(
        session,
        USER,
        "spoken",
        optimizer=CaptureOptimizer(CANDIDATE_WEIGHTS),
        loss_evaluator=LossTable(CANDIDATE_WEIGHTS, 0.20, 0.30),
    )

    assert outcome.status is opt.OptimizationStatus.ACTIVATED
    assert outcome.activated is True
    active = await opt.load_active_parameters(session, USER, preset="spoken")
    assert active == CANDIDATE_WEIGHTS
    rows = (await session.execute(select(FsrsParameters).order_by(FsrsParameters.id)))
    stored = list(rows.scalars().all())
    assert len(stored) == 2
    assert stored[0].id == previous.id
    assert stored[0].is_active is False, "the previous version is superseded, not deleted"
    assert stored[1].is_active is True
    assert float(stored[1].log_loss) == pytest.approx(0.20)
    assert stored[1].n_reviews == 512
    assert [float(weight) for weight in stored[1].params] == list(CANDIDATE_WEIGHTS)


async def test_a_worse_candidate_is_history_but_stays_inactive(session: Any) -> None:
    await seed_spoken(session, cards=128, days=(0, 2, 5, 9, 14))
    previous = await seed_active_parameters(
        session, weights=DEFAULT_PARAMETERS, log_loss=0.30
    )
    outcome = await opt.run_optimization(
        session,
        USER,
        "spoken",
        optimizer=CaptureOptimizer(CANDIDATE_WEIGHTS),
        loss_evaluator=LossTable(CANDIDATE_WEIGHTS, 0.40, 0.30),
    )

    assert outcome.status is opt.OptimizationStatus.REJECTED
    assert outcome.activated is False
    assert await opt.load_active_parameters(session, USER, preset="spoken") == tuple(previous.params)
    rows = (await session.execute(select(FsrsParameters).order_by(FsrsParameters.id)))
    stored = list(rows.scalars().all())
    assert len(stored) == 2
    assert [row.is_active for row in stored] == [True, False]
    assert float(stored[1].log_loss) == pytest.approx(0.40), ('the measurement is recorded')


async def test_a_tie_is_not_an_improvement(session: Any) -> None:
    await seed_spoken(session, cards=128, days=(0, 2, 5, 9, 14))
    await seed_active_parameters(session, weights=CANDIDATE_WEIGHTS, log_loss=0.25)
    outcome = await opt.run_optimization(
        session,
        USER,
        "spoken",
        optimizer=CaptureOptimizer(CANDIDATE_WEIGHTS),
        loss_evaluator=LossTable(CANDIDATE_WEIGHTS, 0.25, 0.25),
    )

    assert outcome.status is opt.OptimizationStatus.REJECTED
    assert outcome.candidate_log_loss == pytest.approx(outcome.active_log_loss)
    assert await opt.load_active_parameters(session, USER, preset="spoken") == CANDIDATE_WEIGHTS


async def test_the_first_candidate_is_compared_with_the_library_defaults(session: Any) -> None:
    await seed_spoken(session, cards=128, days=(0, 2, 5, 9, 14))
    evaluator = LossTable(CANDIDATE_WEIGHTS, 0.50, 0.60)
    outcome = await opt.run_optimization(
        session,
        USER,
        "spoken",
        optimizer=CaptureOptimizer(CANDIDATE_WEIGHTS),
        loss_evaluator=evaluator,
    )

    assert outcome.status is opt.OptimizationStatus.ACTIVATED
    assert opt.DEFAULT_WEIGHTS in evaluator.seen, "no active row means the library defaults"
    assert outcome.active_log_loss == pytest.approx(0.60)


# --------------------------------------------------------------------------- #
# History, status, activation and rollback
# --------------------------------------------------------------------------- #
async def test_earlier_versions_are_never_updated(session: Any) -> None:
    cards = await seed_spoken(session, cards=160, days=(0, 2, 5, 9, 14))
    first = await opt.run_optimization(
        session,
        USER,
        "spoken",
        optimizer=CaptureOptimizer(CANDIDATE_WEIGHTS),
        loss_evaluator=LossTable(CANDIDATE_WEIGHTS, 0.20, 0.30),
    )
    assert first.activated is True
    first_row = await session.get(FsrsParameters, first.parameter_id)
    assert first_row is not None
    snapshot = (list(first_row.params), float(first_row.log_loss), int(first_row.n_reviews))

    await add_spoken_reviews(session, cards, days=(21,), offset=0)  # 800 inter-day
    second = await opt.run_optimization(
        session,
        USER,
        "spoken",
        optimizer=CaptureOptimizer(SECOND_CANDIDATE),
        loss_evaluator=LossTable(SECOND_CANDIDATE, 0.15, 0.30),
    )
    assert second.status is opt.OptimizationStatus.ACTIVATED
    await session.refresh(first_row)
    assert (
        list(first_row.params),
        float(first_row.log_loss),
        int(first_row.n_reviews),
    ) == snapshot, "history is immutable"
    assert first_row.is_active is False, "only the pointer changes"


async def test_parameters_status_reports_the_versions_and_the_active_one(session: Any) -> None:
    await seed_spoken(session, cards=128, days=(0, 2, 5, 9, 14))
    outcome = await opt.run_optimization(
        session,
        USER,
        "spoken",
        optimizer=CaptureOptimizer(CANDIDATE_WEIGHTS),
        loss_evaluator=LossTable(CANDIDATE_WEIGHTS, 0.20, 0.30),
    )

    status = await opt.parameters_status(session, USER, "spoken")

    assert status.sufficient_data is True
    assert status.inter_day_reviews == 512
    assert status.versions == 1
    assert status.active is not None and status.active.id == outcome.parameter_id
    assert status.latest is not None and status.latest.is_active is True
    assert status.next_optimization_at == 615
    assert status.reviews_until_next == 103
    payload = status.as_dict()
    assert payload["message_pt"] == "dados suficientes para otimizar"
    assert payload["active"]["params"] == list(CANDIDATE_WEIGHTS)
    assert payload["history"][0]["id"] == outcome.parameter_id


async def test_rollback_deactivates_the_preset_in_one_transaction(session: Any) -> None:
    await seed_spoken(session, cards=128, days=(0, 2, 5, 9, 14))
    outcome = await opt.run_optimization(
        session,
        USER,
        "spoken",
        optimizer=CaptureOptimizer(CANDIDATE_WEIGHTS),
        loss_evaluator=LossTable(CANDIDATE_WEIGHTS, 0.20, 0.30),
    )
    assert await opt.load_active_parameters(session, USER, preset="spoken") == CANDIDATE_WEIGHTS

    rolled = await opt.rollback_parameters(session, USER, "spoken")

    assert rolled.target == opt.FALLBACK_KEPT
    assert rolled.deactivated == 1
    assert rolled.active is None
    assert await opt.load_active_parameters(session, USER, preset="spoken") is None, (
        "the review path is back on the library defaults"
    )
    rows = (await session.execute(select(FsrsParameters))).scalars().all()
    assert [int(row.id) for row in rows] == [outcome.parameter_id], "history is kept"


async def test_rollback_can_reactivate_a_previous_version(session: Any) -> None:
    await seed_spoken(session, cards=128, days=(0, 2, 5, 9, 14))
    old = await seed_active_parameters(session, weights=DEFAULT_PARAMETERS, log_loss=0.30)
    outcome = await opt.run_optimization(
        session,
        USER,
        "spoken",
        optimizer=CaptureOptimizer(CANDIDATE_WEIGHTS),
        loss_evaluator=LossTable(CANDIDATE_WEIGHTS, 0.20, 0.30),
    )
    assert outcome.activated is True

    rolled = await opt.rollback_parameters(
        session, USER, "spoken", to_parameter_id=int(old.id)
    )

    assert rolled.target == "version"
    assert rolled.active is not None and rolled.active.id == int(old.id)
    assert await opt.load_active_parameters(session, USER, preset="spoken") == tuple(old.params)


async def test_activation_refuses_a_row_of_another_user_or_preset(session: Any) -> None:
    foreign = await seed_active_parameters(
        session, user_id=OTHER_USER, weights=DEFAULT_PARAMETERS, log_loss=0.30
    )
    with pytest.raises(opt.ParameterNotFoundError):
        await opt.activate_parameter(session, USER, "spoken", int(foreign.id))
    with pytest.raises(opt.ParameterNotFoundError):
        await opt.activate_parameter(session, OTHER_USER, "words", int(foreign.id))
    with pytest.raises(opt.ParameterNotFoundError):
        await opt.activate_parameter(session, OTHER_USER, "spoken", 999_999)


async def test_the_cli_rollback_is_one_command(
    session: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    await seed_spoken(session, cards=128, days=(0, 2, 5, 9, 14))
    await opt.run_optimization(
        session,
        USER,
        "spoken",
        optimizer=CaptureOptimizer(CANDIDATE_WEIGHTS),
        loss_evaluator=LossTable(CANDIDATE_WEIGHTS, 0.20, 0.30),
    )
    args = opt.build_parser().parse_args(
        ["rollback", "--user-id", str(USER), "--preset", "spoken"]
    )

    code = await opt.dispatch(args, session)

    assert code == 0
    assert await opt.load_active_parameters(session, USER, preset="spoken") is None
    payload = json.loads(capsys.readouterr().out)
    assert payload["target"] == opt.FALLBACK_KEPT
    assert payload["deactivated"] == 1


async def test_the_cli_status_prints_the_panel_model(
    session: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    await seed_spoken(session, cards=10, days=(0, 2, 5))
    args = opt.build_parser().parse_args(
        ["status", "--user-id", str(USER), "--preset", "spoken"]
    )

    code = await opt.dispatch(args, session)

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["sufficient_data"] is False
    assert payload["message_pt"] == "dados insuficientes"
    assert payload["inter_day_reviews"] == 20


async def test_the_cli_activate_restores_a_version(
    session: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    await seed_spoken(session, cards=128, days=(0, 2, 5, 9, 14))
    old = await seed_active_parameters(session, weights=DEFAULT_PARAMETERS, log_loss=0.30)
    await opt.run_optimization(
        session,
        USER,
        "spoken",
        optimizer=CaptureOptimizer(CANDIDATE_WEIGHTS),
        loss_evaluator=LossTable(CANDIDATE_WEIGHTS, 0.20, 0.30),
    )
    args = opt.build_parser().parse_args(
        [
            "activate",
            "--user-id",
            str(USER),
            "--preset",
            "spoken",
            "--parameter-id",
            str(int(old.id)),
        ]
    )

    code = await opt.dispatch(args, session)

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["id"] == int(old.id)
    assert await opt.load_active_parameters(session, USER, preset="spoken") == tuple(old.params)


async def test_the_cli_run_command_optimizes_the_requested_user(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    async def fake_run(session_: Any, users: Any = None, **kwargs: Any) -> opt.WeeklyReport:
        seen["users"] = dict(users or {})
        return opt.WeeklyReport(users=1, outcomes=())

    monkeypatch.setattr(opt, "run_weekly", fake_run)
    args = opt.build_parser().parse_args(
        ["run", "--user-id", str(USER), "--preset", "words"]
    )

    assert await opt.dispatch(args, session) == 0
    assert seen["users"] == {USER: ("words",)}


def test_the_cli_parser_refuses_an_unknown_preset() -> None:
    with pytest.raises(SystemExit):
        opt.build_parser().parse_args(["rollback", "--user-id", "1", "--preset", "cards"])
    with pytest.raises(SystemExit):
        opt.build_parser().parse_args(["reschedule", "--user-id", "1", "--preset", "cards"])
    with pytest.raises(SystemExit):
        opt.build_parser().parse_args(["status"])  # --user-id is required


# --------------------------------------------------------------------------- #
# Failure isolation (the active weights are never corrupted)
# --------------------------------------------------------------------------- #
async def test_an_unavailable_optimizer_keeps_the_library_defaults(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed_spoken(session, cards=128, days=(0, 2, 5, 9, 14))
    monkeypatch.setitem(sys.modules, "fsrs.optimizer", None)

    outcome = await opt.run_optimization(session, USER, "spoken")

    assert outcome.status is opt.OptimizationStatus.OPTIMIZER_UNAVAILABLE
    assert outcome.measured is False
    assert outcome.candidate_source == opt.FALLBACK_SOURCE
    assert outcome.candidate_weights == opt.DEFAULT_WEIGHTS
    assert "fsrs[optimizer]" in str(outcome.reason)
    assert "library defaults" in str(outcome.reason)
    assert (await session.execute(select(FsrsParameters))).scalars().all() == []
    assert await opt.load_active_parameters(session, USER, preset="spoken") is None


async def test_an_unavailable_optimizer_does_not_touch_an_active_version(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed_spoken(session, cards=128, days=(0, 2, 5, 9, 14))
    previous = await seed_active_parameters(session, weights=DEFAULT_PARAMETERS, log_loss=0.30)
    monkeypatch.setitem(sys.modules, "fsrs.optimizer", None)

    outcome = await opt.run_optimization(session, USER, "spoken")

    assert outcome.status is opt.OptimizationStatus.OPTIMIZER_UNAVAILABLE
    await session.refresh(previous)
    assert previous.is_active is True
    assert await opt.load_active_parameters(session, USER, preset="spoken") == tuple(
        previous.params
    )


async def test_the_library_declining_to_fit_is_typed(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed_spoken(session, cards=128, days=(0, 2, 5, 9, 14))
    import fsrs.optimizer as fsrs_optimizer

    fitted: list[int] = []

    class DecliningOptimizer:
        def __init__(self, logs: Sequence[ReviewLog]) -> None:
            self.logs = tuple(logs)

        def compute_optimal_parameters(self) -> list[float]:
            fitted.append(opt.count_inter_day(self.logs))
            return list(DEFAULT_PARAMETERS)

    monkeypatch.setattr(fsrs_optimizer, "Optimizer", DecliningOptimizer)

    outcome = await opt.run_optimization(session, USER, "spoken")

    assert outcome.status is opt.OptimizationStatus.INSUFFICIENT_TRAINING_DATA
    assert "512" in str(outcome.reason)
    assert outcome.training_reviews == 410
    assert fitted == [410], (
        "the library is fitted on the temporal training split, not on the held-out data"
    )
    assert (await session.execute(select(FsrsParameters))).scalars().all() == []


def test_the_library_optimizer_availability_check_is_diagnostic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert isinstance(opt.library_optimizer_available(), bool)
    monkeypatch.setitem(sys.modules, "fsrs.optimizer", None)
    assert opt.library_optimizer_available() is False


async def test_a_crashing_optimizer_is_isolated(session: Any) -> None:
    await seed_spoken(session, cards=128, days=(0, 2, 5, 9, 14))
    previous = await seed_active_parameters(session, weights=DEFAULT_PARAMETERS, log_loss=0.30)

    outcome = await opt.run_optimization(
        session, USER, "spoken", optimizer=exploding_optimizer
    )

    assert outcome.status is opt.OptimizationStatus.OPTIMIZER_FAILED
    assert "RuntimeError" in str(outcome.reason)
    assert outcome.measured is False
    assert (await session.execute(select(FsrsParameters))).scalars().all()[:1] == [previous]
    assert await opt.load_active_parameters(session, USER, preset="spoken") == tuple(previous.params)


async def test_an_invalid_candidate_is_refused(session: Any) -> None:
    await seed_spoken(session, cards=128, days=(0, 2, 5, 9, 14))
    short = list(DEFAULT_PARAMETERS)[:-1]

    outcome = await opt.run_optimization(
        session, USER, "spoken", optimizer=lambda logs: short
    )

    assert outcome.status is opt.OptimizationStatus.INVALID_CANDIDATE
    assert outcome.measured is False
    assert (await session.execute(select(FsrsParameters))).scalars().all() == []


async def test_a_failed_measurement_keeps_the_active_parameters(session: Any) -> None:
    await seed_spoken(session, cards=128, days=(0, 2, 5, 9, 14))
    previous = await seed_active_parameters(session, weights=DEFAULT_PARAMETERS, log_loss=0.30)

    outcome = await opt.run_optimization(
        session,
        USER,
        "spoken",
        optimizer=CaptureOptimizer(CANDIDATE_WEIGHTS),
        loss_evaluator=exploding_evaluator,
    )

    assert outcome.status is opt.OptimizationStatus.MEASUREMENT_FAILED
    assert "RuntimeError" in str(outcome.reason)
    await session.refresh(previous)
    assert previous.is_active is True
    assert (await session.execute(select(FsrsParameters))).scalars().all() == [previous]


async def test_a_failed_weekly_attempt_does_not_block_another_learner(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_run(session_: Any, user_id: int, preset: str, **kwargs: Any) -> Any:
        if user_id == 1:
            raise RuntimeError("one learner's data is broken")
        return opt.OptimizationOutcome(
            user_id=user_id,
            preset=preset,
            status=opt.OptimizationStatus.ACTIVATED,
            inter_day_reviews=512,
            threshold=512,
            activated=True,
        )

    monkeypatch.setattr(opt, "run_optimization", fake_run)
    report = await opt.run_weekly(
        session, users={1: ("spoken",), 2: ("spoken",)}, commit=False
    )

    assert report.users == 2
    assert [outcome.user_id for outcome in report.outcomes] == [1, 2]
    assert report.outcomes[0].status is opt.OptimizationStatus.OPTIMIZER_FAILED
    assert report.outcomes[1].status is opt.OptimizationStatus.ACTIVATED
    assert report.activated == 1


# --------------------------------------------------------------------------- #
# Determinism
# --------------------------------------------------------------------------- #
async def test_the_same_logs_and_seams_produce_the_same_version(session: Any) -> None:
    await seed_spoken(session, user_id=1, cards=128, days=(0, 2, 5, 9, 14))
    await seed_spoken(session, user_id=2, cards=128, days=(0, 2, 5, 9, 14))
    evaluator = LossTable(CANDIDATE_WEIGHTS, 0.20, 0.30)

    first = await opt.run_optimization(
        session, 1, "spoken", optimizer=CaptureOptimizer(), loss_evaluator=evaluator
    )
    second = await opt.run_optimization(
        session, 2, "spoken", optimizer=CaptureOptimizer(), loss_evaluator=evaluator
    )

    assert first.status is opt.OptimizationStatus.ACTIVATED
    assert second.status is opt.OptimizationStatus.ACTIVATED
    rows = (
        (await session.execute(select(FsrsParameters).order_by(FsrsParameters.id)))
        .scalars()
        .all()
    )
    assert [float(weight) for weight in rows[0].params] == [
        float(weight) for weight in rows[1].params
    ]
    assert float(rows[0].log_loss) == pytest.approx(float(rows[1].log_loss))
    assert first.candidate_log_loss == pytest.approx(second.candidate_log_loss)
    assert first.validation_reviews == second.validation_reviews


def test_the_split_and_the_loss_are_pure_functions_of_the_logs() -> None:
    logs = review_logs(cards=5, days=(0, 2, 5, 9, 14))
    split_a = opt.temporal_split(logs)
    split_b = opt.temporal_split(list(reversed(logs)))
    assert split_a == split_b
    assert split_a is not None
    loss_a = opt.evaluate_log_loss(logs, opt.DEFAULT_WEIGHTS, split_a.cutoff)
    loss_b = opt.evaluate_log_loss(list(reversed(logs)), opt.DEFAULT_WEIGHTS, split_a.cutoff)
    assert loss_a == loss_b


# --------------------------------------------------------------------------- #
# Words preset separation (ADR-011)
# --------------------------------------------------------------------------- #
async def test_the_words_preset_trains_only_on_word_logs(session: Any) -> None:
    spoken_cards = await seed_spoken(session, cards=128, days=(0, 2, 5, 9, 14))
    words = await seed_words(session, words=128, days=(0, 2, 5, 9, 14))
    captured = CaptureOptimizer(CANDIDATE_WEIGHTS)

    outcome = await opt.run_optimization(
        session,
        USER,
        "words",
        optimizer=captured,
        loss_evaluator=LossTable(CANDIDATE_WEIGHTS, 0.20, 0.30),
    )

    assert outcome.status is opt.OptimizationStatus.ACTIVATED
    trained_ids = {log.card_id for batch in captured.seen for log in batch}
    assert trained_ids == {card_id_for(word.id) for word in words}
    assert trained_ids.isdisjoint({card_id_for(card.id) for card in spoken_cards})
    [row] = (await session.execute(select(FsrsParameters))).scalars().all()
    assert row.preset == "words"
    assert await opt.load_active_parameters(session, USER, preset="words") == CANDIDATE_WEIGHTS
    assert await opt.load_active_parameters(session, USER, preset="spoken") is None


async def test_both_presets_have_their_own_active_version(session: Any) -> None:
    await seed_spoken(session, cards=128, days=(0, 2, 5, 9, 14))
    await seed_words(session, words=128, days=(0, 2, 5, 9, 14))
    spoken_outcome = await opt.run_optimization(
        session,
        USER,
        "spoken",
        optimizer=CaptureOptimizer(CANDIDATE_WEIGHTS),
        loss_evaluator=LossTable(CANDIDATE_WEIGHTS, 0.20, 0.30),
    )
    words_outcome = await opt.run_optimization(
        session,
        USER,
        "words",
        optimizer=CaptureOptimizer(SECOND_CANDIDATE),
        loss_evaluator=LossTable(SECOND_CANDIDATE, 0.18, 0.30),
    )

    assert spoken_outcome.activated is True
    assert words_outcome.activated is True
    assert await opt.load_active_parameters(session, USER, preset="spoken") == CANDIDATE_WEIGHTS
    assert await opt.load_active_parameters(session, USER, preset="words") == SECOND_CANDIDATE
    rows = (
        (await session.execute(select(FsrsParameters).order_by(FsrsParameters.id)))
        .scalars()
        .all()
    )
    assert [(row.preset, row.is_active) for row in rows] == [
        ("spoken", True),
        ("words", True),
    ]


# --------------------------------------------------------------------------- #
# Worker entrypoint
# --------------------------------------------------------------------------- #
async def test_the_worker_ignores_an_unexpected_event() -> None:
    report = await opt.handle(
        Envelope(id="1", event="review.logged", key="1", payload={"log_id": 1})
    )
    assert report.users == 0
    assert report.outcomes == ()


async def test_the_worker_consumes_weekly_tick(
    session: Any, monkeypatch: pytest.MonkeyPatch, patched_scope: None
) -> None:
    await seed_spoken(session, cards=1, days=(0, 2))

    async def fake_run(session_: Any, user_id: int, preset: str, **kwargs: Any) -> Any:
        return opt.OptimizationOutcome(
            user_id=user_id,
            preset=preset,
            status=opt.OptimizationStatus.ACTIVATED,
            inter_day_reviews=512,
            threshold=512,
            activated=True,
        )

    monkeypatch.setattr(opt, "run_optimization", fake_run)
    envelope = Envelope(
        id="1",
        event="weekly.tick",
        key="2026-12-01",
        payload={"week_start": "2026-12-01"},
    )

    report = await opt.handle(envelope)

    assert report.users == 1
    assert [outcome.preset for outcome in report.outcomes] == ["spoken"]
    assert report.activated == 1
    assert report.counts == {"activated": 1}


async def test_the_weekly_report_is_serialisable(session: Any) -> None:
    await seed_spoken(session, cards=128, days=(0, 2, 5, 9, 14))
    report = await opt.run_weekly(
        session,
        users={USER: ("spoken",)},
        optimizer=CaptureOptimizer(CANDIDATE_WEIGHTS),
        loss_evaluator=LossTable(CANDIDATE_WEIGHTS, 0.20, 0.30),
        commit=False,
    )
    payload = report.as_dict()
    assert payload["users"] == 1
    assert payload["activated"] == 1
    assert payload["counts"] == {"activated": 1}
    assert payload["outcomes"][0]["status"] == "activated"
    json.dumps(payload)


async def test_the_weekly_job_iterates_users_and_presets_from_the_logs(session: Any) -> None:
    await seed_spoken(session, user_id=1, cards=128, days=(0, 2, 5, 9, 14))
    await seed_words(session, user_id=2, words=128, days=(0, 2, 5, 9, 14))

    report = await opt.run_weekly(
        session,
        optimizer=CaptureOptimizer(CANDIDATE_WEIGHTS),
        loss_evaluator=LossTable(CANDIDATE_WEIGHTS, 0.20, 0.30),
        commit=False,
    )

    assert report.users == 2
    assert [(outcome.user_id, outcome.preset) for outcome in report.outcomes] == [
        (1, "spoken"),
        (2, "words"),
    ]
    assert report.activated == 2
    rows = (
        (await session.execute(select(FsrsParameters).order_by(FsrsParameters.id)))
        .scalars()
        .all()
    )
    assert [(row.user_id, row.preset, row.is_active) for row in rows] == [
        (1, "spoken", True),
        (2, "words", True),
    ]


# --------------------------------------------------------------------------- #
# The training data is read-only (the review logs stay append-only)
# --------------------------------------------------------------------------- #
async def test_the_optimizer_never_mutates_the_review_logs(session: Any, engine: Any) -> None:
    await seed_spoken(session, cards=128, days=(0, 2, 5, 9, 14))
    statements: list[str] = []

    def capture(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", capture)
    try:
        await opt.run_optimization(
            session,
            USER,
            "spoken",
            optimizer=CaptureOptimizer(CANDIDATE_WEIGHTS),
            loss_evaluator=LossTable(CANDIDATE_WEIGHTS, 0.20, 0.30),
        )
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", capture)

    touching = [statement for statement in statements if "spoken_review_logs" in statement]
    assert touching, "the optimizer reads the review log"
    assert all(statement.lstrip().upper().startswith("SELECT") for statement in touching)
    assert all(statement.strip().upper()[:6] != "UPDATE" for statement in touching)


def test_the_train_seam_accepts_a_fake_optimizer() -> None:
    logs = review_logs()
    candidate = opt.compute_candidate(logs, optimizer=lambda batch: CANDIDATE_WEIGHTS)
    assert candidate.source == opt.INJECTED_SOURCE
    assert candidate.weights == CANDIDATE_WEIGHTS
    assert candidate.measured is True


def test_the_optimizer_publishes_no_event() -> None:
    # The output of the job is the versioned database row; the canonical event
    # contract has no optimizer event (publishing an unknown one raises on the bus),
    # and this module never announces anything.
    contract = yaml.safe_load(
        (REPO_ROOT / "packages" / "contracts" / "events.yaml").read_text(encoding="utf-8")
    )
    for name in contract["events"]:
        assert "optimiz" not in name and "fsrs" not in name


# --------------------------------------------------------------------------- #
# Rescheduling on activation (issue #19)
# --------------------------------------------------------------------------- #
#: A candidate that changes a weight the Good reviews actually use: the initial
#: stability of Good is ``parameters[2]``, so 10.0 (inside the library bounds)
#: differs from the 2.3065 default and every replayed stability/interval changes.
GOOD_WEIGHTS: tuple[float, ...] = tuple(
    [DEFAULT_PARAMETERS[0], DEFAULT_PARAMETERS[1], 10.0, *DEFAULT_PARAMETERS[3:]]
)


async def stored_spoken_logs(session: Any, card: SpokenCard) -> list[SpokenReviewLog]:
    """The card's append-only logs, oldest first (as the review path wrote them)."""
    statement = (
        select(SpokenReviewLog)
        .where(SpokenReviewLog.card_id == card.id)
        .order_by(SpokenReviewLog.review_datetime_utc, SpokenReviewLog.id)
    )
    return list((await session.execute(statement)).scalars().all())


async def stored_word_logs(session: Any, word: Word) -> list[WordReviewLog]:
    """The word's append-only logs, oldest first."""
    statement = (
        select(WordReviewLog)
        .where(WordReviewLog.word_id == word.id)
        .order_by(WordReviewLog.review_datetime_utc, WordReviewLog.id)
    )
    return list((await session.execute(statement)).scalars().all())


def replay_spoken(
    logs: Sequence[SpokenReviewLog],
    weights: Sequence[float] = DEFAULT_PARAMETERS,
    *,
    retention: float = 0.90,
) -> Card:
    """Replay one card exactly like the seam: production steps, fuzzing off."""
    fsrs_logs = [
        srs_scheduler.to_review_log(row.card_id, int(row.rating), row.review_datetime_utc)
        for row in logs
    ]
    engine = srs_scheduler.build_replay_scheduler(weights, desired_retention=retention)
    return engine.reschedule_card(Card(card_id=card_id_for(logs[0].card_id)), fsrs_logs)


def replay_word(
    logs: Sequence[WordReviewLog], weights: Sequence[float] = DEFAULT_PARAMETERS
) -> Card:
    """Replay one word exactly like the seam: production steps, fuzzing off."""
    fsrs_logs = [
        srs_scheduler.to_review_log(row.word_id, int(row.rating), row.review_datetime_utc)
        for row in logs
    ]
    engine = srs_scheduler.build_replay_scheduler(weights)
    return engine.reschedule_card(Card(card_id=card_id_for(logs[0].word_id)), fsrs_logs)


async def materialise_spoken_state(
    session: Any,
    card: SpokenCard,
    *,
    weights: Sequence[float] = DEFAULT_PARAMETERS,
    retention: float = 0.90,
) -> Card:
    """Store the state the review path would have produced under ``weights``."""
    scheduled = replay_spoken(
        await stored_spoken_logs(session, card), weights, retention=retention
    )
    store_state(card, scheduled)
    await session.flush()
    return scheduled


async def materialise_word_state(
    session: Any, word: Word, *, weights: Sequence[float] = DEFAULT_PARAMETERS
) -> Card:
    """Store the state the word game would have produced under ``weights``."""
    scheduled = replay_word(await stored_word_logs(session, word), weights)
    store_word_card(word, scheduled)
    await session.flush()
    return scheduled


def state_snapshot(row: Any) -> tuple[dict[str, Any], Any]:
    """The persisted scheduling state of a card/word, for before/after assertions."""
    return (
        dict(row.fsrs_state_json or {}),
        as_utc(row.due_at) if row.due_at is not None else None,
    )


async def promote_with_good_weights(session: Any, preset: str = "spoken") -> Any:
    """Run one attempt whose deterministic fakes promote ``GOOD_WEIGHTS``."""
    return await opt.run_optimization(
        session,
        USER,
        preset,
        optimizer=CaptureOptimizer(GOOD_WEIGHTS),
        loss_evaluator=LossTable(GOOD_WEIGHTS, 0.20, 0.30),
    )


async def test_activation_reschedules_the_cards_under_the_promoted_weights(
    session: Any,
) -> None:
    cards = await seed_spoken(session, cards=128, days=(0, 2, 5, 9, 14))
    target = cards[0]
    logs = await stored_spoken_logs(session, target)
    old = await materialise_spoken_state(session, target)

    outcome = await promote_with_good_weights(session)

    assert outcome.status is opt.OptimizationStatus.ACTIVATED
    report = outcome.reschedule
    assert report is not None
    assert (report.scanned, report.rescheduled, report.skipped, report.failed) == (1, 1, 0, 0)
    assert report.as_dict()["rescheduled"] == 1
    assert outcome.as_dict()["reschedule"]["rescheduled"] == 1

    expected = replay_spoken(logs, GOOD_WEIGHTS)
    assert expected.stability != pytest.approx(old.stability), "the new weights replay"
    assert expected.due != old.due, "the whole preset's due grid moves"

    await session.refresh(target)
    assert target.fsrs_state_json["stability"] == pytest.approx(expected.stability)
    assert target.fsrs_state_json["difficulty"] == pytest.approx(expected.difficulty)
    assert as_utc(target.due_at) == expected.due
    assert parse_utc(target.fsrs_state_json["due"]) == expected.due
    assert target.status == "active", "rescheduling never changes the status"
    assert target.tags == [], "rescheduling never changes the tags"


async def test_activation_only_replays_the_target_user_and_preset(session: Any) -> None:
    target_cards = await seed_spoken(session, user_id=USER, cards=128, days=(0, 2, 5, 9, 14))
    target = target_cards[0]
    await materialise_spoken_state(session, target)
    foreign_cards = await seed_spoken(
        session, user_id=OTHER_USER, cards=2, days=(0, 2, 5, 9, 14)
    )
    foreign = foreign_cards[0]
    await materialise_spoken_state(session, foreign)
    [word] = await seed_words(session, user_id=USER, words=1, days=(0, 2, 5, 9, 14))
    await materialise_word_state(session, word)
    foreign_before = state_snapshot(foreign)
    word_before = state_snapshot(word)

    outcome = await promote_with_good_weights(session)

    assert outcome.reschedule is not None
    assert outcome.reschedule.scanned == 1, "the spoken preset of the target user only"
    expected = replay_spoken(await stored_spoken_logs(session, target), GOOD_WEIGHTS)
    await session.refresh(target)
    await session.refresh(foreign)
    await session.refresh(word)
    assert target.fsrs_state_json["stability"] == pytest.approx(expected.stability)
    assert state_snapshot(foreign) == foreign_before, "another learner is untouched"
    assert state_snapshot(word) == word_before, "the words preset is untouched"


async def test_the_words_preset_is_rescheduled_with_its_own_weights(session: Any) -> None:
    words = await seed_words(session, words=128, days=(0, 2, 5, 9, 14))
    target = words[0]
    logs = await stored_word_logs(session, target)
    old = await materialise_word_state(session, target)

    outcome = await promote_with_good_weights(session, "words")

    assert outcome.status is opt.OptimizationStatus.ACTIVATED
    report = outcome.reschedule
    assert report is not None
    assert (report.scanned, report.rescheduled, report.failed) == (1, 1, 0)
    expected = replay_word(logs, GOOD_WEIGHTS)
    assert expected.stability != pytest.approx(old.stability)
    await session.refresh(target)
    assert target.fsrs_state_json["stability"] == pytest.approx(expected.stability)
    assert as_utc(target.due_at) == expected.due
    assert await opt.load_active_parameters(session, USER, preset="spoken") is None


async def test_a_card_without_review_logs_is_skipped_and_kept(session: Any) -> None:
    await seed_spoken(session, cards=128, days=(0, 2, 5, 9, 14))
    orphan = SpokenCard(
        user_id=USER,
        source="manual",
        prompt_cue="pista",
        target_sentence="I would push back.",
        status="active",
        desired_retention=0.90,
    )
    session.add(orphan)
    await session.flush()
    store_state(orphan, new_card(orphan.id, now=NOW))
    await session.flush()
    before = state_snapshot(orphan)

    outcome = await promote_with_good_weights(session)

    report = outcome.reschedule
    assert report is not None
    assert (report.scanned, report.rescheduled, report.skipped, report.failed) == (1, 0, 1, 0)
    assert report.reasons == {reschedule_module.REASON_NO_LOGS: 1}
    await session.refresh(orphan)
    assert state_snapshot(orphan) == before, "the state cannot be derived from nothing"


async def test_a_corrupt_card_fails_alone_and_the_activation_stands(session: Any) -> None:
    cards = await seed_spoken(session, cards=128, days=(0, 2, 5, 9, 14))
    good, corrupt = cards[0], cards[1]
    await materialise_spoken_state(session, good)
    logs = await stored_spoken_logs(session, good)
    corrupt.fsrs_state_json = {"card_id": 7}
    corrupt.due_at = NOW
    await session.flush()

    outcome = await promote_with_good_weights(session)

    assert outcome.status is opt.OptimizationStatus.ACTIVATED
    report = outcome.reschedule
    assert report is not None
    assert report.rescheduled == 1
    assert report.failed == 1
    assert report.reasons == {reschedule_module.REASON_INVALID_CARD_STATE: 1}
    await session.refresh(corrupt)
    assert corrupt.fsrs_state_json == {"card_id": 7}, "the unreadable row is untouched"
    await session.refresh(good)
    assert good.fsrs_state_json["stability"] == pytest.approx(
        replay_spoken(logs, GOOD_WEIGHTS).stability
    )


async def test_activate_parameter_reschedules_with_the_activated_version(session: Any) -> None:
    [card] = await seed_spoken(session, cards=1, days=(0, 2, 5, 9, 14))
    logs = await stored_spoken_logs(session, card)
    await materialise_spoken_state(session, card)
    version = FsrsParameters(
        user_id=USER,
        preset="spoken",
        params=list(GOOD_WEIGHTS),
        log_loss=0.20,
        n_reviews=100,
        is_active=False,
    )
    session.add(version)
    await session.flush()

    record = await opt.activate_parameter(session, USER, "spoken", int(version.id))

    assert record.reschedule is not None
    assert record.reschedule.rescheduled == 1
    assert record.as_dict()["reschedule"]["rescheduled"] == 1
    expected = replay_spoken(logs, GOOD_WEIGHTS)
    await session.refresh(card)
    assert card.fsrs_state_json["stability"] == pytest.approx(expected.stability)
    assert await opt.load_active_parameters(session, USER, preset="spoken") == GOOD_WEIGHTS


async def test_rollback_to_the_library_defaults_reschedules_the_cards(session: Any) -> None:
    [card] = await seed_spoken(session, cards=1, days=(0, 2, 5, 9, 14))
    logs = await stored_spoken_logs(session, card)
    await materialise_spoken_state(session, card, weights=GOOD_WEIGHTS)
    await seed_active_parameters(session, weights=GOOD_WEIGHTS)

    outcome = await opt.rollback_parameters(session, USER, "spoken")

    assert outcome.target == opt.FALLBACK_KEPT
    assert outcome.active is None
    assert outcome.reschedule is not None and outcome.reschedule.rescheduled == 1
    assert outcome.as_dict()["reschedule"]["rescheduled"] == 1
    expected = replay_spoken(logs, DEFAULT_PARAMETERS)
    await session.refresh(card)
    assert card.fsrs_state_json["stability"] == pytest.approx(expected.stability)
    assert await opt.load_active_parameters(session, USER, preset="spoken") is None


async def test_rollback_to_a_version_reschedules_with_that_version(session: Any) -> None:
    [card] = await seed_spoken(session, cards=1, days=(0, 2, 5, 9, 14))
    logs = await stored_spoken_logs(session, card)
    await materialise_spoken_state(session, card, weights=GOOD_WEIGHTS)
    old = await seed_active_parameters(session, weights=DEFAULT_PARAMETERS, log_loss=0.30)
    await seed_active_parameters(session, weights=GOOD_WEIGHTS, log_loss=0.20)

    rolled = await opt.rollback_parameters(
        session, USER, "spoken", to_parameter_id=int(old.id)
    )

    assert rolled.target == "version"
    assert rolled.active is not None and rolled.active.id == int(old.id)
    assert rolled.reschedule is not None and rolled.reschedule.rescheduled == 1
    expected = replay_spoken(logs, DEFAULT_PARAMETERS)
    await session.refresh(card)
    assert card.fsrs_state_json["stability"] == pytest.approx(expected.stability)


async def test_the_cli_reschedule_dry_run_reports_without_writing(
    session: Any, engine: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    [card] = await seed_spoken(session, cards=1, days=(0, 2, 5, 9, 14))
    await materialise_spoken_state(session, card)
    await seed_active_parameters(session, weights=GOOD_WEIGHTS)
    before = state_snapshot(card)
    statements: list[str] = []

    def capture(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", capture)
    try:
        args = opt.build_parser().parse_args(
            ["reschedule", "--user-id", str(USER), "--preset", "spoken", "--dry-run"]
        )
        assert await opt.dispatch(args, session) == 0
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", capture)

    payload = json.loads(capsys.readouterr().out)
    assert payload["dry_run"] is True
    assert (payload["scanned"], payload["rescheduled"]) == (1, 1)
    assert payload["weights"] == [float(weight) for weight in GOOD_WEIGHTS]
    mutations = [
        statement
        for statement in statements
        if "spoken_cards" in statement
        and statement.lstrip().upper().split()[0] in {"UPDATE", "INSERT", "DELETE"}
    ]
    assert mutations == [], "a dry run writes nothing"
    await session.refresh(card)
    assert state_snapshot(card) == before


async def test_the_cli_reschedule_applies_the_active_weights(
    session: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    [card] = await seed_spoken(session, cards=1, days=(0, 2, 5, 9, 14))
    logs = await stored_spoken_logs(session, card)
    await materialise_spoken_state(session, card)
    await seed_active_parameters(session, weights=GOOD_WEIGHTS)

    args = opt.build_parser().parse_args(
        ["reschedule", "--user-id", str(USER), "--preset", "spoken"]
    )
    assert await opt.dispatch(args, session) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["dry_run"] is False
    assert payload["rescheduled"] == 1
    expected = replay_spoken(logs, GOOD_WEIGHTS)
    await session.refresh(card)
    assert card.fsrs_state_json["stability"] == pytest.approx(expected.stability)
    assert await opt.load_active_parameters(session, USER, preset="spoken") == GOOD_WEIGHTS, (
        "the CLI never activates anything: it applies the version already active"
    )

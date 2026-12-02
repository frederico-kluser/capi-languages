"""Tests for the CEFR evolution job and the mastery gates (ROADMAP §7 T7.2).

The suite is offline: no provider, no network, a SQLite ``ep`` schema and the
deterministic ``FakeRouter``.  It covers the five acceptance criteria of the
task:

* the weekly snapshot writes every axis of ``ep.cefr_snapshots`` and the math of
  both rubric sources (Speechace band when enabled, measured rubric otherwise);
* the PB→EN interference index table cases (weights by detect class, mastery
  attenuation, normalisation per 100 spoken words, refusals);
* the mastery gates: N consistent demonstrations, thresholds, streak reset and
  the two additive upstream seams (unit competency and level advance), with the
  upstream behaviour preserved when the gate is off;
* idempotency/uniqueness of ``UNIQUE (user_id, week_start)`` and the refusals
  (no learner evidence, uncited examiner bands → no row);
* the historical CSV export and the ``weekly.tick`` worker seam.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

REPO_ROOT = Path(__file__).resolve().parents[2]
ROUTER_PACKAGE = REPO_ROOT / "packages" / "llm_router"
if str(ROUTER_PACKAGE) not in sys.path:
    sys.path.insert(0, str(ROUTER_PACKAGE))

from app.ext.cefr import gates, index, snapshot  # noqa: E402
from app.ext.core import config as ext_config  # noqa: E402
from app.ext.db import repo  # noqa: E402
from app.ext.db.models import (  # noqa: E402
    ErrorNode,
    ProviderUsage,
    Utterance,
    VoiceSession,
)
from app.ext.events import Envelope  # noqa: E402
from app.ext.workers.__main__ import GROUPS  # noqa: E402
from llm_router import FakeRouter  # noqa: E402

WEEK = date(2026, 11, 30)  # a Monday
AT = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)  # inside the week
OUTSIDE = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)  # the previous week
USER = 7
OTHER_USER = 8
PROFILE = "diagnostic_frontier"
VERBATIM = "we need to ship the build to the client before the demo"
WORDS = len(VERBATIM.split())


# --------------------------------------------------------------------------- #
# Fixtures and builders
# --------------------------------------------------------------------------- #
def flags_with(**blocks: Any) -> dict[str, Any]:
    """A minimal ``flags.yaml`` document with the given top-level blocks."""
    return {"active_profile": "elite", **blocks}


def patch_flags(monkeypatch: pytest.MonkeyPatch, data: dict[str, Any]) -> None:
    """Pin ``ext_config.flags`` for the duration of one test."""
    payload = dict(data)

    def fake_flags() -> dict[str, Any]:
        return payload

    fake_flags.cache_clear = lambda: None  # type: ignore[attr-defined]
    monkeypatch.setattr(ext_config, "flags", fake_flags)


def fixed_scope(session: Any) -> Any:
    """A transaction context over the test session (no commit of its own)."""

    @asynccontextmanager
    async def scope() -> AsyncIterator[Any]:
        yield session

    return scope


def committing_scope(session: Any) -> Any:
    """A ``session_scope`` stand-in for the worker (commits like production)."""

    @asynccontextmanager
    async def scope() -> AsyncIterator[Any]:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        await session.commit()

    return scope


async def make_voice(
    session: Any, *, user_id: int = USER, at: datetime = AT
) -> VoiceSession:
    return await repo.create_voice_session(
        session, user_id=user_id, kind="conversation", started_at=at
    )


def azure_evidence(utterance_id: str, **scores: float) -> dict[str, Any]:
    """A canonical ``acoustic_evidence`` payload measured by Azure (T5.1)."""
    overall = {
        "accuracy_score": 88.0,
        "fluency_score": 82.0,
        "completeness_score": 95.0,
        "prosody_score": 80.0,
        "pron_score": 85.0,
        "cefr_score": None,
        "expected_score": None,
    }
    overall.update(scores)
    return {
        "engine": "azure",
        "utterance_id": utterance_id,
        "mode": "spontaneous",
        "reference_text": VERBATIM,
        "audio_duration_ms": 4000,
        "overall": overall,
        "words": [],
        "deviations": [],
    }


async def add_learner_turn(
    session: Any,
    voice: VoiceSession,
    turn_index: int,
    *,
    user_id: int = USER,
    speaker: str = "learner",
    verbatim: str | None = VERBATIM,
    words: int = WORDS,
    fillers: int = 1,
    duration_ms: int = 4000,
    wpm: float | None = 120.0,
    mean_length_run: float | None = 8.0,
    azure: dict[str, Any] | None = None,
    speechace: dict[str, Any] | None = None,
    at: datetime = AT,
) -> Utterance:
    """One ``ep.utterances`` row with the measured metrics the snapshot reads."""
    words_json: dict[str, Any] = {
        "metrics": {
            "words": words,
            "fillers": fillers,
            "duration_ms": float(duration_ms),
            "wpm": wpm,
            "mean_length_run": mean_length_run,
        }
    }
    return await repo.append_utterance(
        session,
        session_id=voice.id,
        user_id=user_id,
        turn_index=turn_index,
        speaker=speaker,
        duration_ms=duration_ms,
        transcript_verbatim=verbatim,
        words_json=words_json,
        filler_count=fillers,
        wpm=wpm,
        mean_length_run=mean_length_run,
        azure_capt_json=azure,
        speechace_json=speechace,
        created_at=at,
    )


async def add_azure(
    session: Any, utterance: Utterance, **scores: float
) -> Utterance:
    """Attach measured Azure evidence to an existing turn (T5.1 column)."""
    utterance.azure_capt_json = azure_evidence(str(utterance.id), **scores)
    await session.flush()
    return utterance


async def add_error_node(
    session: Any,
    *,
    user_id: int = USER,
    taxonomy: str = "vowel_collapse",
    pattern_key: str = "ship",
    recurrence: int = 3,
    mastery: float = 0.2,
    at: datetime = AT,
) -> ErrorNode:
    node = ErrorNode(
        user_id=user_id,
        taxonomy=taxonomy,
        pattern_key=pattern_key,
        description=f"{taxonomy} in {pattern_key}",
        recurrence_count=recurrence,
        ewma_mastery=mastery,
        first_seen_at=at,
        last_seen_at=at,
    )
    session.add(node)
    await session.flush()
    return node


def speechace_sidecar(band: str) -> dict[str, Any]:
    return {"engine": "speechace", "model": "v9", "cefr_score": band}


def full_assessment(
    utterance_ids: Sequence[str],
    *,
    bands: dict[str, str] | None = None,
    quote: str = "we need to ship the build",
) -> dict[str, Any]:
    """A complete examiner answer with a verbatim citation on every criterion."""
    resolved = {criterion: "B2" for criterion in snapshot.RUBRIC_CRITERIA}
    resolved.update(bands or {})
    return {
        "criteria": {
            criterion: {
                "band": band,
                "citations": [
                    {"utterance_id": utterance_id, "quote": quote}
                    for utterance_id in utterance_ids[:1]
                ],
            }
            for criterion, band in resolved.items()
        }
    }


async def seed_learner_week(
    session: Any,
    *,
    user_id: int = USER,
    at: datetime = AT,
    azure_scores: dict[str, float] | None = None,
    speechace_band: str | None = None,
    with_error_node: bool = True,
) -> tuple[VoiceSession, Utterance]:
    """A minimal but complete week: one measured learner turn (+ one error node)."""
    voice = await make_voice(session, user_id=user_id, at=at)
    turn = await add_learner_turn(session, voice, 0, user_id=user_id, at=at)
    if azure_scores is not None:
        await add_azure(session, turn, **azure_scores)
    if speechace_band is not None:
        turn.speechace_json = speechace_sidecar(speechace_band)
        await session.flush()
    if with_error_node:
        await add_error_node(session, user_id=user_id, at=at)
    await session.commit()
    return voice, turn


def make_evidence(**overrides: Any) -> snapshot.WeekEvidence:
    """A hand-built ``WeekEvidence`` for the pure rubric math."""
    acoustic = {"accuracy_score": 88.0, "pron_score": 85.0, "prosody_score": 80.0}
    sample = snapshot.UtteranceSample(
        utterance_id="11111111-1111-1111-1111-111111111111",
        verbatim=VERBATIM,
        words=WORDS,
        fillers=1,
        at=AT,
        duration_ms=4000.0,
        wpm=120.0,
        mean_length_run=8.0,
        acoustic=acoustic,
    )
    defaults: dict[str, Any] = {
        "user_id": USER,
        "week_start": WEEK,
        "samples": (sample,),
        "spoken_words": WORDS,
        "fillers": 1,
        "duration_ms": 4000.0,
        "wpm": 120.0,
        "mean_length_run": 8.0,
        "filler_rate_per_100w": round(100.0 * 1 / WORDS, 2),
        "acoustic": acoustic,
        "speechace_bands": (),
        "error_observations": (),
        "interference": index.interference_index([], spoken_words=WORDS),
    }
    defaults.update(overrides)
    return snapshot.WeekEvidence(**defaults)


def make_assessment(**bands: str) -> snapshot.RubricAssessment:
    resolved = {criterion: "B2" for criterion in snapshot.RUBRIC_CRITERIA}
    resolved.update(bands)
    return snapshot.RubricAssessment(bands=resolved)


# --------------------------------------------------------------------------- #
# PB→EN interference index (index.py)
# --------------------------------------------------------------------------- #
def test_taxonomy_weights_follow_the_canonical_detect_class() -> None:
    weights = index.taxonomy_weights(flags_with())
    assert weights["pb_epenthesis"] == 1.0
    assert weights["stress_timing"] == 0.9
    assert weights["collocation_gap"] == 0.8
    assert weights["pragmatic_hedging"] == 0.6
    assert set(weights) == set(index.TAXONOMIES)


def test_taxonomy_weights_accept_a_partial_override() -> None:
    weights = index.taxonomy_weights(
        flags_with(cefr={"interference_weights": {"vowel_collapse": 2.5}})
    )
    assert weights["vowel_collapse"] == 2.5
    assert weights["pb_epenthesis"] == 1.0


def test_taxonomy_weights_reject_an_unknown_taxonomy() -> None:
    with pytest.raises(index.InterferenceError):
        index.taxonomy_weights(flags_with(cefr={"interference_weights": {"german": 1.0}}))


def test_taxonomy_weights_reject_a_non_positive_weight() -> None:
    for value in (0, -1.0, "high", True):
        with pytest.raises(index.InterferenceError):
            index.taxonomy_weights(
                flags_with(cefr={"interference_weights": {"vowel_collapse": value}})
            )


def test_index_table_case_of_two_taxonomies() -> None:
    observations = [
        index.ErrorObservation("vowel_collapse", recurrence_count=5, ewma_mastery=0.2),
        index.ErrorObservation("pragmatic_hedging", recurrence_count=2, ewma_mastery=0.0),
    ]
    result = index.interference_index(observations, spoken_words=100)
    # 100 * (1.0 * 5 * 0.8 + 0.6 * 2 * 1.0) / 100
    assert result.index == pytest.approx(5.2)
    assert result.weighted_recurrence == pytest.approx(5.2)


def test_index_mastered_nodes_stop_contributing() -> None:
    observations = [index.ErrorObservation("vowel_collapse", 10, 1.0)]
    assert index.interference_index(observations, spoken_words=50).index == 0.0


def test_index_clamps_mastery_to_the_unit_interval() -> None:
    above = index.interference_index(
        [index.ErrorObservation("vowel_collapse", 4, 1.5)], spoken_words=100
    )
    below = index.interference_index(
        [index.ErrorObservation("vowel_collapse", 4, -1.0)], spoken_words=100
    )
    assert above.index == 0.0
    assert below.index == pytest.approx(4.0)


def test_index_is_normalised_per_100_spoken_words() -> None:
    observations = [index.ErrorObservation("vowel_collapse", 4, 0.0)]
    wide = index.interference_index(observations, spoken_words=200)
    narrow = index.interference_index(observations, spoken_words=100)
    assert wide.index == pytest.approx(2.0)
    assert narrow.index == pytest.approx(4.0)


def test_index_without_spoken_words_is_not_computed() -> None:
    result = index.interference_index(
        [index.ErrorObservation("vowel_collapse", 4, 0.0)], spoken_words=0
    )
    assert result.index is None
    assert result.weighted_recurrence == 4.0


def test_index_without_observed_errors_is_zero() -> None:
    result = index.interference_index([], spoken_words=80)
    assert result.index == 0.0


def test_index_rejects_an_unknown_taxonomy() -> None:
    with pytest.raises(index.InterferenceError):
        index.interference_index(
            [index.ErrorObservation("german_interference", 1)], spoken_words=10
        )


def test_index_clamps_negative_recurrence_and_is_capped() -> None:
    negative = index.interference_index(
        [index.ErrorObservation("vowel_collapse", -3, 0.0)], spoken_words=100
    )
    assert negative.index == 0.0
    capped = index.interference_index(
        [index.ErrorObservation("vowel_collapse", 10_000, 0.0)], spoken_words=1
    )
    assert capped.index == index.MAX_INDEX


def test_index_breakdown_lists_the_eight_taxonomies() -> None:
    result = index.interference_index(
        [index.ErrorObservation("stress_timing", 2, 0.0)], spoken_words=10
    )
    payload = result.as_dict()
    assert payload["pb_interference_index"] == pytest.approx(18.0)
    assert len(payload["taxonomies"]) == 8
    by_taxonomy = {item["taxonomy"]: item for item in payload["taxonomies"]}
    assert by_taxonomy["stress_timing"]["weighted"] == pytest.approx(1.8)


def test_error_observation_from_row_mapping_and_object() -> None:
    from_mapping = index.ErrorObservation.from_row(
        {"taxonomy": "vowel_collapse", "recurrence_count": 4, "ewma_mastery": 0.5}
    )
    from_object = index.ErrorObservation.from_row(
        SimpleNamespace(taxonomy="vowel_collapse", recurrence_count=4, ewma_mastery=0.5)
    )
    assert from_mapping == from_object == index.ErrorObservation("vowel_collapse", 4, 0.5)


# --------------------------------------------------------------------------- #
# Mastery gates (gates.py)
# --------------------------------------------------------------------------- #
def test_gate_config_falls_back_to_the_documented_defaults() -> None:
    config = gates.load_gate_config(flags_with())
    assert config.enabled is False
    assert config.unit == gates.GatePolicy(min_demonstrations=3, threshold=0.80)
    assert config.level == gates.GatePolicy(min_demonstrations=3, threshold=0.75)


def test_gate_config_reads_the_flags_block() -> None:
    config = gates.load_gate_config(
        flags_with(
            cefr={
                "gates": {
                    "enabled": True,
                    "unit": {"min_demonstrations": 4, "threshold": 0.9},
                    "level": {"min_demonstrations": 2, "threshold": 0.6},
                }
            }
        )
    )
    assert config.enabled is True
    assert config.unit.min_demonstrations == 4
    assert config.unit.threshold == 0.9
    assert config.level.min_demonstrations == 2


@pytest.mark.parametrize("value", [1, "yes", None])
def test_gate_config_rejects_a_non_boolean_switch(value: Any) -> None:
    with pytest.raises(gates.GateConfigError):
        gates.load_gate_config(flags_with(cefr={"gates": {"enabled": value}}))


@pytest.mark.parametrize(
    "unit",
    [
        {"min_demonstrations": 0},
        {"min_demonstrations": True},
        {"min_demonstrations": 51},
        {"threshold": 0},
        {"threshold": 1.0},
        {"threshold": "high"},
    ],
)
def test_gate_config_rejects_invalid_policies(unit: dict[str, Any]) -> None:
    with pytest.raises(gates.GateConfigError):
        gates.load_gate_config(flags_with(cefr={"gates": {"unit": unit}}))


def demonstrations(*scores: float, at: datetime | None = AT) -> list[gates.Demonstration]:
    return [
        gates.Demonstration(score=score, kind="lesson", ref=str(position), at=at)
        for position, score in enumerate(scores)
    ]


def test_gate_requires_the_minimum_demonstrations() -> None:
    result = gates.evaluate_gate(demonstrations(0.9, 0.95))
    assert result.allowed is False
    assert result.reason == "insufficient_demonstrations"
    assert result.needed == 3


def test_gate_allows_three_consistent_demonstrations() -> None:
    result = gates.evaluate_gate(demonstrations(0.81, 0.9, 0.85))
    assert result.allowed is True
    assert result.reason == "consistent_demonstrations"
    assert result.passing_streak == 3


def test_gate_only_counts_the_most_recent_demonstrations() -> None:
    result = gates.evaluate_gate(demonstrations(0.2, 0.3, 0.9, 0.95, 0.88))
    assert result.allowed is True
    assert result.demonstrations == 5


def test_gate_resets_the_streak_on_a_recent_failure() -> None:
    result = gates.evaluate_gate(demonstrations(0.9, 0.95, 0.4))
    assert result.allowed is False
    assert result.passing_streak == 0
    assert result.reason == "inconsistent_demonstrations"


def test_gate_partial_streak_is_not_enough() -> None:
    result = gates.evaluate_gate(demonstrations(0.4, 0.9, 0.9))
    assert result.allowed is False
    assert result.passing_streak == 2


def test_gate_orders_the_history_chronologically() -> None:
    start = datetime(2026, 11, 1, tzinfo=UTC)
    history = [
        gates.Demonstration(score=score, at=start + timedelta(days=offset))
        for offset, score in ((2, 0.9), (0, 0.2), (1, 0.95), (3, 0.9))
    ]
    result = gates.evaluate_gate(history)
    # chronological order is 0.2, 0.95, 0.9, 0.9: the oldest failure is outside
    # the last three demonstrations, so the gate is satisfied
    assert result.allowed is True
    assert result.passing_streak == 3


def test_gate_clamps_scores_to_the_unit_interval() -> None:
    result = gates.evaluate_gate(demonstrations(1.4, 1.2, 2.0))
    assert result.allowed is True


def test_gate_threshold_comes_from_the_policy() -> None:
    policy = gates.GatePolicy(min_demonstrations=2, threshold=0.9)
    assert gates.evaluate_gate(demonstrations(0.85, 0.95), policy).allowed is False
    assert gates.evaluate_gate(demonstrations(0.91, 0.95), policy).allowed is True


def test_demonstrations_from_lessons_skip_unscored_lessons() -> None:
    lessons = [
        SimpleNamespace(id=1, completed_at=AT),
        SimpleNamespace(id=2, completed_at=AT),
        SimpleNamespace(id=3, completed_at=AT),
    ]
    history = gates.demonstrations_from_lessons(lessons, {1: 0.9, 3: 0.7})
    assert [item.score for item in history] == [0.9, 0.7]
    assert [item.ref for item in history] == ["1", "3"]


def test_gates_are_disabled_by_default() -> None:
    assert gates.gates_enabled(flags_with()) is False
    assert gates.gates_enabled(flags_with(cefr={"gates": {"enabled": True}})) is True


async def test_unit_gate_seam_is_a_no_op_when_disabled() -> None:
    fake_db = AsyncMock()
    result = await gates.apply_unit_mastery_gate(
        fake_db,
        user_id=USER,
        study_plan_id=1,
        unit_id="unit-1",
        config=gates.GateConfig(enabled=False),
    )
    assert result is None
    fake_db.execute.assert_not_awaited()


async def test_level_gate_seam_keeps_a_non_advance_recommendation() -> None:
    fake_db = AsyncMock()
    result = await gates.apply_level_mastery_gate(
        fake_db,
        study_plan_id=1,
        cefr_level="B2",
        recommendation="extend",
        config=gates.GateConfig(enabled=True),
    )
    assert result == "extend"
    fake_db.execute.assert_not_awaited()


async def test_level_gate_seam_withholds_advance_when_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def blocked(db: Any, **kwargs: Any) -> gates.GateResult:
        captured.update(kwargs)
        return gates.GateResult(
            allowed=False,
            scope="level",
            demonstrations=1,
            passing_streak=1,
            needed=3,
            threshold=0.75,
            reason="insufficient_demonstrations",
        )

    monkeypatch.setattr(gates, "evaluate_level_gate", blocked)
    result = await gates.apply_level_mastery_gate(
        AsyncMock(),
        study_plan_id=1,
        cefr_level="B2",
        recommendation="advance",
        test_score=0.9,
        config=gates.GateConfig(enabled=True),
    )
    assert result == gates.LEVEL_BLOCKED_RECOMMENDATION
    extras = captured["extra"]
    assert [item.kind for item in extras] == ["level_test"]
    assert extras[0].score == pytest.approx(0.9)


async def test_level_gate_seam_allows_advance_when_consistent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def allowed(db: Any, **kwargs: Any) -> gates.GateResult:
        return gates.GateResult(
            allowed=True,
            scope="level",
            demonstrations=3,
            passing_streak=3,
            needed=3,
            threshold=0.75,
            reason="consistent_demonstrations",
        )

    monkeypatch.setattr(gates, "evaluate_level_gate", allowed)
    result = await gates.apply_level_mastery_gate(
        AsyncMock(),
        study_plan_id=1,
        cefr_level="B2",
        recommendation="advance",
        test_score=0.9,
        config=gates.GateConfig(enabled=True),
    )
    assert result == "advance"


# --------------------------------------------------------------------------- #
# Calendar and configuration (snapshot.py)
# --------------------------------------------------------------------------- #
def test_parse_week_start_accepts_a_monday_and_normalises_inputs() -> None:
    assert snapshot.parse_week_start("2026-11-30") == WEEK
    assert snapshot.parse_week_start(date(2026, 11, 30)) == WEEK
    assert snapshot.parse_week_start(datetime(2026, 11, 30, 23, 0, tzinfo=UTC)) == WEEK


def test_parse_week_start_rejects_a_non_monday() -> None:
    with pytest.raises(snapshot.SnapshotConfigError):
        snapshot.parse_week_start("2026-12-01")


def test_parse_week_start_defaults_to_the_current_week() -> None:
    assert snapshot.parse_week_start(None, today=date(2026, 12, 3)) == WEEK


def test_parse_week_start_rejects_garbage() -> None:
    with pytest.raises(snapshot.SnapshotConfigError):
        snapshot.parse_week_start("next monday")


def test_week_window_is_utc_half_open() -> None:
    start, end = snapshot.week_window(WEEK)
    assert start == datetime(2026, 11, 30, tzinfo=UTC)
    assert end == datetime(2026, 12, 7, tzinfo=UTC)


def test_snapshot_config_falls_back() -> None:
    config = snapshot.load_snapshot_config(flags_with())
    assert config.assessment_profile == PROFILE
    assert config.max_utterances == snapshot.DEFAULT_MAX_UTTERANCES
    assert config.pron_bands == snapshot.PRON_BAND_THRESHOLDS


def test_snapshot_config_reads_overrides() -> None:
    config = snapshot.load_snapshot_config(
        flags_with(
            cefr={
                "snapshot": {
                    "assessment_profile": "voice_fast",
                    "max_utterances": 4,
                    "min_quote_chars": 6,
                    "wpm_bands": {"C2": 180, "B2": 130, "A0": 0},
                    "pron_score_weights": {"accuracy_score": 1.0},
                }
            }
        )
    )
    assert config.assessment_profile == "voice_fast"
    assert config.max_utterances == 4
    assert config.min_quote_chars == 6
    assert config.wpm_bands[0] == ("C2", 180.0)
    assert config.pron_score_weights["accuracy_score"] == 1.0
    assert config.pron_score_weights["pron_score"] == 0.3, "a partial override keeps the rest"


@pytest.mark.parametrize(
    "snapshot_block",
    [
        {"max_utterances": 0},
        {"assessment_profile": ""},
        {"wpm_bands": {"Z9": 10}},
        {"pron_score_weights": {"unknown": 1.0}},
        {"pron_score_weights": {"accuracy_score": -1}},
    ],
)
def test_snapshot_config_rejects_bad_tables(snapshot_block: dict[str, Any]) -> None:
    with pytest.raises(snapshot.SnapshotConfigError):
        snapshot.load_snapshot_config(flags_with(cefr={"snapshot": snapshot_block}))


# --------------------------------------------------------------------------- #
# Measured rubric bands
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("score", "band"),
    [
        (92.0, "C2"),
        (85.0, "C1"),
        (75.0, "B2"),
        (65.0, "B1"),
        (50.0, "A2"),
        (35.0, "A1"),
        (34.9, "A0"),
    ],
)
def test_pronunciation_band_table(score: float, band: str) -> None:
    assert snapshot.pronunciation_band({"accuracy_score": score}) == band


def test_pronunciation_score_uses_available_overalls_only() -> None:
    score = snapshot.pronunciation_score({"accuracy_score": 80, "prosody_score": 90})
    assert score == pytest.approx((80 * 0.4 + 90 * 0.2) / 0.6)


def test_pronunciation_band_without_acoustic_evidence() -> None:
    assert snapshot.pronunciation_band({}) is None


def test_fluency_band_combines_the_three_metrics() -> None:
    assert (
        snapshot.fluency_band(wpm=175.0, mean_length_run=16.0, filler_rate_per_100w=0.5)
        == "C2"
    )
    assert (
        snapshot.fluency_band(wpm=105.0, mean_length_run=7.5, filler_rate_per_100w=6.0)
        == "B1"
    )


def test_fluency_band_floors_instead_of_rounding_up() -> None:
    # wpm C2 (6) * .5 + MLR A0 (0) * .3 + fillers A0 (0) * .2 = 3.0 -> B1
    assert snapshot.fluency_band(wpm=175.0, mean_length_run=2.0, filler_rate_per_100w=20.0) == "B1"


def test_fluency_band_with_a_single_metric_and_without_metrics() -> None:
    assert snapshot.fluency_band(wpm=None, mean_length_run=None, filler_rate_per_100w=0.0) == "C2"
    assert snapshot.fluency_band(wpm=None, mean_length_run=None, filler_rate_per_100w=None) is None


def test_majority_band_is_modal_and_breaks_ties_downwards() -> None:
    assert snapshot.majority_band(["B2", "B1", "B1"]) == "B1"
    assert snapshot.majority_band(["C1", "B2"]) == "B2"
    assert snapshot.majority_band(["Z9", "not-a-band"]) is None
    assert snapshot.majority_band([]) is None


# --------------------------------------------------------------------------- #
# Week evidence (database)
# --------------------------------------------------------------------------- #
async def test_evidence_loader_aggregates_the_week(session: Any) -> None:
    voice = await make_voice(session)
    first = await add_learner_turn(session, voice, 0, words=10, fillers=2)
    second = await add_learner_turn(
        session, voice, 1, words=6, fillers=0, wpm=100.0, mean_length_run=6.0
    )
    await add_azure(session, first)
    await add_azure(session, second, accuracy_score=80.0)
    await add_error_node(session, recurrence=3, mastery=0.2)
    await session.commit()

    evidence = await snapshot.load_week_evidence(
        session, USER, WEEK, engines=("azure",)
    )
    assert evidence.has_learner_evidence is True
    assert evidence.spoken_words == 16
    assert evidence.fillers == 2
    assert evidence.filler_rate_per_100w == round(100.0 * 2 / 16, 2)
    assert evidence.duration_ms == 8000.0
    assert evidence.wpm == pytest.approx(16 / (8000 / 60_000))
    assert evidence.mean_length_run == 7.25
    assert evidence.acoustic["accuracy_score"] == pytest.approx(84.0)
    assert evidence.speechace_bands == ()
    assert len(evidence.error_observations) == 1
    assert evidence.interference is not None
    assert evidence.interference.index == pytest.approx(100 * 3 * 0.8 / 16, rel=1e-3)


async def test_evidence_loader_ignores_tutor_turns_and_other_weeks(session: Any) -> None:
    voice = await make_voice(session)
    await add_learner_turn(session, voice, 0)
    await add_learner_turn(session, voice, 1, speaker="tutor", verbatim="How are you?")
    await add_learner_turn(
        session, voice, 2, verbatim="last week turn", at=OUTSIDE
    )
    await session.commit()

    evidence = await snapshot.load_week_evidence(session, USER, WEEK, engines=())
    assert [sample.verbatim for sample in evidence.samples] == [VERBATIM]


async def test_evidence_loader_skips_corrupt_azure_evidence(session: Any) -> None:
    voice = await make_voice(session)
    await add_learner_turn(
        session, voice, 0, azure={"engine": "azure", "utterance_id": "broken"}
    )
    await session.commit()

    evidence = await snapshot.load_week_evidence(session, USER, WEEK, engines=("azure",))
    assert evidence.samples[0].acoustic == {}
    assert evidence.acoustic == {}


async def test_evidence_loader_reads_speechace_only_when_enabled(session: Any) -> None:
    voice = await make_voice(session)
    first = await add_learner_turn(session, voice, 0)
    second = await add_learner_turn(session, voice, 1)
    first.speechace_json = speechace_sidecar("C1")
    second.speechace_json = {
        "engine": "speechace",
        "evidence": {"overall": {"cefr_score": "B2"}},
    }
    await session.flush()
    await session.commit()

    disabled = await snapshot.load_week_evidence(session, USER, WEEK, engines=("azure",))
    assert disabled.speechace_bands == ()
    enabled = await snapshot.load_week_evidence(
        session, USER, WEEK, engines=("azure", "speechace")
    )
    assert enabled.speechace_bands == ("C1", "B2")


async def test_evidence_loader_collects_only_the_week_error_nodes(session: Any) -> None:
    voice = await make_voice(session)
    await add_learner_turn(session, voice, 0)
    await add_error_node(session, pattern_key="ship", recurrence=2)
    await add_error_node(
        session, pattern_key="old", taxonomy="collocation_gap", at=OUTSIDE
    )
    await session.commit()

    evidence = await snapshot.load_week_evidence(session, USER, WEEK, engines=())
    assert [observation.taxonomy for observation in evidence.error_observations] == [
        "vowel_collapse"
    ]
    assert len(evidence.error_observations) == 1


async def test_evidence_loader_without_learner_words_has_no_evidence(session: Any) -> None:
    voice = await make_voice(session)
    await add_learner_turn(session, voice, 0, verbatim=None)
    await session.commit()
    evidence = await snapshot.load_week_evidence(session, USER, WEEK, engines=())
    assert evidence.samples == ()
    assert evidence.has_learner_evidence is False


# --------------------------------------------------------------------------- #
# Examiner prompt and citation validation
# --------------------------------------------------------------------------- #
def test_assessment_prompt_carries_a6_and_the_weekly_addendum() -> None:
    prompt = snapshot.default_assessment_prompt()
    assert prompt.startswith("You are one of several independent CEFR speaking examiners.")
    assert snapshot.WEEKLY_ADDENDUM in prompt
    assert "WEEKLY SNAPSHOT ADDENDUM" in prompt


def test_assessment_messages_send_the_week_payload() -> None:
    samples = tuple(
        snapshot.UtteranceSample(f"u{position}", f"{VERBATIM} {position}", 4, 0)
        for position in range(5)
    )
    evidence = make_evidence(samples=samples)
    config = snapshot.SnapshotConfig(max_utterances=2)
    messages = snapshot.build_assessment_messages(evidence, config=config)
    assert [message.role for message in messages] == ["system", "user"]
    payload = messages[1].content
    assert '"utterances"' in payload
    assert '"u3"' in payload and '"u4"' in payload
    assert '"u0"' not in payload


async def test_validate_assessment_keeps_anchored_bands() -> None:
    evidence = make_evidence()
    payload = full_assessment([evidence.samples[0].utterance_id])
    result = snapshot.validate_assessment(payload, evidence)
    assert result.dropped == ()
    assert result.bands["accuracy"] == "B2"
    assert result.citations["accuracy"][0].quote == "we need to ship the build"


@pytest.mark.parametrize(
    "citation",
    [
        {"utterance_id": "00000000-0000-0000-0000-000000000000", "quote": "we need to ship"},
        {"utterance_id": "11111111-1111-1111-1111-111111111111", "quote": "totally invented"},
        {"utterance_id": "11111111-1111-1111-1111-111111111111", "quote": "we"},
        {"utterance_id": "", "quote": "we need to ship"},
    ],
)
async def test_validate_assessment_drops_a_band_without_a_real_citation(
    citation: dict[str, str],
) -> None:
    evidence = make_evidence()
    payload = full_assessment([evidence.samples[0].utterance_id])
    payload["criteria"]["accuracy"]["citations"] = [citation]
    result = snapshot.validate_assessment(payload, evidence)
    assert "accuracy" in result.dropped
    assert result.band("accuracy") is None


async def test_validate_assessment_drops_insufficient_and_unknown_bands() -> None:
    evidence = make_evidence()
    payload = full_assessment([evidence.samples[0].utterance_id])
    payload["criteria"]["range"]["band"] = "insufficient"
    payload["criteria"]["coherence"]["band"] = "Z9"
    result = snapshot.validate_assessment(payload, evidence)
    assert set(result.dropped) == {"range", "coherence"}
    assert set(result.bands) == {"phonological_control", "fluency", "accuracy"}


# --------------------------------------------------------------------------- #
# Snapshot computation and refusals
# --------------------------------------------------------------------------- #
def test_compute_snapshot_rubric_happy_path() -> None:
    evidence = make_evidence()
    draft = snapshot.compute_snapshot(evidence, make_assessment())
    assert draft.source == "rubric"
    assert draft.cefr_pron == "C1"  # measured acoustic evidence wins
    assert draft.cefr_fluency == "B1"  # measured metrics (wpm 120 / MLR 8 / 11% fillers)
    assert draft.cefr_grammar == draft.cefr_vocab == draft.cefr_coherence == "B2"
    assert draft.pb_interference_index == 0.0
    assert draft.filler_rate_per_100w == pytest.approx(round(100.0 * 1 / WORDS, 2))


def test_compute_snapshot_uses_speechace_as_the_source() -> None:
    evidence = make_evidence(speechace_bands=("C1", "C1", "B2"))
    draft = snapshot.compute_snapshot(evidence, make_assessment())
    assert draft.source == "speechace"
    assert draft.cefr_pron == "C1"


def test_compute_snapshot_refuses_without_evidence() -> None:
    evidence = make_evidence(samples=(), spoken_words=0)
    with pytest.raises(snapshot.NoEvidenceError):
        snapshot.compute_snapshot(evidence, make_assessment())


def test_compute_snapshot_refuses_a_partial_anchor() -> None:
    assessment = snapshot.RubricAssessment(
        bands={
            "phonological_control": "B2",
            "fluency": "B2",
            "accuracy": "B2",
            "range": "B2",
        }
    )
    with pytest.raises(snapshot.InsufficientEvidenceError) as error:
        snapshot.compute_snapshot(make_evidence(), assessment)
    assert error.value.missing == ("cefr_coherence",)


async def test_assess_week_records_provider_usage(session: Any) -> None:
    evidence = make_evidence()
    router = FakeRouter()
    router.queue_structured(
        PROFILE, full_assessment([evidence.samples[0].utterance_id])
    )
    result = await snapshot.assess_week(evidence, router=router, session=session)
    assert set(result.bands) == set(snapshot.RUBRIC_CRITERIA)
    rows = (await session.execute(select(func.count()).select_from(ProviderUsage))).scalar_one()
    assert rows >= 1


async def test_assess_week_drops_every_uncited_band_of_the_minimal_answer(session: Any) -> None:
    result = await snapshot.assess_week(make_evidence(), router=FakeRouter(), session=session)
    assert result.bands == {}
    assert set(result.dropped) == set(snapshot.RUBRIC_CRITERIA)


# --------------------------------------------------------------------------- #
# The weekly job
# --------------------------------------------------------------------------- #
async def run_job(
    session: Any, router: FakeRouter, **kwargs: Any
) -> tuple[snapshot.SnapshotOutcome, ...]:
    return await snapshot.run_weekly_snapshot(
        session, week_start=WEEK, router=router, engines=("azure",), **kwargs
    )


async def test_weekly_job_writes_one_snapshot_per_learner(session: Any) -> None:
    _, first = await seed_learner_week(session, user_id=USER)
    _, second = await seed_learner_week(session, user_id=OTHER_USER)
    router = FakeRouter()
    router.queue_structured(PROFILE, full_assessment([str(first.id)]))
    router.queue_structured(PROFILE, full_assessment([str(second.id)]))

    outcomes = await run_job(session, router)
    assert [outcome.written for outcome in outcomes] == [True, True]
    rows = await repo.list_cefr_snapshots(session, USER)
    assert len(rows) == 1
    row = rows[0]
    assert row.source == "rubric"
    assert row.cefr_pron == "B2"
    assert row.cefr_fluency is not None
    assert row.cefr_grammar == "B2"
    assert row.cefr_vocab == "B2"
    assert row.cefr_coherence == "B2"
    assert float(row.pb_interference_index or 0) == pytest.approx(100 * 3 * 0.8 / WORDS)
    assert float(row.filler_rate_per_100w or 0) == pytest.approx(round(100.0 / WORDS, 2))


async def test_weekly_job_is_idempotent(session: Any) -> None:
    _, turn = await seed_learner_week(session)
    router = FakeRouter()
    router.queue_structured(PROFILE, full_assessment([str(turn.id)]))
    await run_job(session, router)
    first = (await repo.list_cefr_snapshots(session, USER))[0]
    created_at = first.created_at
    first_id = first.id

    router.queue_structured(PROFILE, full_assessment([str(turn.id)], bands={"accuracy": "C1"}))
    await run_job(session, router)
    rows = await repo.list_cefr_snapshots(session, USER)
    assert len(rows) == 1, "UNIQUE (user_id, week_start) keeps one row per week"
    assert rows[0].id == first_id
    assert rows[0].created_at == created_at, "a re-run refreshes, it does not recreate"
    assert rows[0].cefr_grammar == "C1"


async def test_weekly_job_refuses_a_week_without_evidence(session: Any) -> None:
    await session.commit()
    router = FakeRouter()
    outcomes = await run_job(session, router, user_ids=[USER])
    assert [outcome.reason for outcome in outcomes] == ["no_learner_evidence"]
    assert outcomes[0].written is False
    assert await repo.list_cefr_snapshots(session, USER) == []
    assert router.prompts == [], "refusing must not spend an examiner call"


async def test_weekly_job_refuses_an_unanchored_assessment(session: Any) -> None:
    _, turn = await seed_learner_week(session)
    router = FakeRouter()
    router.queue_structured(
        PROFILE,
        full_assessment([str(turn.id)], quote="this quote does not exist in the turn"),
    )
    outcomes = await run_job(session, router)
    assert outcomes[0].written is False
    assert outcomes[0].reason == "insufficient_evidence"
    assert set(outcomes[0].missing) == {
        "cefr_pron",
        "cefr_grammar",
        "cefr_vocab",
        "cefr_coherence",
    }
    assert await repo.list_cefr_snapshots(session, USER) == []


async def test_weekly_job_targets_only_the_requested_users(session: Any) -> None:
    _, first = await seed_learner_week(session, user_id=USER)
    await seed_learner_week(session, user_id=OTHER_USER)
    router = FakeRouter()
    router.queue_structured(PROFILE, full_assessment([str(first.id)]))
    outcomes = await run_job(session, router, user_ids=[USER])
    assert [outcome.user_id for outcome in outcomes] == [USER]
    assert await repo.list_cefr_snapshots(session, OTHER_USER) == []


def test_worker_group_is_registered_in_the_shared_seam() -> None:
    assert GROUPS["cefr_snapshot"] == (
        ("weekly.tick",),
        "app.ext.cefr.snapshot:handle",
    )
    assert snapshot.GROUP == "cefr_snapshot"
    assert snapshot.EVENTS == ("weekly.tick",)


async def test_worker_consumes_weekly_tick_and_writes(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, turn = await seed_learner_week(session)
    router = FakeRouter()
    router.queue_structured(PROFILE, full_assessment([str(turn.id)]))
    monkeypatch.setattr(snapshot, "session_scope", committing_scope(session))
    monkeypatch.setattr(snapshot, "default_router", lambda: router)
    envelope = Envelope(
        id="weekly-1", event="weekly.tick", key=WEEK.isoformat(), payload={"week_start": WEEK.isoformat()}
    )
    await snapshot.handle(envelope)
    rows = await repo.list_cefr_snapshots(session, USER)
    assert [row.week_start for row in rows] == [WEEK]


async def test_worker_ignores_other_events(session: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(snapshot, "session_scope", committing_scope(session))
    envelope = Envelope(id="x", event="session.ended", key="s", payload={"week_start": WEEK.isoformat()})
    await snapshot.handle(envelope)
    assert await repo.list_cefr_snapshots(session, USER) == []


async def test_worker_rejects_a_non_monday_payload(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(snapshot, "session_scope", committing_scope(session))
    envelope = Envelope(id="x", event="weekly.tick", key="k", payload={"week_start": "2026-12-01"})
    with pytest.raises(snapshot.SnapshotConfigError):
        await snapshot.handle(envelope)


# --------------------------------------------------------------------------- #
# Historical CSV export
# --------------------------------------------------------------------------- #
async def test_csv_export_has_canonical_header_and_sorted_rows(session: Any) -> None:
    await repo.upsert_cefr_snapshot(
        session,
        user_id=USER,
        week_start=date(2026, 12, 7),
        source="rubric",
        cefr_pron="B2",
        wpm=121.5,
    )
    await repo.upsert_cefr_snapshot(
        session,
        user_id=USER,
        week_start=WEEK,
        source="speechace",
        cefr_pron="C1",
        pb_interference_index=2.5,
    )
    rows = await repo.list_cefr_snapshots(session, USER)
    text = snapshot.export_snapshots_csv(rows)
    lines = text.strip().splitlines()
    assert lines[0] == ",".join(snapshot.CSV_COLUMNS)
    assert lines[1].startswith(f"{WEEK.isoformat()},speechace,C1")
    assert lines[2].startswith("2026-12-07,rubric,B2")
    assert "121.5" in lines[2]
    missing = lines[2].split(",")[snapshot.CSV_COLUMNS.index("pb_interference_index")]
    assert missing == ""


async def test_csv_export_of_an_empty_series_has_only_the_header(session: Any) -> None:
    rows = await repo.list_cefr_snapshots(session, USER)
    assert snapshot.export_snapshots_csv(rows) == ",".join(snapshot.CSV_COLUMNS) + "\n"


async def test_export_user_csv_writes_the_file(session: Any, tmp_path: Path) -> None:
    await repo.upsert_cefr_snapshot(
        session, user_id=USER, week_start=WEEK, source="rubric", cefr_pron="B2"
    )
    target = tmp_path / "nested" / "cefr.csv"
    text = await snapshot.export_user_csv(session, USER, path=target)
    assert target.read_text(encoding="utf-8") == text
    assert "2026-11-30,rubric,B2" in text


def test_csv_cli_writes_the_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import app.ext.cefr.__main__ as cefr_cli
    from app.ext.db.session import create_ext_engine, ensure_schema, session_factory

    database = tmp_path / "cli.db"
    url = f"sqlite+aiosqlite:///{database.as_posix()}"
    engine = create_ext_engine(url)
    asyncio.run(ensure_schema(engine))
    factory = session_factory(engine)

    async def _seed() -> None:
        async with factory() as session:
            await repo.upsert_cefr_snapshot(
                session, user_id=USER, week_start=WEEK, source="rubric", cefr_pron="B2"
            )
            await session.commit()

    asyncio.run(_seed())
    asyncio.run(engine.dispose())

    @asynccontextmanager
    async def scope() -> AsyncIterator[Any]:
        cli_engine = create_ext_engine(url)
        cli_factory = session_factory(cli_engine)
        async with cli_factory() as session:
            yield session
            await session.commit()
        await cli_engine.dispose()

    import app.ext.db.session as ext_session

    monkeypatch.setattr(ext_session, "session_scope", scope)
    target = tmp_path / "export.csv"
    code = cefr_cli.main(["export", "--user-id", str(USER), "--out", str(target)])
    assert code == 0
    assert target.read_text(encoding="utf-8").startswith(",".join(snapshot.CSV_COLUMNS))


# --------------------------------------------------------------------------- #
# Upstream seams: unit competency and level advance
# --------------------------------------------------------------------------- #
def upstream_models() -> dict[str, Any]:
    """Import the upstream model layer after the test set the required env vars."""
    from app.core.database import Base
    from app.models.competency import UserCompetency
    from app.models.lesson import Exercise, Lesson
    from app.models.study_plan import StudyPlan
    from app.models.user import User
    from app.models.user_language import UserLanguage

    return {
        "Base": Base,
        "User": User,
        "UserLanguage": UserLanguage,
        "StudyPlan": StudyPlan,
        "UserCompetency": UserCompetency,
        "Lesson": Lesson,
        "Exercise": Exercise,
    }


async def upstream_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Any]:
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setenv("SECRET_KEY", "x" * 40)
    models = upstream_models()
    tables = [
        models["User"].__table__,
        models["UserLanguage"].__table__,
        models["StudyPlan"].__table__,
        models["UserCompetency"].__table__,
        models["Lesson"].__table__,
        models["Exercise"].__table__,
    ]
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'upstream.db').as_posix()}")
    async with engine.begin() as connection:
        await connection.run_sync(
            lambda sync: models["Base"].metadata.create_all(sync, tables=tables)
        )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


@pytest.fixture
async def upstream(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Any]:
    async for session in upstream_session(tmp_path, monkeypatch):
        yield session


async def unit_rows(session: Any) -> list[Any]:
    models = upstream_models()
    return list(
        (await session.execute(select(models["UserCompetency"]))).scalars().all()
    )


async def test_upstream_unit_seam_keeps_the_ewma_when_the_gate_is_off(
    upstream: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    patch_flags(monkeypatch, flags_with())
    from app.services.progress_service import upsert_unit_competency

    await upsert_unit_competency(
        upstream, 1, "unit-1", ["order coffee"], 0.9, study_plan_id=5
    )
    await upstream.commit()
    rows = await unit_rows(upstream)
    assert [row.mastered for row in rows] == [True], "the upstream rule is untouched"


async def test_upstream_unit_seam_withdraws_mastery_without_consistent_demonstrations(
    upstream: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    patch_flags(
        monkeypatch,
        flags_with(cefr={"gates": {"enabled": True}}),
    )
    from app.services.progress_service import upsert_unit_competency

    await upsert_unit_competency(
        upstream, 1, "unit-1", ["order coffee"], 0.9, study_plan_id=5
    )
    await upstream.commit()
    rows = await unit_rows(upstream)
    assert [row.mastered for row in rows] == [False], "no completed lesson is no evidence"


async def test_upstream_unit_seam_allows_mastery_after_three_lessons(
    upstream: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    patch_flags(
        monkeypatch,
        flags_with(cefr={"gates": {"enabled": True}}),
    )
    models = upstream_models()
    for offset in range(3):
        lesson = models["Lesson"](
            study_plan_id=5,
            title=f"lesson-{offset}",
            lesson_type="grammar",
            cefr_level="B2",
            week_number=1,
            day_number=offset + 1,
            unit_id="unit-1",
            content={},
            is_completed=True,
            completed_at=datetime(2026, 12, 1 + offset, tzinfo=UTC),
        )
        upstream.add(lesson)
        await upstream.flush()
        upstream.add(
            models["Exercise"](
                lesson_id=lesson.id,
                exercise_type="multiple_choice",
                question="q",
                correct_answer="a",
                score=0.9,
            )
        )
    await upstream.commit()

    from app.services.progress_service import upsert_unit_competency

    await upsert_unit_competency(
        upstream, 1, "unit-1", ["order coffee"], 0.9, study_plan_id=5
    )
    await upstream.commit()
    rows = await unit_rows(upstream)
    assert [row.mastered for row in rows] == [True]

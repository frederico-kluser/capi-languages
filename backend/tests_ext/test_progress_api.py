"""Tests of the evidence-based evolution panel (ROADMAP §7 T8.2, §3.7 /progress).

Offline only: SQLite ``ep`` schema, frozen clock, deterministic object stores and
no HTTP provider.  The suite covers the acceptance criteria of the panel:

* the weekly series of WPM/MLR/fillers, the PB→EN index and the five CEFR
  sub-scores come from ``ep.cefr_snapshots``;
* real FSRS retention against the cards' target, the due forecast, the Four
  Strands minutes and the BRL per speaking hour are recomputed from the logs;
* the Confidence Trend is the moving average of the last five measured sentences;
* baseline (H1) and re-recordings (H6) are compared side by side with their audio
  and metrics; the word-bank tiers are replayed through FSRS-6 with T4.6's
  records;
* the stored monthly fusion text is exposed and "what worsened" has the same
  weight as "what improved";
* the HTTP routes: full payload, honest empty state, CSV export and auth.
"""

from __future__ import annotations

import sys
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

REPO_ROOT = Path(__file__).resolve().parents[2]
ROUTER_PACKAGE = REPO_ROOT / "packages" / "llm_router"
if str(ROUTER_PACKAGE) not in sys.path:
    sys.path.insert(0, str(ROUTER_PACKAGE))

from app.ext.api import PUBLIC_PREFIX, build_router  # noqa: E402
from app.ext.api import progress as progress_api  # noqa: E402
from app.ext.api.deps import CurrentUser, current_user  # noqa: E402
from app.ext.cefr import audit as cefr_audit  # noqa: E402
from app.ext.core.clock import frozen_time  # noqa: E402
from app.ext.db import repo  # noqa: E402
from app.ext.db.models import (  # noqa: E402
    CefrSnapshot,
    ProviderUsage,
    SessionInsight,
    SpokenCard,
    SpokenReviewLog,
    Utterance,
    VoiceSession,
    Word,
    WordGameAnswer,
    WordGameSession,
    WordReviewLog,
)
from app.ext.integrations.human.manifest import (  # noqa: E402
    MODE_AUDIO,
    STATUS_INGESTED,
    HumanManifest,
    HumanManifestStore,
)
from app.ext.tts.cache import MemoryTTSStore  # noqa: E402

NOW = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)  # Wednesday
USER = 7
OTHER_USER = 8
CURRENT_WEEK = date(2026, 11, 30)  # Monday of the week that contains NOW
LAST_WEEK = date(2026, 11, 23)
TWO_WEEKS_AGO = date(2026, 11, 16)
VERBATIM = "we need to ship the build to the client before the demo"


# --------------------------------------------------------------------------- #
# Fixtures and builders
# --------------------------------------------------------------------------- #
def fixed_scope(session: Any) -> Any:
    """A transaction context over the test session (no commit of its own)."""

    @asynccontextmanager
    async def scope() -> AsyncIterator[Any]:
        yield session

    return scope


async def make_voice(
    session: Any,
    *,
    user_id: int = USER,
    kind: str = "conversation",
    started_at: datetime | None = None,
    minutes: float | None = None,
    scenario: str | None = None,
) -> VoiceSession:
    row = await repo.create_voice_session(
        session,
        user_id=user_id,
        kind=kind,
        scenario=scenario,
        started_at=started_at or NOW - timedelta(hours=2),
    )
    if minutes is not None:
        row.ended_at = row.started_at + timedelta(minutes=minutes)
        await session.flush()
    return row


async def add_turn(
    session: Any,
    voice: VoiceSession,
    turn_index: int,
    *,
    user_id: int = USER,
    verbatim: str = VERBATIM,
    words: int | None = None,
    fillers: int = 1,
    duration_ms: int = 12_000,
    wpm: float | None = 120.0,
    mean_length_run: float | None = 8.0,
    audio_s3_uri: str | None = None,
    confidences: Sequence[float] | None = None,
    at: datetime | None = None,
) -> Utterance:
    counted = len(verbatim.split()) if words is None else words
    payload: dict[str, Any] = {
        "metrics": {
            "words": counted,
            "fillers": fillers,
            "duration_ms": float(duration_ms),
            "wpm": wpm,
            "mean_length_run": mean_length_run,
        },
        "words": [
            {"text": token, "start": index * 300.0, "end": index * 300.0 + 250.0, "confidence": 0.9}
            for index, token in enumerate(verbatim.split()[: max(1, counted)])
        ],
    }
    if confidences is not None:
        payload["words"] = [
            {"text": f"w{index}", "start": 0.0, "end": 1.0, "confidence": float(value)}
            for index, value in enumerate(confidences)
        ]
    return await repo.append_utterance(
        session,
        session_id=voice.id,
        user_id=user_id,
        turn_index=turn_index,
        speaker="learner",
        audio_s3_uri=audio_s3_uri,
        duration_ms=duration_ms,
        transcript_verbatim=verbatim,
        words_json=payload,
        filler_count=fillers,
        wpm=wpm,
        mean_length_run=mean_length_run,
        created_at=at or voice.started_at + timedelta(minutes=1),
    )


async def add_snapshot(
    session: Any,
    *,
    week: date,
    user_id: int = USER,
    source: str = "rubric",
    pron: str = "B2",
    fluency: str = "B2",
    grammar: str = "B1",
    vocab: str = "B2",
    coherence: str = "B2",
    index: float | None = 3.5,
    fillers: float | None = 4.2,
    wpm: float | None = 118.0,
    mlr: float | None = 7.6,
) -> CefrSnapshot:
    return await repo.upsert_cefr_snapshot(
        session,
        user_id=user_id,
        week_start=week,
        source=source,
        cefr_pron=pron,
        cefr_fluency=fluency,
        cefr_grammar=grammar,
        cefr_vocab=vocab,
        cefr_coherence=coherence,
        pb_interference_index=index,
        filler_rate_per_100w=fillers,
        wpm=wpm,
        mean_length_run=mlr,
    )


async def add_card(
    session: Any,
    *,
    user_id: int = USER,
    due_at: datetime | None = None,
    status: str = "active",
    retention: float = 0.9,
) -> SpokenCard:
    card = SpokenCard(
        user_id=user_id,
        source="insight",
        prompt_cue="recuse um prazo com educação",
        target_sentence="I am afraid I cannot commit to that deadline.",
        status=status,
        due_at=due_at,
        desired_retention=retention,
    )
    session.add(card)
    await session.flush()
    return card


async def add_review(
    session: Any,
    card: SpokenCard,
    *,
    rating: int = 3,
    at: datetime = NOW - timedelta(days=6),
    user_id: int = USER,
) -> SpokenReviewLog:
    row = SpokenReviewLog(
        card_id=card.id,
        user_id=user_id,
        rating=rating,
        mode="active_drill",
        review_datetime_utc=at,
    )
    session.add(row)
    await session.flush()
    return row


async def add_word(
    session: Any,
    *,
    user_id: int = USER,
    term: str = "ship",
    status: str = "ready",
    stability: float | None = None,
    due_at: datetime | None = None,
    created_at: datetime | None = None,
) -> Word:
    word = Word(
        user_id=user_id,
        term=term,
        term_norm=term,
        status=status,
        due_at=due_at,
        fsrs_state_json=None if stability is None else {"stability": stability},
        created_at=created_at or NOW - timedelta(days=40),
    )
    session.add(word)
    await session.flush()
    return word


async def add_word_review(
    session: Any,
    word: Word,
    *,
    rating: int = 3,
    at: datetime,
    user_id: int = USER,
) -> WordReviewLog:
    row = WordReviewLog(
        word_id=word.id,
        user_id=user_id,
        rating=rating,
        mode="game_due",
        review_datetime_utc=at,
    )
    session.add(row)
    await session.flush()
    return row


async def add_usage(
    session: Any,
    voice: VoiceSession,
    *,
    cost_usd: float = 0.12,
    at: datetime | None = None,
) -> ProviderUsage:
    row = ProviderUsage(
        ts=at or voice.started_at,
        provider="openrouter",
        model="anthropic/claude-fable-5.2",
        profile="diagnostic_frontier",
        unit="tokens_in",
        qty=100,
        cost_usd=cost_usd,
        session_id=voice.id,
    )
    session.add(row)
    await session.flush()
    return row


async def add_insight(
    session: Any, voice: VoiceSession, *, version: int = 2, at: datetime | None = None
) -> SessionInsight:
    row = SessionInsight(
        session_id=voice.id,
        version=version,
        model="anthropic/claude-fable-5.2",
        insights_json={
            "session_id": str(voice.id),
            "summary_pt": "A sessão cobriu prazos e o erro de sujeito expletivo voltou.",
            "next_session_focus": ["Use 'it' como sujeito expletivo.", "Pratique recusas."],
        },
        created_at=at or voice.started_at,
    )
    session.add(row)
    await session.flush()
    return row


def human_manifest(
    session_id: uuid.UUID, *, source: str, context: str, user_id: int = USER
) -> HumanManifest:
    return HumanManifest(
        session_id=str(session_id),
        user_id=user_id,
        mode=MODE_AUDIO,
        consent=True,
        consent_at="2026-11-20T10:00:00Z",
        status=STATUS_INGESTED,
        source=source,
        context=context,
        created_at="2026-11-20T10:00:00Z",
        updated_at="2026-11-20T10:05:00Z",
    )


# --------------------------------------------------------------------------- #
# Empty / partial states
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_empty_learner_gets_an_honest_empty_panel(session: Any) -> None:
    with frozen_time(NOW):
        panel = await progress_api.build_progress(session, USER)
    assert panel.window.weeks == progress_api.WEEKS_DEFAULT
    assert panel.window.to_week == CURRENT_WEEK
    assert len(panel.weeks) == progress_api.WEEKS_DEFAULT
    assert all(point.has_data is False for point in panel.weeks)
    assert panel.latest_week is None
    assert "duas semanas com dados" in panel.changes.summary_pt[0]
    assert panel.confidence_trend.available is False
    assert panel.fsrs.due_now_spoken == 0
    assert panel.words.counts == {"mastered": 0, "consolidating": 0, "learning": 0, "new": 0}
    assert panel.baseline.available is False
    assert panel.audit.available is False
    assert panel.recent_sessions == []
    assert "Baseline × re-gravações" in panel.unavailable
    assert "Auditoria mensal" in panel.unavailable
    assert panel.totals.weeks == progress_api.WEEKS_DEFAULT


@pytest.mark.asyncio
async def test_window_is_the_last_n_iso_weeks(session: Any) -> None:
    with frozen_time(NOW):
        panel = await progress_api.build_progress(session, USER, weeks=4)
    assert [point.week_start for point in panel.weeks] == [
        date(2026, 11, 9),
        date(2026, 11, 16),
        date(2026, 11, 23),
        CURRENT_WEEK,
    ]
    assert panel.window.from_week == date(2026, 11, 9)


@pytest.mark.asyncio
async def test_weeks_outside_the_supported_window_are_rejected(session: Any) -> None:
    with pytest.raises(ValueError):
        await progress_api.build_progress(session, USER, weeks=0)
    with pytest.raises(ValueError):
        await progress_api.build_progress(session, USER, weeks=progress_api.WEEKS_MAX + 1)


# --------------------------------------------------------------------------- #
# Weekly series
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_weekly_series_reads_the_snapshots(session: Any) -> None:
    await add_snapshot(session, week=LAST_WEEK)
    await add_snapshot(
        session,
        week=CURRENT_WEEK,
        source="speechace",
        pron="C1",
        fluency="B2",
        grammar="B2",
        vocab="C1",
        coherence="B2",
        index=2.1,
        fillers=3.0,
        wpm=132.5,
        mlr=9.4,
    )
    with frozen_time(NOW):
        panel = await progress_api.build_progress(session, USER, weeks=2)
    assert panel.latest_week is not None
    assert panel.latest_week.week_start == CURRENT_WEEK
    assert panel.latest_week.source == "speechace"
    assert panel.latest_week.cefr.pron == "C1"
    assert panel.latest_week.cefr.vocab == "C1"
    assert panel.latest_week.fluency.wpm == 132.5
    assert panel.latest_week.fluency.mean_length_run == 9.4
    assert panel.latest_week.fluency.filler_rate_per_100w == 3.0
    assert panel.latest_week.interference_index == 2.1
    assert panel.weeks[0].fluency.wpm == 118.0


@pytest.mark.asyncio
async def test_weekly_spoken_words_and_sessions_are_measured(session: Any) -> None:
    voice = await make_voice(session, started_at=NOW - timedelta(days=1), minutes=10)
    await add_turn(session, voice, 1, verbatim="one two three four")
    await add_turn(session, voice, 2, verbatim="five six seven eight")
    with frozen_time(NOW):
        panel = await progress_api.build_progress(session, USER, weeks=2)
    point = panel.weeks[-1]
    assert point.sessions == 1
    assert point.spoken_words == 8
    assert point.has_data is True


@pytest.mark.asyncio
async def test_weekly_pillars_come_from_the_planner_records(session: Any) -> None:
    voice = await make_voice(
        session, kind="four_three_two", started_at=NOW - timedelta(days=1), minutes=15
    )
    del voice
    with frozen_time(NOW):
        panel = await progress_api.build_progress(session, USER, weeks=2)
    assert panel.weeks[-1].pillars["fluency"] == 15.0
    assert sum(panel.weeks[-1].pillars.values()) == 15.0


@pytest.mark.asyncio
async def test_fsrs_weekly_retention_and_target(session: Any) -> None:
    card = await add_card(session, due_at=NOW - timedelta(days=1))
    await add_review(session, card, rating=3, at=NOW - timedelta(days=2))
    await add_review(session, card, rating=1, at=NOW - timedelta(days=1))
    with frozen_time(NOW):
        panel = await progress_api.build_progress(session, USER, weeks=2)
    point = panel.weeks[-1]
    assert point.fsrs.reviews == 2
    assert point.fsrs.retention == 0.5
    assert point.fsrs.target == 0.9
    assert panel.fsrs.reviews == 2
    assert panel.fsrs.retention == 0.5


@pytest.mark.asyncio
async def test_fsrs_forecast_buckets_the_next_seven_days(session: Any) -> None:
    await add_card(session, due_at=NOW - timedelta(hours=1))
    await add_card(session, due_at=NOW + timedelta(days=1, hours=1))
    await add_card(session, due_at=NOW + timedelta(days=3, hours=2))
    word = await add_word(session, due_at=NOW + timedelta(days=1, hours=3))
    new_word = await add_word(session, term="sheep")
    del new_word
    with frozen_time(NOW):
        panel = await progress_api.build_progress(session, USER, weeks=2)
    assert panel.fsrs.due_now_spoken == 1
    assert panel.fsrs.due_now_words == 0
    assert panel.fsrs.new_words == 2
    tomorrow = [
        item for item in panel.fsrs.forecast if item.day == (NOW + timedelta(days=1)).date()
    ][0]
    assert tomorrow.spoken_cards == 1
    assert tomorrow.words == 1
    del word


@pytest.mark.asyncio
async def test_cost_weekly_is_brl_per_speaking_hour(session: Any) -> None:
    voice = await make_voice(session, started_at=NOW - timedelta(days=1), minutes=30)
    await add_turn(session, voice, 1, duration_ms=1_800_000)  # 30 min of speaking
    await add_usage(session, voice, cost_usd=0.30, at=voice.started_at)
    with frozen_time(NOW):
        panel = await progress_api.build_progress(session, USER, weeks=2)
    point = panel.weeks[-1]
    assert point.cost.cost_usd == 0.30
    assert point.cost.speaking_minutes == 30.0
    assert point.cost.cost_brl_per_hour == pytest.approx(0.30 * 5.57 / 0.5, rel=1e-3)
    assert panel.totals.cost_usd == 0.30


# --------------------------------------------------------------------------- #
# Confidence Trend (EchoWise, MIT)
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_confidence_trend_is_the_moving_average_of_five_sentences(session: Any) -> None:
    voice = await make_voice(session, started_at=NOW - timedelta(days=1), minutes=10)
    values = [0.5, 0.6, 0.7, 0.8, 0.9, 0.4]
    for index, value in enumerate(values):
        await add_turn(
            session,
            voice,
            index,
            verbatim=f"sentence {index} of the sample",
            confidences=[value, value],
            at=voice.started_at + timedelta(seconds=index),
        )
    with frozen_time(NOW):
        panel = await progress_api.build_progress(session, USER, weeks=2)
    trend = panel.confidence_trend
    assert trend.available is True
    assert trend.window == 5
    assert len(trend.points) == 6
    assert trend.points[0].sentences == 1
    assert trend.points[0].value == pytest.approx(0.5)
    assert trend.points[4].sentences == 5
    assert trend.points[4].value == pytest.approx((0.5 + 0.6 + 0.7 + 0.8 + 0.9) / 5)
    assert trend.points[5].value == pytest.approx((0.6 + 0.7 + 0.8 + 0.9 + 0.4) / 5)
    assert "EchoWise" in trend.note_pt


@pytest.mark.asyncio
async def test_confidence_trend_ignores_turns_without_measured_confidence(session: Any) -> None:
    voice = await make_voice(session, started_at=NOW - timedelta(days=1), minutes=5)
    row = await add_turn(session, voice, 1)
    row.words_json = {"metrics": {"words": 12, "fillers": 1}}
    await session.flush()
    with frozen_time(NOW):
        panel = await progress_api.build_progress(session, USER, weeks=2)
    assert panel.confidence_trend.available is False
    assert "Sem confiança" in panel.confidence_trend.note_pt


# --------------------------------------------------------------------------- #
# Words: tier history, records and ranking link
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_word_tier_history_replays_the_fsrs_logs(session: Any) -> None:
    played = await add_word(session, term="ship", created_at=NOW - timedelta(days=40))
    await add_word(session, term="sheep", created_at=NOW - timedelta(days=40))
    for index in range(4):
        await add_word_review(
            session, played, rating=4, at=NOW - timedelta(days=25 - index * 6)
        )
    with frozen_time(NOW):
        panel = await progress_api.build_progress(session, USER, weeks=6)
    history = panel.words.history
    assert len(history) == 6
    assert all(
        point.mastered + point.consolidating + point.learning + point.new == 2
        for point in history
    )
    assert history[0].new == 2  # no review before the first sampled week
    assert history[-1].new <= 1
    assert panel.words.ranking_href == "/words/ranking"
    assert "Dominada" in panel.words.note_pt


@pytest.mark.asyncio
async def test_word_records_are_the_t4_6_ones(session: Any) -> None:
    word = await add_word(session, term="ship")
    game = WordGameSession(
        user_id=USER,
        mode="time_attack_60",
        started_at=NOW - timedelta(days=2),
        ended_at=NOW - timedelta(days=2, minutes=-2),
        words_seen=10,
        words_correct=8,
        best_streak=5,
        median_rt_ms=1200,
    )
    session.add(game)
    await session.flush()
    for index, rt in enumerate((1000, 1400, 1200, 1600)):
        session.add(
            WordGameAnswer(
                session_id=game.id,
                word_id=word.id,
                step="listen" if index % 2 == 0 else "translate",
                chosen="ship",
                is_correct=True,
                rt_ms=rt,
                answered_at=game.started_at + timedelta(seconds=index),
            )
        )
    await session.flush()
    with frozen_time(NOW):
        panel = await progress_api.build_progress(session, USER, weeks=2)
    records = panel.words.records
    assert records.sessions == 1
    assert records.words_correct == 8
    assert records.best_streak == 5
    assert records.words_per_minute == pytest.approx(4.0)
    assert records.median_rt_ms == 1300


# --------------------------------------------------------------------------- #
# Recent sessions
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_recent_sessions_carry_the_measured_totals_and_the_insights(session: Any) -> None:
    voice = await make_voice(session, started_at=NOW - timedelta(hours=3), minutes=12)
    await add_turn(session, voice, 1, verbatim=VERBATIM, duration_ms=6000)
    await add_insight(session, voice)
    with frozen_time(NOW):
        panel = await progress_api.build_progress(session, USER, weeks=2)
    assert len(panel.recent_sessions) == 1
    recent = panel.recent_sessions[0]
    assert recent.session_id == str(voice.id)
    assert recent.learner_turns == 1
    assert recent.spoken_words == len(VERBATIM.split())
    assert recent.insights_summary_pt is not None
    assert recent.next_session_focus == [
        "Use 'it' como sujeito expletivo.",
        "Pratique recusas.",
    ]


# --------------------------------------------------------------------------- #
# Baseline × re-recordings
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_baseline_pairs_the_labelled_human_uploads(session: Any) -> None:
    store = MemoryTTSStore()
    manifests = HumanManifestStore(store)
    baseline_id = uuid.uuid4()
    recheck_id = uuid.uuid4()
    for session_id, source, context, at in (
        (baseline_id, "baseline", "H1 baseline — fala livre", NOW - timedelta(days=200)),
        (recheck_id, "recheck", "H6 re-gravação — fala livre", NOW - timedelta(days=7)),
    ):
        voice = VoiceSession(
            id=session_id,
            user_id=USER,
            kind="human_upload",
            engine="none",
            started_at=at,
            ended_at=at + timedelta(minutes=2),
            audit_status="complete",
        )
        session.add(voice)
        await session.flush()
        await add_turn(
            session,
            voice,
            1,
            verbatim=VERBATIM,
            duration_ms=12_000,
            audio_s3_uri=f"human/{USER}/{session_id}/seg-0.wav",
            at=at + timedelta(seconds=5),
        )
        await manifests.save(human_manifest(session_id, source=source, context=context))
    with frozen_time(NOW):
        panel = await progress_api.build_progress(
            session, USER, weeks=2, manifest_store=manifests, audio_store=store
        )
    assert panel.baseline.available is True
    cycles = [sample.cycle for sample in panel.baseline.samples]
    assert cycles == ["baseline", "recheck"]
    assert panel.baseline.samples[0].audio_url is not None
    assert panel.baseline.samples[0].audio_url.startswith("memory://")
    assert panel.baseline.samples[0].metrics.words == len(VERBATIM.split())
    assert panel.baseline.samples[0].metrics.duration_seconds == 12.0
    assert "H1" in panel.baseline.samples[0].label


@pytest.mark.asyncio
async def test_baseline_ignores_unlabelled_human_uploads(session: Any) -> None:
    voice = await make_voice(session, kind="human_upload", started_at=NOW - timedelta(days=5))
    await add_turn(session, voice, 1)
    with frozen_time(NOW):
        panel = await progress_api.build_progress(session, USER, weeks=2)
    assert panel.baseline.available is False
    assert "baseline" in panel.baseline.hint_pt
    assert "Baseline × re-gravações" in panel.unavailable


def test_load_progress_config_falls_back_and_reads_the_flags_block() -> None:
    defaults = progress_api.load_progress_config({})
    assert "baseline" in defaults.baseline_tokens
    assert "h6" in defaults.recheck_tokens
    configured = progress_api.load_progress_config(
        {"progress": {"baseline": {"tokens": ["marco-zero"], "recheck_tokens": ["s8"]}}}
    )
    assert configured.baseline_tokens == ("marco-zero",)
    assert configured.recheck_tokens == ("s8",)


def test_load_progress_config_rejects_malformed_blocks() -> None:
    with pytest.raises(progress_api.ProgressConfigError):
        progress_api.load_progress_config({"progress": []})
    with pytest.raises(progress_api.ProgressConfigError):
        progress_api.load_progress_config({"progress": {"baseline": {"tokens": []}}})
    with pytest.raises(progress_api.ProgressConfigError):
        progress_api.load_progress_config(
            {"progress": {"baseline": {"tokens": [""]}}}
        )


@pytest.mark.asyncio
async def test_baseline_survives_an_unavailable_manifest_store(session: Any) -> None:
    class BrokenStore:
        async def load(self, user_id: int, session_id: str) -> Any:
            raise RuntimeError("object store is down")

    voice = await make_voice(session, kind="human_upload", started_at=NOW - timedelta(days=5))
    await add_turn(session, voice, 1)
    with frozen_time(NOW):
        panel = await progress_api.build_progress(
            session, USER, weeks=2, manifest_store=BrokenStore()  # type: ignore[arg-type]
        )
    assert panel.baseline.available is False
    assert "Baseline × re-gravações" in panel.unavailable


# --------------------------------------------------------------------------- #
# Monthly audit
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_monthly_audit_text_is_read_from_the_snapshot(session: Any) -> None:
    text = cefr_audit.audit_marker(date(2026, 11, 1)) + "\n# Auditoria CEFR · 2026-11\n"
    await add_snapshot(session, week=LAST_WEEK)
    await repo.upsert_cefr_snapshot(
        session,
        user_id=USER,
        week_start=LAST_WEEK,
        source="rubric",
        fusion_audit_md=text,
    )
    with frozen_time(NOW):
        panel = await progress_api.build_progress(session, USER, weeks=2)
    assert panel.audit.available is True
    assert panel.audit.month == "2026-11"
    assert panel.audit.snapshot_week_start == LAST_WEEK
    assert panel.audit.fusion_audit_md == text
    assert "Auditoria mensal" not in panel.unavailable


# --------------------------------------------------------------------------- #
# What changed (improved and worsened, same weight)
# --------------------------------------------------------------------------- #
def make_week(
    week: date,
    *,
    wpm: float | None,
    fillers: float | None,
    retention: float | None = None,
    band: str = "B2",
    minutes: float = 60.0,
) -> progress_api.WeekPointOut:
    return progress_api.WeekPointOut(
        week_start=week,
        has_data=True,
        sessions=1,
        spoken_words=100,
        cefr=progress_api.WeekCefrOut(
            pron=band, fluency=band, grammar=band, vocab=band, coherence=band
        ),
        fluency=progress_api.WeekFluencyOut(
            wpm=wpm, mean_length_run=8.0, filler_rate_per_100w=fillers
        ),
        interference_index=3.0,
        fsrs=progress_api.WeekFsrsOut(reviews=4, retention=retention, target=0.9),
        cost=progress_api.WeekCostOut(cost_usd=0.1, cost_brl_per_hour=2.0, speaking_minutes=30),
        pillars={"input": minutes / 4, "study": minutes / 4, "fluency": minutes / 4, "output": minutes / 4},
    )


def test_changes_show_improvements_and_regressions_with_the_same_weight() -> None:
    weeks = [
        make_week(TWO_WEEKS_AGO, wpm=110.0, fillers=4.0, retention=0.9),
        make_week(LAST_WEEK, wpm=130.0, fillers=6.0, retention=0.7, band="C1"),
    ]
    changes = progress_api.build_changes(weeks)
    improved = {delta.metric: delta for delta in changes.improved}
    worsened = {delta.metric: delta for delta in changes.worsened}
    assert improved["wpm"].change == pytest.approx(20.0)
    assert worsened["filler_rate_per_100w"].change == pytest.approx(2.0)
    assert worsened["fsrs_retention"].change == pytest.approx(-0.2)
    assert improved["cefr_pron"].change == pytest.approx(1.0)
    assert improvements_text(changes) and regressions_text(changes)


def improvements_text(changes: progress_api.ChangesOut) -> bool:
    return any(line.startswith("Melhorou") for line in changes.summary_pt)


def regressions_text(changes: progress_api.ChangesOut) -> bool:
    return any(line.startswith("Piorou") for line in changes.summary_pt)


def test_changes_need_two_comparable_weeks() -> None:
    changes = progress_api.build_changes([make_week(TWO_WEEKS_AGO, wpm=110.0, fillers=4.0)])
    assert changes.improved == []
    assert changes.worsened == []
    assert "duas semanas" in changes.summary_pt[0]


def test_totals_sum_the_window() -> None:
    weeks = [
        make_week(TWO_WEEKS_AGO, wpm=110.0, fillers=4.0),
        make_week(LAST_WEEK, wpm=130.0, fillers=6.0),
    ]
    totals = progress_api.build_totals(weeks, weeks=2, reviews=8)
    assert totals.sessions == 2
    assert totals.spoken_words == 200
    assert totals.reviews == 8
    assert totals.practice_minutes == pytest.approx(120.0)


# --------------------------------------------------------------------------- #
# Adherence block
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_adherence_block_reuses_the_planner_metric(session: Any) -> None:
    await make_voice(session, started_at=NOW - timedelta(hours=1), minutes=30)
    with frozen_time(NOW):
        panel = await progress_api.build_progress(session, USER, weeks=2)
    assert panel.adherence is not None
    assert panel.adherence.week_start == CURRENT_WEEK
    assert panel.adherence.total_minutes > 0
    assert "Aderência dos Quatro Pilares" not in panel.unavailable


# --------------------------------------------------------------------------- #
# HTTP routes
# --------------------------------------------------------------------------- #
def _app(*, override_user: bool = True) -> FastAPI:
    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("progress",)))
    if override_user:
        application.dependency_overrides[current_user] = lambda: CurrentUser(id=USER)
    return application


def _client(*, override_user: bool = True) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=_app(override_user=override_user))
    return httpx.AsyncClient(transport=transport, base_url="http://test")


@pytest.mark.asyncio
async def test_progress_route_returns_the_panel(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await add_snapshot(session, week=CURRENT_WEEK)
    monkeypatch.setattr(progress_api, "session_scope", fixed_scope(session))
    with frozen_time(NOW):
        async with _client() as client:
            response = await client.get("/api/ext/progress", params={"weeks": 2})
    assert response.status_code == 200
    payload = response.json()
    assert payload["window"]["weeks"] == 2
    assert payload["weeks"][-1]["cefr"]["pron"] == "B2"
    assert payload["latest_week"]["week_start"] == CURRENT_WEEK.isoformat()
    assert payload["words"]["ranking_href"] == "/words/ranking"
    assert "generated_at" in payload


@pytest.mark.asyncio
async def test_progress_route_requires_authentication() -> None:
    async with _client(override_user=False) as client:
        response = await client.get("/api/ext/progress")
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_progress_route_validates_the_weeks_parameter(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(progress_api, "session_scope", fixed_scope(session))
    async with _client() as client:
        response = await client.get("/api/ext/progress", params={"weeks": 0})
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_csv_route_serves_the_t72_series(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await add_snapshot(session, week=LAST_WEEK)
    monkeypatch.setattr(progress_api, "session_scope", fixed_scope(session))
    async with _client() as client:
        response = await client.get("/api/ext/progress/cefr.csv")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert response.text.startswith("week_start,source,")
    assert "2026-11-23,rubric,B2" in response.text


@pytest.mark.asyncio
async def test_csv_route_requires_authentication() -> None:
    async with _client(override_user=False) as client:
        response = await client.get("/api/ext/progress/cefr.csv")
    assert response.status_code == 401


# --------------------------------------------------------------------------- #
# Ownership
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_another_learners_evidence_never_leaks(session: Any) -> None:
    other_voice = await make_voice(
        session, user_id=OTHER_USER, started_at=NOW - timedelta(days=1), minutes=10
    )
    await add_turn(session, other_voice, 1, user_id=OTHER_USER)
    await add_snapshot(session, week=CURRENT_WEEK, user_id=OTHER_USER, wpm=200.0)
    with frozen_time(NOW):
        panel = await progress_api.build_progress(session, USER, weeks=2)
    assert panel.weeks[-1].has_data is False
    assert panel.weeks[-1].spoken_words == 0
    assert panel.recent_sessions == []
    assert panel.totals.spoken_words == 0
    del other_voice, panel


@pytest.mark.asyncio
async def test_same_user_filter_on_reviews_and_usage(session: Any) -> None:
    own = await make_voice(session, started_at=NOW - timedelta(days=1), minutes=10)
    await add_usage(session, own, cost_usd=0.2, at=own.started_at)
    card = await add_card(session, due_at=NOW - timedelta(days=1))
    await add_review(session, card, rating=3, at=NOW - timedelta(days=1))
    other_card = await add_card(session, user_id=OTHER_USER)
    foreign = SpokenReviewLog(
        card_id=other_card.id,
        user_id=OTHER_USER,
        rating=1,
        mode="active_drill",
        review_datetime_utc=NOW - timedelta(days=1),
    )
    session.add(foreign)
    await session.flush()
    with frozen_time(NOW):
        panel = await progress_api.build_progress(session, USER, weeks=2)
    assert panel.weeks[-1].fsrs.reviews == 1
    assert panel.weeks[-1].cost.cost_usd == 0.2
    rows = (
        await session.execute(
            select(Utterance).where(Utterance.user_id == OTHER_USER)
        )
    ).all()
    assert rows == []

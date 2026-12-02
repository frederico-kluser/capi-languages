"""Tests of the human-tutor dossier (ROADMAP §7 T7.5).

Offline only: SQLite with the ``ep`` schema, an in-memory T3.4 store, a fake
``fetch``-free TTS generator and no provider at all.  The suite proves the two
acceptance rules that matter most:

* **no invented findings** — every quote is re-checked against the literal
  transcript, pronunciation only appears when measured, the trend needs two
  snapshots and the audio clips need stored audio;
* **idempotent/cacheable by period** — the same evidence produces byte-identical
  documents and Markdown, and a second request reuses the cached generation.
"""

from __future__ import annotations

import json
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

REPO_ROOT = Path(__file__).resolve().parents[2]
ROUTER_PACKAGE = REPO_ROOT / "packages" / "llm_router"
if str(ROUTER_PACKAGE) not in sys.path:
    sys.path.insert(0, str(ROUTER_PACKAGE))

from app.ext.api import PUBLIC_PREFIX, build_router  # noqa: E402
from app.ext.api import dossier as dossier_api  # noqa: E402
from app.ext.api.deps import CurrentUser, current_user  # noqa: E402
from app.ext.core.settings import ExtSettings, get_settings  # noqa: E402
from app.ext.db.models import (  # noqa: E402
    CefrSnapshot,
    ErrorNode,
    SessionInsight,
    SpokenCard,
    Utterance,
    VoiceSession,
)
from app.ext.integrations import dossier as dossier_pkg  # noqa: E402
from app.ext.integrations.dossier import (  # noqa: E402
    DossierConfigError,
    DossierEvidenceError,
    DossierNotFoundError,
    DossierPeriod,
    DossierStore,
    export,
    generate,
    get_cached,
    load_config,
    resolve_period,
    set_dossier_store,
)
from app.ext.integrations.dossier.evidence import (  # noqa: E402
    persistence_days,
    persistence_score,
)
from app.ext.integrations.dossier.render import (  # noqa: E402
    render,
    render_json,
    render_markdown,
    render_text,
)
from app.ext.tts.cache import MemoryTTSStore  # noqa: E402
from app.ext.verbatim.storage import set_audio_store  # noqa: E402
from tests_ext.conftest import install_fork_capt_flags  # noqa: E402


@pytest.fixture(autouse=True)
def fork_capt_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    """The dossier's acoustic findings are fork CAPT (canonical: CAPT disabled)."""
    install_fork_capt_flags(monkeypatch)


NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
REFERENCE = date(2026, 12, 2)
WEEK_KEY = "2026-W49"
WEEK_START = date(2026, 11, 30)
USER = 11
OTHER_USER = 12

TURNS: tuple[tuple[str, str], ...] = (
    (
        "u1",
        "The team said the timeline is tight, but is very important to align the scope.",
    ),
    (
        "u2",
        "We need to ship the build on Friday and I will push back on the deadline.",
    ),
    (
        "u3",
        "Honestly, I would see if I can move the meeting to Monday, maybe.",
    ),
)


# --------------------------------------------------------------------------- #
# Environment
# --------------------------------------------------------------------------- #
@pytest.fixture(autouse=True)
def dossier_environment(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    """No EP_DOSSIER_* variable leaks from the developer machine into the counts."""
    for name in (
        "EP_DOSSIER_TOP_ERRORS",
        "EP_DOSSIER_CLIPS",
        "EP_DOSSIER_TREND_WEEKS",
    ):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def memory_stores() -> AsyncIterator[MemoryTTSStore]:
    """The dossier cache and the clip store are in-memory and process-wide."""
    store = MemoryTTSStore(bucket="ep-test")
    set_dossier_store(store)
    set_audio_store(store)
    yield store
    set_dossier_store(None)
    set_audio_store(None)


# --------------------------------------------------------------------------- #
# Builders
# --------------------------------------------------------------------------- #
async def make_voice_session(
    session: Any,
    *,
    user_id: int = USER,
    started_at: datetime | None = None,
    kind: str = "conversation",
) -> VoiceSession:
    row = VoiceSession(
        user_id=user_id,
        kind=kind,
        engine="cascade",
        started_at=started_at or NOW - timedelta(hours=2),
        ended_at=started_at or NOW - timedelta(hours=1),
        audit_status="complete",
    )
    session.add(row)
    await session.flush()
    return row


async def make_utterance(
    session: Any,
    voice: VoiceSession,
    index: int,
    verbatim: str,
    *,
    speaker: str = "learner",
    audio_uri: str | None = None,
    duration_ms: int | None = 4_200,
) -> Utterance:
    row = Utterance(
        session_id=voice.id,
        user_id=voice.user_id,
        turn_index=index,
        speaker=speaker,
        transcript_verbatim=verbatim,
        audio_s3_uri=audio_uri,
        duration_ms=duration_ms,
    )
    session.add(row)
    await session.flush()
    return row


async def make_node(
    session: Any,
    *,
    taxonomy: str = "pro_drop_syntax",
    pattern_key: str = "missing_dummy_it",
    recurrence: int = 3,
    mastery: float = 0.2,
    first_days_ago: int = 21,
    last_days_ago: int = 1,
    example_right: str | None = "It is very important to align the scope.",
    description: str = "O sujeito expletivo 'it' foi omitido.",
    user_id: int = USER,
) -> ErrorNode:
    row = ErrorNode(
        user_id=user_id,
        taxonomy=taxonomy,
        pattern_key=pattern_key,
        description=description,
        example_wrong="is very important to align",
        example_right=example_right,
        recurrence_count=recurrence,
        ewma_mastery=mastery,
        first_seen_at=NOW - timedelta(days=first_days_ago),
        last_seen_at=NOW - timedelta(days=last_days_ago),
    )
    session.add(row)
    await session.flush()
    return row


async def make_insight(
    session: Any,
    voice: VoiceSession,
    *,
    patterns: list[dict[str, Any]] | None = None,
    pragmatic: dict[str, Any] | None = None,
    version: int = 2,
) -> SessionInsight:
    document = {
        "session_id": str(voice.id),
        "summary_pt": "Sessão com dois padrões recorrentes.",
        "strengths": [],
        "error_patterns": patterns or [],
        "collocations_missed": [],
        "pragmatic_note": pragmatic,
        "pronunciation_findings": [],
        "fluency_metrics": {
            "wpm": 110.0,
            "fillers_per_100w": 2.0,
            "mean_length_run": 8.0,
            "long_pauses": 1,
        },
        "cards": [],
        "activities": [],
        "suggested_words": [],
        "next_session_focus": [],
    }
    row = SessionInsight(
        session_id=voice.id,
        version=version,
        model="fake-diagnostic",
        insights_json=document,
    )
    session.add(row)
    await session.flush()
    return row


def pattern_doc(
    node: ErrorNode,
    utterance_id: Any,
    quote: str,
    *,
    taxonomy: str | None = None,
    pattern_key: str | None = None,
) -> dict[str, Any]:
    return {
        "taxonomy": taxonomy or node.taxonomy,
        "pattern_key": pattern_key or node.pattern_key,
        "evidence": [{"utterance_id": str(utterance_id), "quote": quote}],
        "correction": node.example_right or "It is very important to align.",
        "explanation_pt": node.description,
        "severity": 2,
        "is_recurring": True,
        "matched_error_node_id": str(node.id),
    }


def pragmatic_note(utterance_id: Any) -> dict[str, Any]:
    return {
        "situation": "Reunião de sprint: recusar um prazo sem parecer evasivo.",
        "issue": "A recusa saiu como 'I'll see if I can', um hedge vago.",
        "suggestion": "I'd push back on that deadline unless we drop the report.",
        "evidence": [str(utterance_id)],
    }


def acoustic_payload(
    utterance_id: Any,
    deviations: list[dict[str, Any]],
    *,
    engine: str = "azure",
) -> dict[str, Any]:
    """A canonical ``acoustic_evidence`` document as the CAPT track persists it."""
    return {
        "engine": engine,
        "utterance_id": str(utterance_id),
        "mode": "spontaneous",
        "reference_text": "the timeline is tight",
        "overall": {"accuracy_score": 88.0, "fluency_score": 80.0},
        "words": [],
        "deviations": deviations,
    }


def deviation(
    taxonomy: str, word: str, expected_ipa: str, heard_ipa: str, score: float
) -> dict[str, Any]:
    return {
        "taxonomy": taxonomy,
        "word": word,
        "expected_ipa": expected_ipa,
        "heard_ipa": heard_ipa,
        "score": score,
        "rule": f"{taxonomy}_rule: {expected_ipa}→{heard_ipa}",
    }


async def make_snapshot(
    session: Any,
    week_start: date,
    *,
    wpm: float | None,
    fillers: float | None,
    mlr: float | None = 7.0,
    cefr: str | None = "B1+",
    user_id: int = USER,
) -> CefrSnapshot:
    row = CefrSnapshot(
        user_id=user_id,
        week_start=week_start,
        cefr_pron="B2",
        cefr_fluency=cefr,
        cefr_grammar="B2",
        cefr_vocab="B2",
        cefr_coherence="B2",
        pb_interference_index=0.4,
        filler_rate_per_100w=fillers,
        wpm=wpm,
        mean_length_run=mlr,
        source="rubric",
    )
    session.add(row)
    await session.flush()
    return row


async def seeded_week(session: Any) -> dict[str, Any]:
    """One week of evidence: 5 active fossils + 1 mastered + quotes, clips, CAPT."""
    voice = await make_voice_session(session)
    second = await make_voice_session(session, started_at=NOW - timedelta(days=1))
    u1 = await make_utterance(
        session,
        voice,
        1,
        TURNS[0][1],
        audio_uri="utterances/11/session-a/u1.wav",
        duration_ms=4_200,
    )
    u2 = await make_utterance(
        session,
        second,
        2,
        TURNS[1][1],
        audio_uri="utterances/11/session-b/u2.wav",
        duration_ms=5_100,
    )
    u2.azure_capt_json = acoustic_payload(
        u2.id, [deviation("vowel_collapse", "ship", "ɪ", "iː", 58.0)]
    )
    await session.flush()
    u3 = await make_utterance(
        session,
        second,
        3,
        TURNS[2][1],
        audio_uri="utterances/11/session-b/u3.wav",
        duration_ms=6_000,
    )
    nodes = [
        await make_node(
            session,
            taxonomy="pro_drop_syntax",
            pattern_key="missing_dummy_it",
            recurrence=4,
            mastery=0.1,
            first_days_ago=28,
            last_days_ago=1,
        ),
        await make_node(
            session,
            taxonomy="collocation_gap",
            pattern_key="push_back_on_deadline",
            recurrence=3,
            mastery=0.3,
            first_days_ago=14,
            last_days_ago=1,
            description="'Push back in' em vez de 'push back on'.",
            example_right="I will push back on the deadline.",
        ),
        await make_node(
            session,
            taxonomy="pragmatic_hedging",
            pattern_key="vague_hedging_refusal",
            recurrence=2,
            mastery=0.4,
            first_days_ago=10,
            last_days_ago=2,
            description="Recusa evasiva com 'I'll see if I can'.",
            example_right="I'd push back on that deadline unless we drop the report.",
        ),
        await make_node(
            session,
            taxonomy="vowel_collapse",
            pattern_key="vowel_i_ih_merge",
            recurrence=3,
            mastery=0.5,
            first_days_ago=20,
            last_days_ago=2,
            description="/ɪ/ realizado como /iː/ em 'ship'.",
        ),
        await make_node(
            session,
            taxonomy="stress_timing",
            pattern_key="lexical_stress_shift",
            recurrence=2,
            mastery=0.6,
            first_days_ago=6,
            last_days_ago=2,
            description="Acento de 'timeline' deslocado.",
        ),
        # Mastered: not a weakness any more, must never enter the dossier.
        await make_node(
            session,
            taxonomy="passive_overlap",
            pattern_key="se_passive_calque",
            recurrence=9,
            mastery=0.95,
            first_days_ago=60,
            last_days_ago=30,
        ),
    ]
    await make_insight(
        session,
        voice,
        patterns=[pattern_doc(nodes[0], u1.id, "is very important to align")],
        pragmatic=pragmatic_note(u3.id),
    )
    await make_insight(
        session,
        second,
        patterns=[
            pattern_doc(nodes[1], u2.id, "push back on the deadline"),
            pattern_doc(nodes[2], u3.id, "I would see if I can move the meeting"),
        ],
    )
    await make_snapshot(session, WEEK_START - timedelta(days=21), wpm=98.0, fillers=6.5)
    await make_snapshot(session, WEEK_START - timedelta(days=14), wpm=103.0, fillers=5.4)
    await make_snapshot(session, WEEK_START - timedelta(days=7), wpm=110.0, fillers=4.2)
    session.add(
        SpokenCard(
            user_id=USER,
            source="insight",
            prompt_cue="Recuse o prazo sem parecer evasivo.",
            target_sentence="I'd push back on that deadline unless we drop the report.",
            tags=["work", "negotiation"],
            status="active",
            desired_retention=0.90,
        )
    )
    await session.flush()
    return {
        "voice": voice,
        "second": second,
        "u1": u1,
        "u2": u2,
        "u3": u3,
        "nodes": nodes,
    }


# --------------------------------------------------------------------------- #
# Periods
# --------------------------------------------------------------------------- #
def test_week_period_key_and_bounds() -> None:
    period = resolve_period("week", reference=REFERENCE, now=NOW)
    assert period.kind == "week"
    assert period.key == WEEK_KEY
    assert period.start == WEEK_START
    assert period.end == date(2026, 12, 7)
    assert period.start_at.tzinfo is not None


def test_month_period_key_and_bounds() -> None:
    period = resolve_period("month", reference=REFERENCE, now=NOW)
    assert period.key == "2026-12"
    assert period.start == date(2026, 12, 1)
    assert period.end == date(2027, 1, 1)


def test_period_key_roundtrip() -> None:
    period = resolve_period("week", reference=REFERENCE, now=NOW)
    rebuilt = DossierPeriod.from_key(period.key)
    assert rebuilt == period
    month = resolve_period("month", reference=REFERENCE, now=NOW)
    assert DossierPeriod.from_key(month.key) == month


@pytest.mark.parametrize("key", ["2026-13", "2026-W99", "not-a-period", "2026/12"])
def test_invalid_period_key_is_a_typed_error(key: str) -> None:
    with pytest.raises(DossierEvidenceError):
        DossierPeriod.from_key(key)


def test_unknown_period_kind_is_rejected() -> None:
    with pytest.raises(DossierEvidenceError):
        resolve_period("quarter", reference=REFERENCE, now=NOW)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# Ranking formula
# --------------------------------------------------------------------------- #
def test_persistence_days_counts_the_observation_span() -> None:
    first = NOW - timedelta(days=21)
    assert persistence_days(first, NOW, NOW) == 21
    assert persistence_days(NOW, NOW, NOW) == 0


def test_persistence_score_is_recurrence_times_time() -> None:
    assert persistence_score(4, 21) == 88.0
    assert persistence_score(6, 0) == 6.0
    assert persistence_score(0, 30) == 0.0
    assert persistence_score(-3, -2) == 0.0


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #
def test_default_config_matches_the_acceptance_values() -> None:
    config = load_config(flags_data={}, settings=ExtSettings(_env_file=None))
    assert (config.top_errors, config.clips) == (5, 3)
    assert config.suggestions_min == 3 and config.suggestions_max == 5
    assert config.quotes_per_pattern >= 1


def test_env_overrides_the_flags_block() -> None:
    settings = ExtSettings(_env_file=None, EP_DOSSIER_TOP_ERRORS=7, EP_DOSSIER_CLIPS=2)
    config = load_config(flags_data={"dossier": {"top_errors": 4, "clips": 5}}, settings=settings)
    assert (config.top_errors, config.clips) == (7, 2)


def test_flags_block_overrides_the_defaults() -> None:
    config = load_config(
        flags_data={"dossier": {"top_errors": 4, "suggestions": [2, 4]}},
        settings=ExtSettings(_env_file=None),
    )
    assert config.top_errors == 4
    assert (config.suggestions_min, config.suggestions_max) == (2, 4)


def test_invalid_config_is_rejected() -> None:
    with pytest.raises(DossierConfigError):
        load_config(flags_data={"dossier": {"top_errors": 0}})
    with pytest.raises(DossierConfigError):
        load_config(flags_data={"dossier": {"suggestions": [9, 2]}})
    with pytest.raises(DossierConfigError):
        load_config(flags_data={"dossier": {"clips": "many"}})
    with pytest.raises(DossierConfigError):
        load_config(flags_data={"dossier": []})


# --------------------------------------------------------------------------- #
# Generation: evidence selection and grounding
# --------------------------------------------------------------------------- #
async def test_generation_selects_the_five_fossils_with_literal_quotes(session: Any) -> None:
    seeded = await seeded_week(session)
    generated = await generate(
        session,
        USER,
        reference_date=REFERENCE,
        clock=lambda: NOW,
        store=DossierStore(MemoryTTSStore()),
        audio_url=lambda uri: _resolve(uri),
    )
    document = generated.document
    assert [fossil.rank for fossil in document.fossil_errors] == [1, 2, 3, 4, 5]
    assert len(document.fossil_errors) == 5
    keys = {fossil.pattern_key for fossil in document.fossil_errors}
    assert "se_passive_calque" not in keys, "a mastered node is not a weakness"
    assert "missing_dummy_it" in keys
    first = document.fossil_errors[0]
    assert first.pattern_key == "missing_dummy_it"
    assert first.score == 4 * (1 + 27), "recurrence × time (4× over 27 days)"
    assert first.evidence, "a fossil with a persisted quote must carry it"
    quote = first.evidence[0]
    assert quote.quote == "is very important to align"
    assert quote.session_id == str(seeded["voice"].id)
    assert quote.utterance_id == str(seeded["u1"].id)
    assert quote.session_started_at is not None
    # The full transcript never enters the document: only the quote does.
    assert TURNS[0][1] not in json.dumps(document.model_dump(mode="json"))


async def _resolve(uri: str) -> str:
    return f"https://audio.test/{uri}"


async def test_a_quote_that_is_not_verbatim_is_dropped(session: Any) -> None:
    voice = await make_voice_session(session)
    utterance = await make_utterance(session, voice, 1, "We shipped the build on Friday.")
    node = await make_node(
        session,
        taxonomy="pro_drop_syntax",
        pattern_key="missing_dummy_it",
        recurrence=2,
        mastery=0.2,
    )
    await make_insight(
        session,
        voice,
        patterns=[pattern_doc(node, utterance.id, "this sentence was never said")],
    )
    generated = await generate(
        session,
        USER,
        reference_date=REFERENCE,
        clock=lambda: NOW,
        store=DossierStore(MemoryTTSStore()),
    )
    fossil = generated.document.fossil_errors[0]
    assert fossil.pattern_key == "missing_dummy_it"
    assert fossil.evidence == [], "a quote that is not a verbatim substring cannot be cited"


async def test_another_learners_evidence_is_never_used(session: Any) -> None:
    voice = await make_voice_session(session, user_id=OTHER_USER)
    utterance = await make_utterance(session, voice, 1, "is very important to align")
    node = await make_node(
        session, user_id=OTHER_USER, recurrence=5, mastery=0.1, pattern_key="missing_dummy_it"
    )
    await make_insight(
        session,
        voice,
        patterns=[pattern_doc(node, utterance.id, "is very important to align")],
    )
    generated = await generate(
        session,
        USER,
        reference_date=REFERENCE,
        clock=lambda: NOW,
        store=DossierStore(MemoryTTSStore()),
    )
    assert generated.document.fossil_errors == []
    assert generated.document.audio_clips == []


async def test_no_measurement_means_no_pronunciation_findings(session: Any) -> None:
    voice = await make_voice_session(session)
    utterance = await make_utterance(session, voice, 1, "is very important to align")
    node = await make_node(session, recurrence=2, mastery=0.2)
    await make_insight(
        session,
        voice,
        patterns=[pattern_doc(node, utterance.id, "is very important to align")],
    )
    generated = await generate(
        session,
        USER,
        reference_date=REFERENCE,
        clock=lambda: NOW,
        store=DossierStore(MemoryTTSStore()),
    )
    pronunciation = generated.document.pronunciation
    assert pronunciation.measured is False
    assert pronunciation.findings == []
    assert "não há achado de pronúncia" in generated.markdown()


async def test_only_measured_deviations_are_reported(session: Any) -> None:
    voice = await make_voice_session(session)
    measured = await make_utterance(
        session,
        voice,
        1,
        "The timeline is tight.",
    )
    measured.azure_capt_json = acoustic_payload(
        measured.id,
        [deviation("stress_timing", "timeline", "ˈtaɪmlaɪn", "taɪmˈlaɪn", 63.0)],
    )
    # Speechace is not enabled by the elite profile: its payload must not be read.
    unmeasured = await make_utterance(
        session,
        voice,
        2,
        "We need to ship the build.",
    )
    unmeasured.speechace_json = acoustic_payload(
        unmeasured.id,
        [deviation("vowel_collapse", "ship", "ɪ", "iː", 40.0)],
        engine="speechace",
    )
    await session.flush()
    generated = await generate(
        session,
        USER,
        reference_date=REFERENCE,
        clock=lambda: NOW,
        store=DossierStore(MemoryTTSStore()),
    )
    pronunciation = generated.document.pronunciation
    assert pronunciation.measured is True
    assert pronunciation.engines == ["azure"]
    assert pronunciation.measured_turns == 1
    assert [finding.word for finding in pronunciation.findings] == ["timeline"]
    assert pronunciation.findings[0].session_id == str(voice.id)
    assert pronunciation.findings[0].score == pytest.approx(63.0)


async def test_audio_clips_are_real_stored_excerpts(session: Any) -> None:
    await seeded_week(session)
    generated = await generate(
        session,
        USER,
        reference_date=REFERENCE,
        clock=lambda: NOW,
        store=DossierStore(MemoryTTSStore()),
        audio_url=_resolve,
    )
    clips = generated.document.audio_clips
    assert len(clips) == 3
    assert [clip.clip_id for clip in clips] == [1, 2, 3]
    assert len({clip.utterance_id for clip in clips}) == 3
    for clip in clips:
        assert clip.session_id
        assert clip.audio_url and clip.audio_url.startswith("https://audio.test/")
        assert clip.duration_ms and clip.duration_ms > 0
        assert clip.quote


async def test_a_clip_without_stored_audio_is_not_invented(session: Any) -> None:
    voice = await make_voice_session(session)
    utterance = await make_utterance(
        session, voice, 1, "is very important to align", audio_uri=None
    )
    node = await make_node(session, recurrence=3, mastery=0.1)
    await make_insight(
        session,
        voice,
        patterns=[pattern_doc(node, utterance.id, "is very important to align")],
    )
    generated = await generate(
        session,
        USER,
        reference_date=REFERENCE,
        clock=lambda: NOW,
        store=DossierStore(MemoryTTSStore()),
    )
    assert generated.document.audio_clips == []
    assert generated.document.fossil_errors[0].evidence


async def test_fluency_trend_needs_two_snapshots(session: Any) -> None:
    voice = await make_voice_session(session)
    await make_utterance(session, voice, 1, "We need to ship the build on Friday.")
    await make_snapshot(session, WEEK_START - timedelta(days=7), wpm=110.0, fillers=4.0)
    generated = await generate(
        session,
        USER,
        reference_date=REFERENCE,
        clock=lambda: NOW,
        store=DossierStore(MemoryTTSStore()),
    )
    assert generated.document.fluency.direction == "insufficient_data"
    assert generated.document.fluency.delta == {}
    assert len(generated.document.fluency.points) == 1


async def test_fluency_trend_reads_the_snapshots(session: Any) -> None:
    await seeded_week(session)
    generated = await generate(
        session,
        USER,
        reference_date=REFERENCE,
        clock=lambda: NOW,
        store=DossierStore(MemoryTTSStore()),
    )
    fluency = generated.document.fluency
    assert [point.week_start for point in fluency.points] == [
        "2026-11-09",
        "2026-11-16",
        "2026-11-23",
    ]
    assert fluency.direction == "improving"
    assert fluency.delta["wpm"] == pytest.approx(12.0)
    assert fluency.delta["fillers_per_100w"] == pytest.approx(-2.3)
    assert fluency.week.sessions == 2
    assert fluency.week.learner_turns == 3
    assert fluency.week.words > 0
    assert fluency.week.wpm is not None


async def test_pragmatic_targets_come_from_the_note_and_the_graph(session: Any) -> None:
    await seeded_week(session)
    generated = await generate(
        session,
        USER,
        reference_date=REFERENCE,
        clock=lambda: NOW,
        store=DossierStore(MemoryTTSStore()),
    )
    targets = generated.document.pragmatic_targets
    assert targets, "the pragmatic node and the persisted note must produce targets"
    assert any("push back" in target.target_pt.lower() for target in targets)
    assert all(target.evidence for target in targets)


async def test_suggestions_questions_and_scripts_are_derived_from_evidence(
    session: Any,
) -> None:
    await seeded_week(session)
    generated = await generate(
        session,
        USER,
        reference_date=REFERENCE,
        clock=lambda: NOW,
        store=DossierStore(MemoryTTSStore()),
    )
    document = generated.document
    assert 3 <= len(document.practice_suggestions) <= 5
    activity_types = {suggestion.activity_type for suggestion in document.practice_suggestions}
    assert activity_types & {"self_repair_drill", "chunk_drill", "pragmatics_roleplay"}
    for suggestion in document.practice_suggestions:
        assert suggestion.title_pt and suggestion.why_pt
        assert suggestion.strand in {"input", "study", "fluency", "output"}
    assert len(document.questions_for_tutor) == 3
    toastmasters = document.scripts.toastmasters
    assert toastmasters is not None
    assert toastmasters.duration_min == [5, 7]
    assert len(document.scripts.episoden) == 5
    assert all(topic.minutes == 7 for topic in document.scripts.episoden)
    assert any("work" in topic.topic_pt.lower() for topic in document.scripts.episoden), (
        document.scripts.toastmasters.themes if document.scripts.toastmasters else None
    )
    assert document.privacy.included and document.privacy.excluded


async def test_generated_document_is_reproducible_for_the_same_evidence(session: Any) -> None:
    await seeded_week(session)
    store = DossierStore(MemoryTTSStore())
    first = await generate(session, USER, reference_date=REFERENCE, clock=lambda: NOW, store=store)
    second = await generate(
        session, USER, reference_date=REFERENCE, clock=lambda: NOW, store=store, refresh=True
    )
    assert first.document.model_dump() == second.document.model_dump()
    assert first.markdown() == second.markdown()
    assert first.text() == second.text()


# --------------------------------------------------------------------------- #
# Cache idempotency
# --------------------------------------------------------------------------- #
async def test_second_generation_reuses_the_period_cache(session: Any) -> None:
    await seeded_week(session)
    cache = MemoryTTSStore()
    store = DossierStore(cache)
    first = await generate(session, USER, reference_date=REFERENCE, clock=lambda: NOW, store=store)
    assert first.cache_hit is False
    puts = len(cache.puts)
    second = await generate(
        session, USER, reference_date=REFERENCE, clock=lambda: NOW + timedelta(hours=3), store=store
    )
    assert second.cache_hit is True
    assert second.generated_at == first.generated_at
    assert second.document.model_dump() == first.document.model_dump()
    assert len(cache.puts) == puts, "the cached period must not be written twice"


async def test_refresh_bypasses_the_period_cache(session: Any) -> None:
    await seeded_week(session)
    cache = MemoryTTSStore()
    store = DossierStore(cache)
    await generate(session, USER, reference_date=REFERENCE, clock=lambda: NOW, store=store)
    puts = len(cache.puts)
    refreshed = await generate(
        session, USER, reference_date=REFERENCE, clock=lambda: NOW, store=store, refresh=True
    )
    assert refreshed.cache_hit is False
    assert len(cache.puts) == puts + 1


async def test_cached_read_returns_the_period_or_404(session: Any) -> None:
    await seeded_week(session)
    store = DossierStore(MemoryTTSStore())
    with pytest.raises(DossierNotFoundError):
        await get_cached(USER, WEEK_KEY, store=store)
    generated = await generate(
        session, USER, reference_date=REFERENCE, clock=lambda: NOW, store=store
    )
    cached = await get_cached(USER, WEEK_KEY, store=store)
    assert cached.cache_hit is True
    assert cached.document.model_dump() == generated.document.model_dump()
    with pytest.raises(DossierEvidenceError):
        await get_cached(USER, "not-a-key", store=store)


async def test_a_corrupt_cache_entry_is_a_cache_miss(session: Any) -> None:
    await seeded_week(session)
    cache = MemoryTTSStore()
    store = DossierStore(cache)
    await generate(session, USER, reference_date=REFERENCE, clock=lambda: NOW, store=store)
    key = next(key for key in cache.objects if key.endswith(f"{WEEK_KEY}.json"))
    cache.objects[key] = b"{not json"
    generated = await generate(
        session, USER, reference_date=REFERENCE, clock=lambda: NOW, store=store
    )
    assert generated.cache_hit is False
    assert generated.document.fossil_errors


# --------------------------------------------------------------------------- #
# Exports
# --------------------------------------------------------------------------- #
async def test_export_formats(session: Any) -> None:
    await seeded_week(session)
    store = DossierStore(MemoryTTSStore())
    await generate(session, USER, reference_date=REFERENCE, clock=lambda: NOW, store=store)
    content, media_type, extension, filename = await export(USER, WEEK_KEY, store=store)
    assert media_type.startswith("text/markdown")
    assert extension == "md" and filename == f"dossie-{WEEK_KEY}.md"
    assert "# Dossiê para o tutor humano" in content
    assert "is very important to align" in content
    assert "Trechos literais" in content

    text_content, text_type, text_ext, _ = await export(USER, WEEK_KEY, fmt="text", store=store)
    assert text_type.startswith("text/plain")
    assert text_ext == "txt"
    assert "DOSSIE PARA O TUTOR HUMANO" in text_content
    assert "is very important to align" in text_content

    json_content, json_type, json_ext, _ = await export(USER, WEEK_KEY, fmt="json", store=store)
    assert json_type.startswith("application/json")
    assert json_ext == "json"
    payload = json.loads(json_content)
    assert payload["period"]["key"] == WEEK_KEY
    assert len(payload["fossil_errors"]) == 5

    with pytest.raises(ValueError):
        await export(USER, WEEK_KEY, fmt="pdf", store=store)


async def test_markdown_references_every_quote_to_a_session_and_turn(session: Any) -> None:
    await seeded_week(session)
    generated = await generate(
        session,
        USER,
        reference_date=REFERENCE,
        clock=lambda: NOW,
        store=DossierStore(MemoryTTSStore()),
    )
    markdown = render_markdown(generated.document)
    for fossil in generated.document.fossil_errors:
        for quote in fossil.evidence:
            assert quote.quote[:40] in markdown
            assert f"sessão {quote.session_id}" in markdown
    assert "Perguntas para o professor" in markdown
    assert "Toastmasters" in markdown and "Episoden" in markdown


# --------------------------------------------------------------------------- #
# HTTP surface
# --------------------------------------------------------------------------- #
def build_app(*, user_id: int = USER) -> FastAPI:
    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("dossier",)))
    application.dependency_overrides[current_user] = lambda: CurrentUser(id=user_id)
    return application


def client(application: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url="http://test")


@pytest.fixture
def patched_scope(session: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    @asynccontextmanager
    async def scope() -> AsyncIterator[Any]:
        yield session

    monkeypatch.setattr(dossier_api, "session_scope", scope)


async def test_http_post_generates_the_dossier_once(session: Any, patched_scope: None) -> None:
    await seeded_week(session)
    async with client(build_app()) as http:
        first = await http.post("/api/ext/dossier", json={"reference_date": "2026-12-02"})
        assert first.status_code == 200, first.text
        payload = first.json()
        assert payload["period_key"] == WEEK_KEY
        assert payload["cache_hit"] is False
        assert payload["dossier"]["period"]["key"] == WEEK_KEY
        assert len(payload["dossier"]["fossil_errors"]) == 5
        assert "# Dossiê para o tutor humano" in payload["markdown"]
        assert "DOSSIE PARA O TUTOR HUMANO" in payload["text"]

        second = await http.post("/api/ext/dossier", json={"reference_date": "2026-12-02"})
        assert second.status_code == 200
        assert second.json()["cache_hit"] is True
        assert second.json()["dossier"] == payload["dossier"]

        read = await http.get(f"/api/ext/dossier/{WEEK_KEY}")
        assert read.status_code == 200
        assert read.json()["cache_hit"] is True

        exported = await http.get(f"/api/ext/dossier/{WEEK_KEY}/export?format=markdown")
        assert exported.status_code == 200
        assert exported.headers["content-type"].startswith("text/markdown")
        assert f"dossie-{WEEK_KEY}.md" in exported.headers["content-disposition"]
        assert "is very important to align" in exported.text

        as_json = await http.get(f"/api/ext/dossier/{WEEK_KEY}/export?format=json")
        assert as_json.status_code == 200
        assert json.loads(as_json.text)["period"]["key"] == WEEK_KEY

        missing = await http.get("/api/ext/dossier/2026-W50")
        assert missing.status_code == 404

        bad_key = await http.get("/api/ext/dossier/not-a-key")
        assert bad_key.status_code == 422


async def test_http_export_answer_of_an_ungenerated_period_is_404(
    session: Any, patched_scope: None
) -> None:
    async with client(build_app()) as http:
        response = await http.get(f"/api/ext/dossier/{WEEK_KEY}/export?format=text")
    assert response.status_code == 404
    assert "POST /dossier" in response.json()["detail"]


async def test_http_routes_require_authentication() -> None:
    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("dossier",)))
    async with client(application) as http:
        response = await http.post("/api/ext/dossier", json={})
    assert response.status_code == 401


async def test_http_does_not_leak_another_learners_dossier(
    session: Any, patched_scope: None
) -> None:
    await seeded_week(session)
    async with client(build_app()) as http:
        assert (await http.post("/api/ext/dossier", json={})).status_code == 200
    async with client(build_app(user_id=OTHER_USER)) as http:
        response = await http.get(f"/api/ext/dossier/{WEEK_KEY}")
    assert response.status_code == 404


# --------------------------------------------------------------------------- #
# Package surface
# --------------------------------------------------------------------------- #
def test_package_surface_is_stable() -> None:
    assert dossier_pkg.SCHEMA_VERSION == 1
    assert dossier_pkg.DossierPeriod is DossierPeriod
    assert callable(dossier_pkg.generate)
    assert "DossierStore" in dossier_pkg.__all__


def test_render_json_roundtrip(session: Any) -> None:
    document = dossier_pkg.schemas.DossierOut(
        period=dossier_pkg.schemas.PeriodOut(
            kind="week", key=WEEK_KEY, start="2026-11-30", end="2026-12-07"
        ),
        summary_pt="Resumo.",
    )
    rendered = render_json(document)
    assert json.loads(rendered)["period"]["key"] == WEEK_KEY
    assert "Resumo." in render_text(document)
    assert "# Dossiê para o tutor humano" in render_markdown(document)
    content, media_type, extension = render(document, fmt="text")
    assert "Resumo." in content and extension == "txt" and "plain" in media_type

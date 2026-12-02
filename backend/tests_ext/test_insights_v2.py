"""Tests for the multimodal insights synthesizer v2 (ROADMAP §7 T6.3).

What is proven here, by acceptance criterion:

* **multimodal evidence** — the v2 bundle carries the literal verbatim, the
  persisted ``acoustic_evidence`` (validated against the canonical schema and only
  from the learner's turns), the four measured fluency metrics, the 10 most similar
  error nodes and the mastery movement; v1 stays text-only and byte-identical;
* **anchored pronunciation** — every ``pronunciation_finding`` must copy a measured
  deviation (utterance + word + taxonomy + IPA pair + score + engine). Tampered
  words, IPA, score, source or utterance are dropped; a native-control session with
  no measured deviations yields **zero** findings and zero acoustic patterns;
* **phonetic cards** — a card that repairs an acoustic pattern keeps ``target_ipa``
  and must have a linked ``minimal_pairs``/``shadowing`` activity; the persisted
  card and activity share the error node;
* **dynamic mastery** — reviews and spontaneous use move ``ewma_mastery`` both ways,
  the watermark makes a replay idempotent and mastered nodes leave the reinjection
  plan;
* **v2 persistence and event flow** — ``session.audit_complete`` → row
  ``ep.session_insights.version = 2`` while the v1 row of the same session survives;
  the v2 events carry the version; the v1 worker keeps working untouched.

Every provider is offline (``FakeRouter``), the database is SQLite with the ``ep``
schema and the event bus is the in-memory one of the ``bus`` fixture.
"""

from __future__ import annotations

import asyncio
import dataclasses
import importlib.util
import random
import sys
import uuid
from collections.abc import Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

REPO_ROOT = Path(__file__).resolve().parents[2]
ROUTER_PACKAGE = REPO_ROOT / "packages" / "llm_router"
if str(ROUTER_PACKAGE) not in sys.path:
    sys.path.insert(0, str(ROUTER_PACKAGE))

from app.ext.core import config as ext_config  # noqa: E402
from app.ext.db.models import (  # noqa: E402
    Activity,
    ErrorNode,
    SessionInsight,
    SpokenCard,
    SpokenReviewLog,
    Utterance,
    VoiceSession,
)
from app.ext.events.bus import Envelope  # noqa: E402
from app.ext.insights import acoustic as acoustic_mod  # noqa: E402
from app.ext.insights import mastery as mastery_mod  # noqa: E402
from app.ext.insights import worker  # noqa: E402
from app.ext.insights.contracts import session_insights_model  # noqa: E402
from app.ext.insights.errors import (  # noqa: E402
    InsightsConfigError,
    InsightsError,
    InsightsEvidenceError,
)
from app.ext.insights.evidence import (  # noqa: E402
    EvidenceBundle,
    build_evidence,
    session_has_learner_evidence,
)
from app.ext.insights.postprocess import (  # noqa: E402
    INSIGHTS_VERSION,
    INSIGHTS_VERSION_V2,
    apply_insights,
    resolve_version,
)
from app.ext.insights.synthesizer import (  # noqa: E402
    DIAGNOSTIC_PROFILE,
    build_messages,
    default_prompt,
    prompt_fingerprint,
    v2_prompt,
)
from app.ext.insights.validate import (  # noqa: E402
    SCORE_TOLERANCE,
    validate_insights,
)
from app.ext.reinjection.selector import select_card_targets  # noqa: E402
from llm_router import FakeRouter, set_router  # noqa: E402

NOW = datetime(2026, 12, 1, 18, 30, tzinfo=UTC)
USER = 7
EMBEDDING_SIZE = 1536

TURNS: tuple[tuple[str, str, str, str | None], ...] = (
    (
        "u1",
        "learner",
        "We need to ship the build on Friday, and the full report goes to the client.",
        "We need to ship the build on Friday, and the full report goes to the client.",
    ),
    ("t1", "tutor", "Which report do you mean?", None),
    (
        "u2",
        "learner",
        "The team said the timeline is tight, but is very important to align the scope before Monday.",
        "The team said the timeline is tight, but it is very important to align the scope.",
    ),
)


# --------------------------------------------------------------------------- #
# Builders
# --------------------------------------------------------------------------- #
def deviation(
    taxonomy: str,
    word: str,
    expected_ipa: str,
    heard_ipa: str,
    score: float,
    rule: str,
) -> dict[str, Any]:
    return {
        "taxonomy": taxonomy,
        "word": word,
        "expected_ipa": expected_ipa,
        "heard_ipa": heard_ipa,
        "score": score,
        "rule": rule,
    }


DEFAULT_DEVIATIONS: dict[str, list[dict[str, Any]]] = {
    "u1": [
        deviation("vowel_collapse", "ship", "ɪ", "iː", 58.0, "vowel_i_ih_merge: ɪ→iː"),
        deviation("vowel_collapse", "full", "ʊ", "uː", 61.5, "vowel_u_uh_merge: ʊ→uː"),
    ],
    "u2": [
        deviation(
            "stress_timing",
            "timeline",
            "ˈtaɪmlaɪn",
            "taɪmˈlaɪn",
            63.0,
            "lexical_stress_shift: ˈtaɪmlaɪn→taɪmˈlaɪn",
        )
    ],
}


def acoustic_payload(
    utterance_id: Any,
    deviations: list[dict[str, Any]],
    *,
    engine: str = "azure",
    mode: str = "spontaneous",
    reference_text: str = "reference",
) -> dict[str, Any]:
    """A canonical ``acoustic_evidence`` document as T5.1 persists it."""
    return {
        "engine": engine,
        "utterance_id": str(utterance_id),
        "mode": mode,
        "reference_text": reference_text,
        "overall": {"accuracy_score": 88.0, "fluency_score": 80.0},
        "words": [],
        "deviations": list(deviations),
    }


async def make_session(
    session: Any,
    *,
    turns: tuple[tuple[str, str, str, str | None], ...] = TURNS,
    acoustic: Mapping[str, list[dict[str, Any]] | None] | None = None,
    user_id: int = USER,
) -> tuple[VoiceSession, dict[str, Utterance]]:
    """A voice session with named utterances; ``acoustic`` maps turn key→deviations."""
    row = VoiceSession(
        user_id=user_id,
        kind="conversation",
        engine="cascade",
        persona="supportive_tech_lead",
        scenario="Weekly release check-in.",
    )
    session.add(row)
    await session.flush()
    created: dict[str, Utterance] = {}
    for index, (key, speaker, verbatim, stream) in enumerate(turns):
        utterance = Utterance(
            session_id=row.id,
            user_id=user_id,
            turn_index=index + 1,
            speaker=speaker,
            transcript_verbatim=verbatim,
            transcript_stream=stream,
        )
        session.add(utterance)
        created[key] = utterance
    await session.flush()
    for key, deviations in (acoustic if acoustic is not None else DEFAULT_DEVIATIONS).items():
        if deviations is None:
            continue
        created[key].azure_capt_json = acoustic_payload(created[key].id, deviations)
    await session.flush()
    return row, created


async def make_node(
    session: Any,
    *,
    taxonomy: str = "stress_timing",
    pattern_key: str = "lexical_stress_shift",
    mastery: float = 0.4,
    recurrence: int = 1,
    user_id: int = USER,
    embedding: list[float] | None = None,
) -> ErrorNode:
    node = ErrorNode(
        user_id=user_id,
        taxonomy=taxonomy,
        pattern_key=pattern_key,
        description="O acento de 'timeline' deslocou.",
        recurrence_count=recurrence,
        ewma_mastery=mastery,
        embedding=embedding,
    )
    session.add(node)
    await session.flush()
    return node


async def make_card(
    session: Any,
    node: ErrorNode | None = None,
    *,
    user_id: int = USER,
    due_at: datetime | None = None,
    status: str = "active",
) -> SpokenCard:
    card = SpokenCard(
        user_id=user_id,
        error_node_id=None if node is None else node.id,
        source="insight",
        prompt_cue="Diga ao time que o prazo não mudou.",
        target_sentence="We kept the project on the timeline.",
        target_ipa="wi kɛpt ðə ˈprɒdʒɛkt ɒn ðə ˈtaɪmlaɪn",
        tags=["work"],
        status=status,
        due_at=due_at,
        desired_retention=0.90,
    )
    session.add(card)
    await session.flush()
    return card


async def make_review(
    session: Any,
    card: SpokenCard,
    *,
    rating: int,
    mode: str,
    when: datetime,
) -> SpokenReviewLog:
    review = SpokenReviewLog(
        card_id=card.id,
        user_id=card.user_id,
        rating=rating,
        mode=mode,
        review_datetime_utc=when,
    )
    session.add(review)
    await session.flush()
    return review


def insight_doc(
    session_id: str,
    *,
    patterns: list[dict[str, Any]] | None = None,
    cards: list[dict[str, Any]] | None = None,
    activities: list[dict[str, Any]] | None = None,
    pronunciations: list[dict[str, Any]] | None = None,
    strengths: list[dict[str, Any]] | None = None,
    collocations: list[dict[str, Any]] | None = None,
    pragmatic: dict[str, Any] | None = None,
    suggested: list[dict[str, Any]] | None = None,
    focus: list[str] | None = None,
) -> dict[str, Any]:
    """A schema-valid ``SessionInsights`` document for the fake provider."""
    return {
        "session_id": session_id,
        "summary_pt": "Sessão multimodal: desvios medidos de vogal e acento.",
        "strengths": strengths or [],
        "error_patterns": patterns or [],
        "collocations_missed": collocations or [],
        "pragmatic_note": pragmatic,
        "pronunciation_findings": pronunciations or [],
        "fluency_metrics": {
            "wpm": 110.0,
            "fillers_per_100w": 2.0,
            "mean_length_run": 8.0,
            "long_pauses": 1,
        },
        "cards": cards or [],
        "activities": activities or [],
        "suggested_words": suggested or [],
        "next_session_focus": focus or [],
    }


def pattern(
    taxonomy: str,
    pattern_key: str,
    utterance_id: str,
    quote: str,
    *,
    severity: int = 2,
    correction: str = "The timeline is tight.",
    explanation: str = "O acento de 'timeline' cai na primeira sílaba.",
) -> dict[str, Any]:
    return {
        "taxonomy": taxonomy,
        "pattern_key": pattern_key,
        "evidence": [{"utterance_id": utterance_id, "quote": quote}],
        "correction": correction,
        "explanation_pt": explanation,
        "severity": severity,
        "is_recurring": False,
        "matched_error_node_id": None,
    }


def finding(
    word: str,
    expected_ipa: str,
    heard_ipa: str,
    taxonomy: str,
    score: float,
    utterance_id: str,
    *,
    source: str = "azure",
) -> dict[str, Any]:
    return {
        "word": word,
        "expected_ipa": expected_ipa,
        "heard_ipa": heard_ipa,
        "taxonomy": taxonomy,
        "source": source,
        "score": score,
        "utterance_id": utterance_id,
    }


def v1_patterns_evidence(ids: Mapping[str, Utterance]) -> list[dict[str, Any]]:
    return [
        pattern(
            "pro_drop_syntax",
            "missing_dummy_it",
            str(ids["u2"].id),
            "is very important to align",
        )
    ]


def phonetic_card(reference: int, sentence: str) -> dict[str, Any]:
    return {
        "error_pattern_ref": reference,
        "prompt_cue_pt": "Diga ao time que o prazo do projeto não mudou.",
        "target_sentence": sentence,
        "registers": {
            "casual": f"Casual: {sentence}",
            "native": sentence,
            "formal": f"Formal: {sentence}",
        },
        "target_ipa": "ðə ˈprɒdʒɛkt steɪd ɒn ðə ˈtaɪmlaɪn",
        "pb_trap_tip_pt": "'Timeline' tem o acento na primeira sílaba.",
        "tags": ["work", "pronunciation"],
    }


def activity(activity_type: str, title: str, reference: int | None) -> dict[str, Any]:
    return {
        "type": activity_type,
        "title": title,
        "why_pt": "O desvio apareceu medido nesta sessão.",
        "error_pattern_ref": reference,
        "payload": {"items": ["timeline", "analysis"]},
        "estimated_minutes": 5,
    }


async def v2_bundle(session: Any, row: VoiceSession, *, router: Any | None = None) -> EvidenceBundle:
    return await build_evidence(session, row.id, version=2, router=router)


def validated(bundle: EvidenceBundle, document: Mapping[str, Any]) -> Any:
    """Validate a document against a bundle through the real validator."""
    return validate_insights(session_insights_model().model_validate(dict(document)), bundle)


def reasons(report: Any) -> set[str]:
    return set(report.reasons())


@pytest.fixture(autouse=True)
def fork_capt_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    """The v2 acoustic path consumes fork CAPT evidence (canonical: CAPT disabled)."""
    from tests_ext.conftest import install_fork_capt_flags

    install_fork_capt_flags(monkeypatch)


def _patch_flags(monkeypatch: pytest.MonkeyPatch, **blocks: Any) -> None:
    """Patch ``config/flags.yaml`` in memory, merging the given blocks."""
    base = {key: dict(value) if isinstance(value, Mapping) else value for key, value in ext_config.flags().items()}
    for key, value in blocks.items():
        if isinstance(value, Mapping):
            base[key] = {**(base.get(key) or {}), **value}
        else:
            base[key] = value
    monkeypatch.setattr(ext_config, "flags", _fake_flags(base))


def _replace_flags(monkeypatch: pytest.MonkeyPatch, **blocks: Any) -> None:
    """Replace whole flag blocks (used to prove the fallback order)."""
    base = dict(ext_config.flags())
    base.update(blocks)
    monkeypatch.setattr(ext_config, "flags", _fake_flags(base))


def _fake_flags(data: Mapping[str, Any]) -> Any:
    """A stand-in for the cached ``flags()`` that keeps ``cache_clear`` working."""
    payload = dict(data)

    def fake() -> dict[str, Any]:
        return payload

    fake.cache_clear = lambda: None  # type: ignore[attr-defined]
    return fake


def recording_audio() -> Any:
    calls: list[Mapping[str, Any]] = []

    async def generate(payload: Mapping[str, Any]) -> Mapping[str, Any]:
        calls.append(payload)
        return {"reference_audio_url": "https://minio.test/cards/x/target_1.0.mp3"}

    generate.calls = calls  # type: ignore[attr-defined]
    return generate


def _fixed_scope(session: Any) -> Any:
    @asynccontextmanager
    async def scope() -> Any:
        yield session

    return scope


# --------------------------------------------------------------------------- #
# Acoustic evidence: read side of the CAPT contract
# --------------------------------------------------------------------------- #
async def test_acoustic_evidence_loads_valid_rows_and_skips_corrupt_ones(session: Any) -> None:
    row, ids = await make_session(session, acoustic={})
    ids["u1"].azure_capt_json = acoustic_payload(
        ids["u1"].id, DEFAULT_DEVIATIONS["u1"]
    )
    ids["u2"].azure_capt_json = {"engine": "azure"}
    await session.flush()
    loaded = acoustic_mod.load_acoustic_evidence(
        [ids["u1"], ids["u2"], ids["t1"]], engines=("azure",)
    )
    assert [item.utterance_id for item in loaded] == [str(ids["u1"].id)]
    assert loaded[0].engine == "azure"
    assert [item.word for item in loaded[0].deviations] == ["ship", "full"]
    assert row.id is not None


async def test_acoustic_engines_follow_the_profile_flags(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        ext_config,
        "profile_flags",
        lambda name=None: {"capt_primary": True, "capt_cefr": True, "capt_local": True},
    )
    assert acoustic_mod.enabled_engines() == ("azure", "speechace", "local")
    monkeypatch.setattr(
        ext_config,
        "profile_flags",
        lambda name=None: {"capt_primary": True, "capt_cefr": False, "capt_local": False},
    )
    assert acoustic_mod.enabled_engines() == ("azure",)


async def test_acoustic_index_anchors_the_word_and_taxonomy(session: Any) -> None:
    _row, ids = await make_session(session, acoustic={"u1": DEFAULT_DEVIATIONS["u1"]})
    bundle = await v2_bundle(session, _row)
    index = bundle.acoustic_index()
    uid = str(ids["u1"].id)
    assert len(index.anchor(uid, "SHIP.", "vowel_collapse")) == 1
    assert index.anchor(uid, "ship", "stress_timing") == ()
    assert index.anchor(uid, "train", "vowel_collapse") == ()


def test_canonical_pattern_key_accepts_only_declared_keys() -> None:
    measured = acoustic_mod.AcousticDeviation.from_mapping(
        deviation("vowel_collapse", "ship", "ɪ", "iː", 58.0, "vowel_i_ih_merge: ɪ→iː")
    )
    assert acoustic_mod.canonical_pattern_key(measured) == "vowel_i_ih_merge"
    invented = dataclasses.replace(measured, rule="invented_pattern: ɪ→iː")
    assert acoustic_mod.canonical_pattern_key(invented) == ""


def test_acoustic_prompt_payload_truncates_deviations_per_utterance() -> None:
    utterance = acoustic_mod.AcousticUtterance.from_mapping(
        {
            "utterance_id": "utt_1",
            "engine": "azure",
            "mode": "spontaneous",
            "overall": {"accuracy_score": 80.0},
            "deviations": [
                deviation("vowel_collapse", "ship", "ɪ", "iː", 58.0, "vowel_i_ih_merge"),
                deviation("vowel_collapse", "full", "ʊ", "uː", 61.0, "vowel_u_uh_merge"),
                deviation("vowel_collapse", "bad", "æ", "ɛ", 65.0, "vowel_e_ae_merge"),
            ],
        }
    )
    payload = acoustic_mod.prompt_payload([utterance], max_deviations=2)
    assert len(payload[0]["deviations"]) == 2
    index = acoustic_mod.AcousticIndex.from_utterances([utterance])
    assert len(index.measured("utt_1")) == 3


@pytest.mark.parametrize(
    "payload",
    [
        {"engine": "azure", "mode": "spontaneous"},
        {"utterance_id": "utt_1", "mode": "spontaneous"},
    ],
)
def test_acoustic_utterance_rejects_incomplete_entries(payload: dict[str, Any]) -> None:
    with pytest.raises(InsightsConfigError):
        acoustic_mod.AcousticUtterance.from_mapping(payload)


# --------------------------------------------------------------------------- #
# Dynamic mastery
# --------------------------------------------------------------------------- #
def test_mastery_alpha_comes_from_the_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_flags(monkeypatch, insights={"ewma_alpha": 0.55})
    assert mastery_mod.mastery_alpha() == pytest.approx(0.55)
    _patch_flags(monkeypatch, insights={"ewma_alpha": 0.0})
    with pytest.raises(InsightsConfigError):
        mastery_mod.mastery_alpha()


def test_review_target_scales_the_rating_by_the_mode_weight() -> None:
    assert mastery_mod.review_target(4, "spontaneous_live") == pytest.approx(1.0)
    assert mastery_mod.review_target(3, "anki_mobile") == pytest.approx(0.45)
    assert mastery_mod.review_target(1, "active_drill") == pytest.approx(0.0)
    with pytest.raises(InsightsConfigError):
        mastery_mod.review_target(5)


async def test_apply_review_mastery_updates_the_reviewed_node(session: Any) -> None:
    _row, _ids = await make_session(session, acoustic={})
    node = await make_node(session, mastery=0.4)
    card = await make_card(session, node)
    await make_review(session, card, rating=4, mode="active_drill", when=NOW - timedelta(hours=2))
    changes = await mastery_mod.apply_review_mastery(session, USER, after=None)
    assert len(changes) == 1
    change = changes[0]
    assert change.node_id == str(node.id)
    assert change.reviews == 1 and change.spontaneous_reviews == 0
    assert change.after > change.before
    assert node.ewma_mastery == pytest.approx(change.after)
    assert change.last_review_at is not None


async def test_spontaneous_use_is_counted_and_weighs_more(session: Any) -> None:
    _row, _ids = await make_session(session, acoustic={})
    node = await make_node(session, mastery=0.4)
    card = await make_card(session, node)
    await make_review(
        session, card, rating=4, mode="spontaneous_live", when=NOW - timedelta(hours=1)
    )
    changes = await mastery_mod.apply_review_mastery(session, USER, after=None)
    assert changes[0].spontaneous_reviews == 1
    # weight 1.0 (real use) vs 0.8 (active drill): the move is larger.
    assert changes[0].after == pytest.approx(0.58, abs=1e-3)


async def test_a_failed_review_pulls_the_mastery_down(session: Any) -> None:
    _row, _ids = await make_session(session, acoustic={})
    node = await make_node(session, mastery=0.4)
    card = await make_card(session, node)
    await make_review(session, card, rating=1, mode="active_drill", when=NOW)
    changes = await mastery_mod.apply_review_mastery(session, USER, after=None)
    assert changes[0].after < changes[0].before
    assert node.ewma_mastery == pytest.approx(0.304, abs=1e-3)


async def test_refresh_mastery_uses_the_persisted_insight_watermark(session: Any) -> None:
    row, _ids = await make_session(session, acoustic={})
    node = await make_node(session, mastery=0.4)
    card = await make_card(session, node)
    await make_review(session, card, rating=4, mode="active_drill", when=NOW - timedelta(hours=2))
    first = await mastery_mod.refresh_mastery_for_session(session, row.id)
    assert len(first) == 1
    session.add(
        SessionInsight(
            session_id=row.id,
            version=INSIGHTS_VERSION,
            model="fake/diagnostic_frontier",
            insights_json={},
            created_at=NOW - timedelta(hours=1),
        )
    )
    await session.flush()
    second = await mastery_mod.refresh_mastery_for_session(session, row.id)
    assert second == ()
    assert node.ewma_mastery == pytest.approx(first[0].after)


def test_mastered_threshold_falls_back_from_canonical_to_override_to_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert mastery_mod.mastered_threshold() == pytest.approx(0.85)
    _replace_flags(monkeypatch, reinjection={}, insights={})
    assert mastery_mod.mastered_threshold() == pytest.approx(
        mastery_mod.DEFAULT_MASTERED_THRESHOLD
    )
    _patch_flags(monkeypatch, insights={"mastered_threshold": 0.9})
    assert mastery_mod.mastered_threshold() == pytest.approx(0.9)
    assert mastery_mod.is_mastered(0.95) is True
    assert mastery_mod.is_mastered(0.9) is False  # the threshold is a ceiling


async def test_mastered_nodes_leave_the_reinjection_plan(session: Any) -> None:
    _row, _ids = await make_session(session, acoustic={})
    node = await make_node(session, mastery=0.84)
    card = await make_card(session, node, due_at=NOW - timedelta(days=1))
    plan = await select_card_targets(session, USER, now=NOW, rng=random.Random(0))
    assert [target.target_id for target in plan] == [str(card.id)]
    await make_review(
        session, card, rating=4, mode="spontaneous_live", when=NOW - timedelta(minutes=30)
    )
    await mastery_mod.apply_review_mastery(session, USER, after=None)
    assert node.ewma_mastery > 0.85
    empty = await select_card_targets(session, USER, now=NOW, rng=random.Random(0))
    assert empty == []


# --------------------------------------------------------------------------- #
# Evidence payload: v2 multimodal, v1 untouched
# --------------------------------------------------------------------------- #
async def test_v2_evidence_carries_acoustics_mastery_and_the_four_metrics(
    session: Any,
) -> None:
    row, ids = await make_session(session)
    ids["u1"].wpm = 110.0
    ids["u1"].filler_count = 2
    ids["u2"].wpm = 90.0
    ids["u2"].mean_length_run = 6.0
    await session.flush()
    node = await make_node(session, mastery=0.7)
    card = await make_card(session, node)
    await make_review(
        session, card, rating=4, mode="spontaneous_live", when=NOW - timedelta(hours=1)
    )
    changes = await mastery_mod.refresh_mastery_for_session(session, row.id)
    evidence = await build_evidence(
        session, row.id, version=2, mastery_changes=changes, router=FakeRouter()
    )
    payload = evidence.prompt_payload()
    assert payload["version"] == 2
    assert len(payload["acoustic_evidence"]) == 2
    assert "mastery" in payload and payload["mastery"]["threshold"] == pytest.approx(0.85)
    assert payload["mastery"]["changes"][0]["node_id"] == str(node.id)
    assert set(payload["fluency_metrics"]) == {
        "wpm",
        "fillers_per_100w",
        "mean_length_run",
        "long_pauses",
    }
    assert payload["fluency_metrics"]["wpm"] > 0
    assert len(payload["existing_error_nodes"]) == 1
    assert payload["existing_error_nodes"][0]["mastered"] in {True, False}
    assert payload["existing_error_nodes"][0]["mastery_movement"] is not None


async def test_v1_evidence_stays_text_only(session: Any) -> None:
    row, _ids = await make_session(session)
    evidence = await build_evidence(session, row.id)
    payload = evidence.prompt_payload()
    assert set(payload) == {
        "session",
        "learner_profile",
        "utterances",
        "existing_error_nodes",
        "taxonomy",
        "activity_map",
        "fluency_metrics",
        "limits",
    }
    assert evidence.version == 1
    assert evidence.acoustic == ()


async def test_v2_evidence_ignores_acoustic_columns_of_non_learner_turns(
    session: Any,
) -> None:
    row, ids = await make_session(session, acoustic={"u1": DEFAULT_DEVIATIONS["u1"]})
    ids["t1"].azure_capt_json = acoustic_payload(
        ids["t1"].id, DEFAULT_DEVIATIONS["u2"]
    )
    await session.flush()
    evidence = await v2_bundle(session, row)
    assert {item.utterance_id for item in evidence.acoustic} == {str(ids["u1"].id)}


async def test_acoustic_evidence_of_an_uncitable_turn_is_not_sent_to_the_model(
    session: Any,
) -> None:
    row, ids = await make_session(
        session,
        turns=(
            ("u1", "learner", "", None),
            ("u2", "learner", "a real turn", None),
        ),
        acoustic={},
    )
    ids["u1"].azure_capt_json = acoustic_payload(ids["u1"].id, DEFAULT_DEVIATIONS["u1"])
    await session.flush()
    evidence = await v2_bundle(session, row)
    assert evidence.acoustic == ()
    assert all(
        item["utterance_id"] != str(ids["u1"].id)
        for item in evidence.prompt_payload()["acoustic_evidence"]
    )


async def test_v2_bundle_from_mapping_round_trips_its_prompt_payload(session: Any) -> None:
    row, _ids = await make_session(session)
    node = await make_node(session, mastery=0.7)
    card = await make_card(session, node)
    await make_review(session, card, rating=3, mode="shadowing_take", when=NOW - timedelta(hours=3))
    changes = await mastery_mod.refresh_mastery_for_session(session, row.id)
    evidence = await build_evidence(
        session, row.id, version=2, mastery_changes=changes, router=FakeRouter()
    )
    rebuilt = EvidenceBundle.from_mapping(evidence.prompt_payload())
    assert rebuilt.version == 2
    assert rebuilt.session_id == evidence.session_id
    assert [item.utterance_id for item in rebuilt.acoustic] == [
        item.utterance_id for item in evidence.acoustic
    ]
    assert [change.node_id for change in rebuilt.mastery_changes] == [
        change.node_id for change in evidence.mastery_changes
    ]
    assert rebuilt.mastery_ceiling() == pytest.approx(0.85)


async def test_session_has_learner_evidence_uses_the_verbatim_not_the_stream(
    session: Any,
) -> None:
    stream_only, _ = await make_session(
        session, turns=(("u1", "learner", "", "only the dialogue STT"),), acoustic={}
    )
    assert await session_has_learner_evidence(session, stream_only.id) is False
    whitespace, _ = await make_session(
        session, turns=(("u1", "learner", "   ", None),), acoustic={}
    )
    assert await session_has_learner_evidence(session, whitespace.id) is False
    normal, _ = await make_session(session, turns=(("u1", "learner", "a real turn", None),), acoustic={})
    assert await session_has_learner_evidence(session, normal.id) is True
    with pytest.raises(InsightsEvidenceError):
        await session_has_learner_evidence(session, uuid.uuid4())


# --------------------------------------------------------------------------- #
# Synthesizer: the v2 prompt and the v1 baseline
# --------------------------------------------------------------------------- #
def test_v2_prompt_extends_the_canonical_a3_prompt() -> None:
    canonical = default_prompt().rstrip()
    prompt = v2_prompt()
    assert prompt.startswith(canonical)
    assert "V2 ADDENDUM" in prompt
    for rule in ("16.", "17.", "18.", "19.", "20."):
        assert rule in prompt
    assert prompt_fingerprint([type("M", (), {"content": prompt})()]) != prompt_fingerprint(
        [type("M", (), {"content": canonical})()]
    )


async def test_v1_messages_send_the_canonical_prompt_byte_for_byte(session: Any) -> None:
    row, _ids = await make_session(session)
    evidence = await build_evidence(session, row.id)
    messages = build_messages(evidence)
    assert messages[0].content == default_prompt()
    assert "there is no acoustic evidence" in messages[1].content


async def test_v2_messages_describe_the_acoustic_evidence(session: Any) -> None:
    row, _ids = await make_session(session)
    evidence = await v2_bundle(session, row)
    messages = build_messages(evidence)
    assert messages[0].content == v2_prompt()
    assert "acoustic_evidence" in messages[1].content
    assert "there is no acoustic evidence" not in messages[1].content
    assert '"version": 2' in messages[1].content


# --------------------------------------------------------------------------- #
# Validator: anchored pronunciation findings
# --------------------------------------------------------------------------- #
async def test_anchored_finding_survives_and_copies_the_measurement(session: Any) -> None:
    row, ids = await make_session(session)
    evidence = await v2_bundle(session, row)
    document = insight_doc(
        str(row.id),
        pronunciations=[finding("Ship", "ɪ", "iː", "vowel_collapse", 58.0, str(ids["u1"].id))],
    )
    report = validated(evidence, document)
    kept = report.insights.model_dump(mode="json")["pronunciation_findings"]
    assert len(kept) == 1
    assert kept[0]["word"] == "ship"
    assert kept[0]["score"] == pytest.approx(58.0)
    assert report.dropped_count == 0


async def test_unanchored_finding_is_dropped(session: Any) -> None:
    row, ids = await make_session(session)
    evidence = await v2_bundle(session, row)
    document = insight_doc(
        str(row.id),
        pronunciations=[finding("train", "eɪ", "ɛ", "vowel_collapse", 58.0, str(ids["u1"].id))],
    )
    report = validated(evidence, document)
    assert report.insights.model_dump(mode="json")["pronunciation_findings"] == []
    assert reasons(report) == {"unanchored"}


async def test_finding_from_an_utterance_without_measurement_is_dropped(
    session: Any,
) -> None:
    row, ids = await make_session(session, acoustic={"u1": DEFAULT_DEVIATIONS["u1"]})
    evidence = await v2_bundle(session, row)
    document = insight_doc(
        str(row.id),
        pronunciations=[finding("ship", "ɪ", "iː", "vowel_collapse", 58.0, str(ids["u2"].id))],
    )
    report = validated(evidence, document)
    assert report.insights.model_dump(mode="json")["pronunciation_findings"] == []
    assert reasons(report) == {"no_acoustic_evidence"}


async def test_finding_taxonomy_must_match_the_measurement(session: Any) -> None:
    row, ids = await make_session(session)
    evidence = await v2_bundle(session, row)
    document = insight_doc(
        str(row.id),
        pronunciations=[
            finding("ship", "ɪ", "iː", "stress_timing", 58.0, str(ids["u1"].id))
        ],
    )
    report = validated(evidence, document)
    assert report.insights.model_dump(mode="json")["pronunciation_findings"] == []
    assert reasons(report) == {"unanchored"}


async def test_finding_ipa_pair_must_match_the_measurement(session: Any) -> None:
    row, ids = await make_session(session)
    evidence = await v2_bundle(session, row)
    document = insight_doc(
        str(row.id),
        pronunciations=[
            finding("ship", "ɪ", "e", "vowel_collapse", 58.0, str(ids["u1"].id))
        ],
    )
    report = validated(evidence, document)
    assert report.insights.model_dump(mode="json")["pronunciation_findings"] == []
    assert reasons(report) == {"ipa_not_measured"}


async def test_finding_score_must_match_the_measurement(session: Any) -> None:
    row, ids = await make_session(session)
    evidence = await v2_bundle(session, row)
    document = insight_doc(
        str(row.id),
        pronunciations=[
            finding("ship", "ɪ", "iː", "vowel_collapse", 58.0 + SCORE_TOLERANCE + 1, str(ids["u1"].id))
        ],
    )
    report = validated(evidence, document)
    assert report.insights.model_dump(mode="json")["pronunciation_findings"] == []
    assert reasons(report) == {"score_not_measured"}


async def test_finding_source_must_match_the_measuring_engine(session: Any) -> None:
    row, ids = await make_session(session)
    evidence = await v2_bundle(session, row)
    document = insight_doc(
        str(row.id),
        pronunciations=[
            finding("ship", "ɪ", "iː", "vowel_collapse", 58.0, str(ids["u1"].id), source="local")
        ],
    )
    report = validated(evidence, document)
    assert report.insights.model_dump(mode="json")["pronunciation_findings"] == []
    assert reasons(report) == {"unknown_acoustic_source"}


async def test_finding_must_cite_a_learner_turn(session: Any) -> None:
    row, ids = await make_session(session, acoustic={})
    ids["t1"].azure_capt_json = acoustic_payload(
        ids["t1"].id, DEFAULT_DEVIATIONS["u2"]
    )
    await session.flush()
    evidence = await v2_bundle(session, row)
    document = insight_doc(
        str(row.id),
        pronunciations=[
            finding("timeline", "ˈtaɪmlaɪn", "taɪmˈlaɪn", "stress_timing", 63.0, str(ids["t1"].id))
        ],
    )
    report = validated(evidence, document)
    assert report.insights.model_dump(mode="json")["pronunciation_findings"] == []
    assert reasons(report) <= {"invalid_utterance", "no_acoustic_evidence"}


async def test_pronunciation_findings_respect_the_configured_cap(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    row, ids = await make_session(
        session,
        acoustic={
            "u1": [
                deviation("vowel_collapse", "ship", "ɪ", "iː", 58.0, "vowel_i_ih_merge"),
                deviation("vowel_collapse", "full", "ʊ", "uː", 61.0, "vowel_u_uh_merge"),
            ],
            "u2": [
                deviation("vowel_collapse", "said", "ɛ", "æ", 62.0, "vowel_e_ae_merge"),
            ],
        },
    )
    _patch_flags(monkeypatch, insights={"max_pronunciation_findings": 2})
    evidence = await v2_bundle(session, row)
    document = insight_doc(
        str(row.id),
        pronunciations=[
            finding("ship", "ɪ", "iː", "vowel_collapse", 58.0, str(ids["u1"].id)),
            finding("full", "ʊ", "uː", "vowel_collapse", 61.0, str(ids["u1"].id)),
            finding("said", "ɛ", "æ", "vowel_collapse", 62.0, str(ids["u2"].id)),
        ],
    )
    report = validated(evidence, document)
    assert len(report.insights.model_dump(mode="json")["pronunciation_findings"]) == 2
    assert "over_limit" in reasons(report)


async def test_v2_acoustic_pattern_requires_a_measured_deviation(session: Any) -> None:
    row, ids = await make_session(session)
    evidence = await v2_bundle(session, row)
    invented = pattern(
        "vowel_collapse",
        "vowel_i_ih_merge",
        str(ids["u2"].id),
        "is very important to align",
    )
    document = insight_doc(str(row.id), patterns=[invented])
    report = validated(evidence, document)
    assert report.insights.model_dump(mode="json")["error_patterns"] == []
    assert "unanchored_acoustic_pattern" in reasons(report)


async def test_v2_acoustic_pattern_with_a_measured_deviation_survives(session: Any) -> None:
    row, ids = await make_session(session)
    evidence = await v2_bundle(session, row)
    measured = pattern(
        "stress_timing",
        "lexical_stress_shift",
        str(ids["u2"].id),
        "the timeline is tight",
    )
    document = insight_doc(str(row.id), patterns=[measured])
    report = validated(evidence, document)
    assert len(report.insights.model_dump(mode="json")["error_patterns"]) == 1
    assert report.dropped_count == 0


async def test_v2_acoustic_pattern_key_must_be_canonical(session: Any) -> None:
    row, ids = await make_session(session)
    evidence = await v2_bundle(session, row)
    invented_key = pattern(
        "stress_timing",
        "invented_stress_rule",
        str(ids["u2"].id),
        "the timeline is tight",
    )
    report = validated(evidence, insight_doc(str(row.id), patterns=[invented_key]))
    assert report.insights.model_dump(mode="json")["error_patterns"] == []
    assert "unanchored_acoustic_pattern" in reasons(report)


async def test_v1_validator_still_empties_pronunciation_findings(session: Any) -> None:
    row, ids = await make_session(session)
    evidence = await build_evidence(session, row.id)
    document = insight_doc(
        str(row.id),
        pronunciations=[finding("ship", "ɪ", "iː", "vowel_collapse", 58.0, str(ids["u1"].id))],
    )
    report = validate_insights(session_insights_model().model_validate(document), evidence)
    assert report.insights.model_dump(mode="json")["pronunciation_findings"] == []
    assert reasons(report) == {"v1_no_acoustic_evidence"}


async def test_native_control_session_yields_zero_findings_and_patterns(
    session: Any,
) -> None:
    row, ids = await make_session(
        session,
        turns=(
            (
                "u1",
                "learner",
                "I pushed the copy fix to staging yesterday, and the client signed off on the revised scope this morning.",
                None,
            ),
            ("t1", "tutor", "Great, so what is left for the demo?", None),
        ),
        acoustic={"u1": []},
    )
    evidence = await v2_bundle(session, row)
    document = insight_doc(
        str(row.id),
        patterns=[
            pattern(
                "vowel_collapse",
                "vowel_e_ae_merge",
                str(ids["u1"].id),
                "staging yesterday",
            )
        ],
        pronunciations=[
            finding("staging", "eɪ", "ɛ", "vowel_collapse", 55.0, str(ids["u1"].id)),
            finding("scope", "oʊ", "ɔ", "vowel_collapse", 60.0, str(ids["u1"].id)),
        ],
    )
    report = validated(evidence, document)
    kept = report.insights.model_dump(mode="json")
    assert kept["pronunciation_findings"] == []
    assert kept["error_patterns"] == []
    assert report.dropped_count == 3


# --------------------------------------------------------------------------- #
# Validator: phonetic card ↔ activity link
# --------------------------------------------------------------------------- #
async def test_phonetic_card_with_a_linked_activity_survives(session: Any) -> None:
    row, ids = await make_session(session)
    evidence = await v2_bundle(session, row)
    document = insight_doc(
        str(row.id),
        patterns=[
            pattern("stress_timing", "lexical_stress_shift", str(ids["u2"].id), "the timeline is tight")
        ],
        cards=[phonetic_card(0, "The project stayed on the timeline the client agreed.")],
        activities=[activity("shadowing", "Ritmo e acento: timeline", 0)],
    )
    report = validated(evidence, document)
    kept = report.insights.model_dump(mode="json")
    assert len(kept["cards"]) == 1
    assert len(kept["activities"]) == 1
    assert report.dropped_count == 0


async def test_phonetic_card_without_a_phonetic_activity_is_dropped(
    session: Any,
) -> None:
    row, ids = await make_session(session)
    evidence = await v2_bundle(session, row)
    document = insight_doc(
        str(row.id),
        patterns=[
            pattern("stress_timing", "lexical_stress_shift", str(ids["u2"].id), "the timeline is tight")
        ],
        cards=[phonetic_card(0, "The project stayed on the timeline the client agreed.")],
        activities=[],
    )
    report = validated(evidence, document)
    assert report.insights.model_dump(mode="json")["cards"] == []
    assert "phonetic_card_without_activity" in reasons(report)


async def test_text_pattern_card_needs_no_phonetic_activity(session: Any) -> None:
    row, ids = await make_session(session)
    evidence = await v2_bundle(session, row)
    document = insight_doc(
        str(row.id),
        patterns=[pattern("pro_drop_syntax", "missing_dummy_it", str(ids["u2"].id), "is very important")],
        cards=[phonetic_card(0, "It is important that we align the scope.")],
        activities=[activity("self_repair_drill", "Expletivo 'it'", 0)],
    )
    report = validated(evidence, document)
    kept = report.insights.model_dump(mode="json")
    assert len(kept["cards"]) == 1
    assert len(kept["activities"]) == 1
    assert report.dropped_count == 0


# --------------------------------------------------------------------------- #
# Post-processing: version 2 persistence and v1 coexistence
# --------------------------------------------------------------------------- #
def _acoustic_document(row: VoiceSession, ids: Mapping[str, Utterance]) -> dict[str, Any]:
    return insight_doc(
        str(row.id),
        patterns=[
            pattern("stress_timing", "lexical_stress_shift", str(ids["u2"].id), "the timeline is tight")
        ],
        cards=[phonetic_card(0, "The project stayed on the timeline the client agreed.")],
        activities=[activity("shadowing", "Ritmo e acento: timeline", 0)],
        pronunciations=[
            finding("timeline", "ˈtaɪmlaɪn", "taɪmˈlaɪn", "stress_timing", 63.0, str(ids["u2"].id))
        ],
    )


async def test_apply_v2_writes_version_two_and_keeps_the_v1_row(session: Any, bus: Any) -> None:
    row, ids = await make_session(session)
    session.add(
        SessionInsight(
            session_id=row.id,
            version=INSIGHTS_VERSION,
            model="fake/diagnostic_frontier",
            insights_json={"legacy": True},
        )
    )
    await session.flush()
    evidence = await v2_bundle(session, row)
    report = validated(evidence, _acoustic_document(row, ids))
    result = await apply_insights(
        session,
        evidence,
        report.insights,
        audio=recording_audio(),
        commit=False,
    )
    assert result.version == INSIGHTS_VERSION_V2
    rows = (
        await session.execute(
            select(SessionInsight).where(SessionInsight.session_id == row.id)
        )
    ).scalars().all()
    assert {row.version for row in rows} == {INSIGHTS_VERSION, INSIGHTS_VERSION_V2}
    stored = next(row for row in rows if row.version == INSIGHTS_VERSION_V2)
    assert len(stored.insights_json["pronunciation_findings"]) == 1


async def test_v2_acoustic_pattern_creates_the_canonical_error_node(session: Any) -> None:
    row, ids = await make_session(session)
    evidence = await v2_bundle(session, row)
    report = validated(evidence, _acoustic_document(row, ids))
    result = await apply_insights(
        session, evidence, report.insights, audio=recording_audio(), commit=False
    )
    node = await session.get(ErrorNode, result.error_node_ids[0])
    assert node is not None
    assert node.taxonomy == "stress_timing"
    assert node.pattern_key == "lexical_stress_shift"


async def test_phonetic_card_and_activity_share_the_error_node(session: Any) -> None:
    row, ids = await make_session(session)
    evidence = await v2_bundle(session, row)
    report = validated(evidence, _acoustic_document(row, ids))
    result = await apply_insights(
        session, evidence, report.insights, audio=recording_audio(), commit=False
    )
    card = (await session.execute(select(SpokenCard))).scalars().one()
    drill = (await session.execute(select(Activity))).scalars().one()
    assert card.error_node_id == result.error_node_ids[0]
    assert drill.error_node_id == result.error_node_ids[0]
    assert card.target_ipa and card.target_ipa == "ðə ˈprɒdʒɛkt steɪd ɒn ðə ˈtaɪmlaɪn"
    assert drill.type == "shadowing"


async def test_v2_events_carry_the_version(session: Any, bus: Any) -> None:
    row, ids = await make_session(session)
    ready = bus.subscribe("insights.ready")
    created = bus.subscribe("card.created")
    evidence = await v2_bundle(session, row)
    report = validated(evidence, _acoustic_document(row, ids))
    await apply_insights(
        session,
        evidence,
        report.insights,
        audio=recording_audio(),
        commit=True,
        publish=True,
    )
    ready_items = []
    while not ready.empty():
        ready_items.append(ready.get_nowait())
    assert ready_items[0].key == f"{row.id}:{INSIGHTS_VERSION_V2}"
    assert ready_items[0].payload == {"session_id": str(row.id), "version": 2}
    cards = 0
    while not created.empty():
        created.get_nowait()
        cards += 1
    assert cards == 1


def test_resolve_version_accepts_only_the_supported_versions() -> None:
    assert resolve_version(1) == 1
    assert resolve_version("2") == 2
    with pytest.raises(Exception):  # noqa: B017 - typed error family
        resolve_version(3)


# --------------------------------------------------------------------------- #
# Worker: session.audit_complete → v2
# --------------------------------------------------------------------------- #
def test_v2_worker_group_is_registered_in_the_shared_seam() -> None:
    from app.ext.workers.__main__ import GROUPS

    assert GROUPS["insights_v2"] == (
        ("session.audit_complete",),
        "app.ext.insights.worker:handle_v2",
    )
    assert worker.GROUP_V2 == "insights_v2"
    assert worker.EVENTS_V2 == ("session.audit_complete",)
    assert GROUPS["insights"] == (("session.ended",), "app.ext.insights.worker:handle")


async def test_v2_worker_consumes_audit_complete(
    session: Any, bus: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    row, ids = await make_session(session)
    router = FakeRouter()
    router.queue_structured(DIAGNOSTIC_PROFILE, _acoustic_document(row, ids))
    set_router(router)
    monkeypatch.setattr(worker, "session_scope", _fixed_scope(session))
    monkeypatch.setattr(
        "app.ext.insights.postprocess.generate_card_audio", recording_audio()
    )
    try:
        await bus.publish(
            "session.audit_complete",
            str(row.id),
            {"session_id": str(row.id), "status": "complete"},
        )
        handled = await bus.consume(
            ["session.audit_complete"], "insights_v2", worker.handle_v2, block_ms=0
        )
    finally:
        set_router(None)
    assert handled == 1
    stored = (
        await session.execute(
            select(SessionInsight).where(SessionInsight.session_id == row.id)
        )
    ).scalars().all()
    assert [row.version for row in stored] == [INSIGHTS_VERSION_V2]
    assert len(stored[0].insights_json["pronunciation_findings"]) == 1
    assert len((await session.execute(select(SpokenCard))).scalars().all()) == 1
    assert len((await session.execute(select(Activity))).scalars().all()) == 1


async def test_v2_worker_applies_the_review_mastery_before_synthesizing(
    session: Any,
) -> None:
    row, ids = await make_session(session)
    node = await make_node(session, mastery=0.4)
    card = await make_card(session, node)
    await make_review(
        session, card, rating=4, mode="spontaneous_live", when=NOW - timedelta(hours=1)
    )
    router = FakeRouter()
    router.queue_structured(DIAGNOSTIC_PROFILE, insight_doc(str(row.id)))
    outcome = await worker.process_session_v2(
        session, row.id, router=router, audio=recording_audio()
    )
    assert outcome is not None
    assert outcome.result.version == INSIGHTS_VERSION_V2
    assert len(outcome.evidence.mastery_changes) == 1
    change = outcome.evidence.mastery_changes[0]
    assert change.node_id == str(node.id)
    assert change.spontaneous_reviews == 1
    assert node.ewma_mastery == pytest.approx(0.58, abs=1e-3)


async def test_v2_worker_skips_a_session_without_a_verbatim_turn(
    session: Any,
) -> None:
    row, _ids = await make_session(
        session, turns=(("u1", "learner", "", "only the STT stream"),), acoustic={}
    )
    node = await make_node(session, mastery=0.4)
    card = await make_card(session, node)
    await make_review(session, card, rating=4, mode="active_drill", when=NOW)
    outcome = await worker.process_session_v2(session, row.id)
    assert outcome is None
    assert node.ewma_mastery == pytest.approx(0.4)
    assert (await session.execute(select(SessionInsight))).scalars().all() == []


async def test_v2_worker_rejects_an_envelope_without_session_id(session: Any) -> None:
    envelope = Envelope(id="1-1", event="session.audit_complete", key="", payload={})
    with pytest.raises(InsightsError):
        await worker.handle_v2(envelope)


async def test_v2_worker_ignores_other_events(session: Any) -> None:
    envelope = Envelope(id="1-1", event="session.ended", key="x", payload={})
    await worker.handle_v2(envelope)
    assert (await session.execute(select(SessionInsight))).scalars().all() == []


async def test_v1_worker_still_persists_version_one(session: Any) -> None:
    row, ids = await make_session(session)
    router = FakeRouter()
    router.queue_structured(
        DIAGNOSTIC_PROFILE,
        insight_doc(str(row.id), patterns=v1_patterns_evidence(ids)),
    )
    outcome = await worker.process_session(
        session, row.id, router=router, audio=recording_audio()
    )
    assert outcome is not None
    assert outcome.result.version == INSIGHTS_VERSION
    stored = (
        await session.execute(
            select(SessionInsight).where(SessionInsight.session_id == row.id)
        )
    ).scalars().one()
    assert stored.version == INSIGHTS_VERSION


async def test_replaying_the_v2_event_does_not_apply_reviews_twice(
    session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    row, ids = await make_session(session)
    node = await make_node(session, mastery=0.4)
    card = await make_card(session, node)
    await make_review(
        session, card, rating=4, mode="active_drill", when=NOW - timedelta(hours=2)
    )
    router = FakeRouter()
    router.queue_structured(DIAGNOSTIC_PROFILE, _acoustic_document(row, ids))
    router.queue_structured(DIAGNOSTIC_PROFILE, _acoustic_document(row, ids))
    set_router(router)
    monkeypatch.setattr(worker, "session_scope", _fixed_scope(session))
    monkeypatch.setattr(
        "app.ext.insights.postprocess.generate_card_audio", recording_audio()
    )
    envelope = Envelope(
        id="1-1",
        event="session.audit_complete",
        key=str(row.id),
        payload={"session_id": str(row.id), "status": "complete"},
    )
    try:
        await worker.handle_v2(envelope)
        first_mastery = node.ewma_mastery
        first_recurrence = node.recurrence_count
        await worker.handle_v2(envelope)
    finally:
        set_router(None)
    assert node.ewma_mastery == pytest.approx(first_mastery)
    assert node.recurrence_count == first_recurrence
    stored = (
        await session.execute(
            select(SessionInsight).where(SessionInsight.session_id == row.id)
        )
    ).scalars().all()
    assert [row.version for row in stored] == [INSIGHTS_VERSION_V2]


# --------------------------------------------------------------------------- #
# Eval harness: v2 fixtures, native control and honest "not measured"
# --------------------------------------------------------------------------- #
def load_eval_module() -> Any:
    path = REPO_ROOT / "eval" / "eval_synthesizer.py"
    spec = importlib.util.spec_from_file_location("ep_eval_synthesizer_v2", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_eval_score_findings_matches_word_taxonomy_and_utterance() -> None:
    module = load_eval_module()
    gold = [
        module.PhoneticGold("utt_1", "ship", "vowel_collapse"),
        module.PhoneticGold("utt_1", "full", "vowel_collapse"),
    ]
    predictions = [
        module.PronunciationPrediction("SHIP", "vowel_collapse", "utt_1", 58.0),
        module.PronunciationPrediction("train", "vowel_collapse", "utt_1", 60.0),
    ]
    score = module.score_findings(predictions, gold)
    assert score["gold"] == 2
    assert score["predicted"] == 2
    assert score["matched"] == 1
    assert score["precision"] == pytest.approx(0.5)
    assert score["missed"][0]["word"] == "full"
    assert score["false_positives"][0]["word"] == "train"


def test_eval_v2_gates_are_not_measured_without_fixtures() -> None:
    module = load_eval_module()
    report = module.build_v2_report([], thresholds=module.v2_thresholds({}))
    assert report["measured"] is False
    assert report["passed"] is None
    assert report["reason"] == "no v2 fixture in the manifest"
    for gate in report["gates"].values():
        assert gate["measured"] is False
        assert gate["passed"] is None


def test_eval_gate_thresholds_are_the_roadmap_v2_values() -> None:
    module = load_eval_module()
    thresholds = module.v2_thresholds({})
    assert thresholds["syntactic_recall"] == pytest.approx(0.75)
    assert thresholds["phonetic_precision"] == pytest.approx(0.80)
    assert thresholds["native_control_findings"] == 0


def test_eval_offline_replays_the_v2_fixtures_end_to_end() -> None:
    module = load_eval_module()
    manifest = module.load_manifest(module.DEFAULT_MANIFEST)
    fixtures = module.load_v2_fixtures(manifest)
    assert [fixture.name for fixture in fixtures] == ["phonetic_standup", "native_control"]
    module.validate_fixture_documents(fixtures)
    results = asyncio.run(module.run_offline(fixtures, prompt=None, max_tokens=1000))
    report = module.build_v2_report(results, thresholds=module.v2_thresholds(manifest))
    assert report["measured"] is True
    assert report["passed"] is True
    assert report["gates"]["syntactic_recall"]["value"] == pytest.approx(1.0)
    assert report["gates"]["phonetic_precision"]["value"] == pytest.approx(1.0)
    assert report["native_control"]["findings"] == 0
    assert report["native_control"]["patterns"] == 0
    assert report["gates"]["native_control"]["passed"] is True


async def test_eval_native_control_gate_fails_if_a_finding_survives() -> None:
    module = load_eval_module()
    manifest = module.load_manifest(module.DEFAULT_MANIFEST)
    fixtures = {fixture.name: fixture for fixture in module.load_v2_fixtures(manifest)}
    control = fixtures["native_control"]
    assert control.native_control is True
    result = module.SessionResult(
        fixture=control,
        predictions=(),
        dropped=(),
        cost_usd=0.0,
        score={},
        findings=(module.PronunciationPrediction("staging", "vowel_collapse", "utt_n1", 50.0),),
    )
    report = module.build_v2_report(
        [result], thresholds=module.v2_thresholds(manifest)
    )
    assert report["gates"]["native_control"]["measured"] is True
    assert report["gates"]["native_control"]["passed"] is False
    assert report["passed"] is False


def test_eval_main_offline_passes_both_v1_and_v2_gates(tmp_path: Path) -> None:
    module = load_eval_module()
    out = tmp_path / "report.json"
    assert module.main(["--out", str(out)]) == 0
    report = module.json.loads(out.read_text(encoding="utf-8"))
    assert report["passed"] is True
    assert report["v2"]["measured"] is True
    assert report["v2"]["passed"] is True
    assert report["v2"]["mode"] == "offline-fixture"

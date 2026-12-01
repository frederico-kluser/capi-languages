"""Tests for the insights synthesizer (ROADMAP §7 T3.5).

What is proven here, in the order of the acceptance criteria:

* the evidence payload is the *verbatim* transcript by ``utterance_id`` plus the
  learner profile, the 10 most similar error nodes, the taxonomy, the activity map
  and the measured fluency metrics — ``transcript_stream`` never appears;
* the synthesizer calls ``diagnostic_frontier`` with the canonical Appendix A.3
  prompt and the ``session_insights`` schema, and parses the answer into the
  generated Pydantic model;
* the evidence validator rejects an unknown ``utterance_id`` and a quote that is not
  in the verbatim, drops acoustic taxonomies and **always** empties
  ``pronunciation_findings`` in v1;
* post-processing is an idempotent upsert: reprocessing a session duplicates no
  node, card or activity and does not count the recurrence twice;
* cards get a new FSRS state, the canonical retention and T3.4 audio; activities get
  the strand of the taxonomy→activity map; both respect the caps of
  ``flags.yaml['insights']``;
* ``error_nodes`` are deduplicated by cosine similarity inside the taxonomy;
* ``insights.ready`` and ``card.created`` are published (and ``card.created`` is
  deduplicated by the bus on a replay);
* the worker renders the ``session.ended`` contract and is registered as the
  ``insights`` group.

Every provider is offline: ``FakeRouter``/a stub router, a fake audio generator and
the in-memory event bus of the ``bus`` fixture.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import sys
import uuid
from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from sqlalchemy import select

REPO_ROOT = Path(__file__).resolve().parents[2]
ROUTER_PACKAGE = REPO_ROOT / "packages" / "llm_router"
if str(ROUTER_PACKAGE) not in sys.path:
    # The package is a sibling of backend/ and is not installed in every venv.
    sys.path.insert(0, str(ROUTER_PACKAGE))

from app.ext.core import config as ext_config  # noqa: E402
from app.ext.core.clock import frozen_time  # noqa: E402
from app.ext.db.models import (  # noqa: E402
    Activity,
    ErrorNode,
    ProviderUsage,
    SessionInsight,
    SpokenCard,
    Utterance,
    VoiceSession,
)
from app.ext.events.bus import Envelope  # noqa: E402
from app.ext.insights import worker  # noqa: E402
from app.ext.insights.contracts import insight_limits, session_insights_model  # noqa: E402
from app.ext.insights.errors import (  # noqa: E402
    InsightsError,
    InsightsEvidenceError,
    InsightsSynthesisError,
)
from app.ext.insights.evidence import (  # noqa: E402
    EvidenceBundle,
    build_evidence,
    compute_fluency_metrics,
    normalise_text,
)
from app.ext.insights.postprocess import (  # noqa: E402
    CARD_CREATED_EVENT,
    INSIGHTS_READY_EVENT,
    INSIGHTS_VERSION,
    apply_insights,
    dedup_similarity,
    observe_failure,
)
from app.ext.insights.synthesizer import (  # noqa: E402
    DIAGNOSTIC_PROFILE,
    default_prompt,
    synthesize,
)
from app.ext.insights.validate import ACOUSTIC_TAXONOMIES, validate_insights  # noqa: E402
from app.ext.srs.cards import as_utc  # noqa: E402
from llm_router import FakeRouter, SchemaValidationError, StructuredResult, Usage, set_router  # noqa: E402

NOW = datetime(2026, 12, 1, 18, 30, tzinfo=UTC)
USER = 7
EMBEDDING_SIZE = 1536

LEARNER_TURNS: tuple[tuple[str, str, str | None], ...] = (
    (
        "learner",
        "So, um, is very important to align the timeline before we commit, I think.",
        "So it is very important to align the timeline before we commit, I think.",
    ),
    ("tutor", "Why is it important? Give me the number.", None),
    (
        "learner",
        "Because the client asked for a discount and we gave, and now we need to make a fast decision about the escopo.",
        "Because the client asked for a discount and we gave, and now we need to make a fast decision about the scope.",
    ),
    (
        "learner",
        "Honestly, I'll see if I can, but, you know, maybe is not possible this week.",
        None,
    ),
    ("other", "Can you deliver by Friday?", None),
)


# --------------------------------------------------------------------------- #
# Builders
# --------------------------------------------------------------------------- #
def _vector(*weights: float) -> list[float]:
    """A 1536-dim vector (the column dimension) with the given leading weights."""
    values = [0.0] * EMBEDDING_SIZE
    for index, weight in enumerate(weights):
        values[index] = weight
    return values


class StubEmbedRouter(FakeRouter):
    """``FakeRouter`` whose ``embed`` is deterministic and controlled by the test."""

    def __init__(self, embedder: Callable[[str], list[float]]) -> None:
        super().__init__()
        self.embedder = embedder
        self.embed_calls: list[list[str]] = []

    async def embed(self, texts: Any) -> list[list[float]]:
        self.embed_calls.append(list(texts))
        return [self.embedder(text) for text in texts]


class WrongShapeRouter(FakeRouter):
    """Returns a document the generated model refuses (to prove the parse guard)."""

    async def structured(self, profile: str, messages: Any, schema: Any, **kwargs: Any) -> StructuredResult:
        payload = {
            "session_id": "00000000-0000-4000-8000-000000000000",
            "summary_pt": "x",
            "strengths": [],
            "error_patterns": [
                {
                    "taxonomy": "not_a_taxonomy",
                    "pattern_key": "x",
                    "evidence": [{"utterance_id": "utt", "quote": "x"}],
                    "correction": "x",
                    "explanation_pt": "x",
                    "severity": 1,
                    "is_recurring": False,
                    "matched_error_node_id": None,
                }
            ],
            "collocations_missed": [],
            "pragmatic_note": None,
            "pronunciation_findings": [],
            "fluency_metrics": {
                "wpm": 0,
                "fillers_per_100w": 0,
                "mean_length_run": 0,
                "long_pauses": 0,
            },
            "cards": [],
            "activities": [],
            "suggested_words": [],
            "next_session_focus": [],
        }
        usage = Usage(provider="fake", model="fake/wrong", profile=profile, cost_usd=0.0)
        return StructuredResult(data=payload, usage=usage)


async def make_session(
    session: Any,
    *,
    user_id: int = USER,
    turns: tuple[tuple[str, str, str | None], ...] = LEARNER_TURNS,
) -> VoiceSession:
    row = VoiceSession(
        user_id=user_id,
        kind="roleplay",
        engine="cascade",
        persona="sceptical_director",
        scenario="Negotiating scope and deadline.",
    )
    session.add(row)
    await session.flush()
    for index, (speaker, verbatim, stream) in enumerate(turns):
        session.add(
            Utterance(
                session_id=row.id,
                user_id=user_id,
                turn_index=index + 1,
                speaker=speaker,
                transcript_verbatim=verbatim,
                transcript_stream=stream,
            )
        )
    await session.flush()
    return row


async def add_node(
    session: Any,
    *,
    taxonomy: str = "pro_drop_syntax",
    pattern_key: str = "missing_dummy_it",
    description: str = "Sujeito expletivo 'it' omitido no início da oração.",
    embedding: list[float] | None = None,
    recurrence: int = 1,
    mastery: float = 0.5,
    user_id: int = USER,
) -> ErrorNode:
    node = ErrorNode(
        user_id=user_id,
        taxonomy=taxonomy,
        pattern_key=pattern_key,
        description=description,
        recurrence_count=recurrence,
        ewma_mastery=mastery,
        embedding=embedding,
    )
    session.add(node)
    await session.flush()
    return node


def insight_payload(
    session_id: str,
    *,
    patterns: list[dict[str, Any]] | None = None,
    cards: list[dict[str, Any]] | None = None,
    activities: list[dict[str, Any]] | None = None,
    strengths: list[dict[str, Any]] | None = None,
    collocations: list[dict[str, Any]] | None = None,
    pragmatic: dict[str, Any] | None = None,
    pronunciation: list[dict[str, Any]] | None = None,
    suggested: list[dict[str, Any]] | None = None,
    focus: list[str] | None = None,
) -> dict[str, Any]:
    """A schema-valid ``SessionInsights`` document for the fake provider."""
    return {
        "session_id": session_id,
        "summary_pt": "Negociação de escopo: dois padrões claros e uma colocação literal.",
        "strengths": strengths or [],
        "error_patterns": patterns or [],
        "collocations_missed": collocations or [],
        "pragmatic_note": pragmatic,
        "pronunciation_findings": pronunciation or [],
        "fluency_metrics": {
            "wpm": 0.0,
            "fillers_per_100w": 0.0,
            "mean_length_run": 0.0,
            "long_pauses": 0,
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
    recurring: bool = False,
    node_id: str | None = None,
    correction: str = "It's very important to align the timeline.",
    explanation: str = "O português dispensa o expletivo; o inglês exige 'it'.",
) -> dict[str, Any]:
    return {
        "taxonomy": taxonomy,
        "pattern_key": pattern_key,
        "evidence": [{"utterance_id": utterance_id, "quote": quote}],
        "correction": correction,
        "explanation_pt": explanation,
        "severity": severity,
        "is_recurring": recurring,
        "matched_error_node_id": node_id,
    }


def card(
    reference: int | None,
    sentence: str,
    *,
    cue: str = "Explique ao diretor por que o cronograma precisa ser alinhado.",
    tags: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "error_pattern_ref": reference,
        "prompt_cue_pt": cue,
        "target_sentence": sentence,
        "registers": {
            "casual": f"Casual: {sentence}",
            "native": sentence,
            "formal": f"Formal: {sentence}",
        },
        "target_ipa": "ɪts ˈvɛri ɪmˈpɔːrtənt",
        "pb_trap_tip_pt": "Não comece a frase com 'is'.",
        "tags": tags or ["work"],
    }


def activity(
    activity_type: str, title: str, reference: int | None, *, minutes: int = 5
) -> dict[str, Any]:
    return {
        "type": activity_type,
        "title": title,
        "why_pt": "O padrão apareceu nesta sessão.",
        "error_pattern_ref": reference,
        "payload": {"items": ["one", "two"]},
        "estimated_minutes": minutes,
    }


def sentence_insights(payload: Mapping[str, Any]) -> Any:
    return session_insights_model().model_validate(payload)


def validated(outcome: Any, report: Any) -> Any:
    """The validated document carrying the provider model of the synthesis outcome."""
    return dataclasses.replace(outcome, insights=report.insights)


def canonical_payload(session_id: str, utterance_ids: list[str]) -> dict[str, Any]:
    """Two patterns, three cards, two activities, all with valid evidence."""
    first, second = utterance_ids[0], utterance_ids[1]
    return insight_payload(
        session_id,
        patterns=[
            pattern("pro_drop_syntax", "missing_dummy_it", first, "is very important to align"),
            pattern(
                "collocation_gap",
                "literal_collocation",
                second,
                "make a fast decision",
                correction="We need to make a quick decision.",
                explanation="Decisão pede 'quick', não 'fast'.",
            ),
        ],
        cards=[
            card(0, "It's very important that we align the timeline before we commit."),
            card(1, "We need to make a quick decision about the scope."),
            card(1, "We need to make a quick call on the scope."),
        ],
        activities=[
            activity("self_repair_drill", "Sujeito expletivo em dez frases", 0),
            activity("chunk_drill", "Blocos: make a quick decision", 1),
        ],
        strengths=[
            {
                "text": "Você ligou o pedido de desconto ao impacto no cronograma.",
                "evidence": [second],
            }
        ],
        collocations=[
            {
                "user_said": "make a fast decision",
                "better": {
                    "casual": "make a quick call",
                    "native": "make a quick decision",
                    "formal": "reach a decision promptly",
                },
                "evidence": [second],
            }
        ],
        suggested=[
            {
                "term": "escopo",
                "reason_pt": "Você disse 'escopo' em português no meio da frase.",
                "evidence": [second],
            }
        ],
        focus=["missing_dummy_it"],
    )


def recording_audio(url: str = "https://minio.test/cards/x/target_1.0.mp3") -> Any:
    """A fake T3.4 generator that records the cards it was asked to synthesize."""
    calls: list[Mapping[str, Any]] = []

    async def generate(payload: Mapping[str, Any]) -> Mapping[str, Any]:
        calls.append(payload)
        return {"reference_audio_url": url}

    generate.calls = calls  # type: ignore[attr-defined]
    return generate


def failing_audio(message: str = "provider down") -> Any:
    async def generate(payload: Mapping[str, Any]) -> Mapping[str, Any]:
        raise RuntimeError(message)

    return generate


async def learner_utterance_ids(session: Any, session_id: uuid.UUID) -> list[str]:
    statement = (
        select(Utterance)
        .where(Utterance.session_id == session_id, Utterance.speaker == "learner")
        .order_by(Utterance.turn_index)
    )
    return [str(row.id) for row in (await session.execute(statement)).scalars().all()]


def collect_events(bus: Any, event: str) -> Any:
    queue = bus.subscribe(event)
    return queue


def drain(queue: Any) -> list[Envelope]:
    items: list[Envelope] = []
    while not queue.empty():
        items.append(queue.get_nowait())
    return items


# --------------------------------------------------------------------------- #
# Evidence
# --------------------------------------------------------------------------- #
async def test_evidence_is_verbatim_by_utterance_and_never_the_stream(session: Any) -> None:
    row = await make_session(session)
    evidence = await build_evidence(session, row.id, router=StubEmbedRouter(_vector))
    assert evidence.session_id == str(row.id)
    assert evidence.kind == "roleplay"
    assert evidence.persona == "sceptical_director"
    assert len(evidence.utterances) == 5
    verbatims = evidence.verbatims()
    rendered = evidence.prompt_json()
    assert "So it is very important to align the timeline" not in rendered
    assert "about the scope." not in rendered
    assert "about the escopo." in rendered
    assert "So it is very important to align the timeline" not in verbatims.values()
    assert evidence.has_learner_evidence()
    assert {item.speaker for item in evidence.utterances} == {"learner", "tutor", "other"}


async def test_evidence_carries_profile_taxonomy_activity_map_and_ten_nodes(session: Any) -> None:
    row = await make_session(session)
    for index in range(12):
        await add_node(
            session,
            pattern_key=f"pattern_{index}",
            description=f"descrição do padrão {index} expletivo align timeline",
            embedding=_vector(1.0, index / 100.0),
        )
    evidence = await build_evidence(
        session,
        row.id,
        learner_profile={"level": "B2", "professional_domain": "product", "goals": ["C1"]},
        router=StubEmbedRouter(_vector),
    )
    assert len(evidence.similar_error_nodes) == 10
    assert evidence.learner_profile.level == "B2"
    assert evidence.learner_profile.professional_domain == "product"
    assert evidence.learner_profile.goals == ("C1",)
    assert len(evidence.taxonomy) == 8
    assert len(evidence.activity_map) == 9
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
    assert payload["limits"]["cards"] == insight_limits()["cards"]


async def test_evidence_orders_nodes_by_hybrid_similarity(session: Any) -> None:
    row = await make_session(session)
    far = await add_node(
        session,
        taxonomy="collocation_gap",
        pattern_key="literal_collocation",
        description="colocação literal em outro campo semântico",
        embedding=_vector(0.1, 1.0),
    )
    near = await add_node(
        session,
        pattern_key="missing_dummy_it",
        description="is very important to align the timeline before we commit",
        embedding=_vector(1.0),
    )
    evidence = await build_evidence(
        session, row.id, router=StubEmbedRouter(lambda _text: _vector(1.0))
    )
    ranked = [node.id for node in evidence.similar_error_nodes]
    assert ranked[0] == str(near.id)
    assert str(far.id) in ranked


async def test_evidence_without_verbatim_has_no_learner_evidence(session: Any) -> None:
    row = await make_session(
        session,
        turns=(
            ("learner", "", "a stream transcript that is not evidence"),
            ("tutor", "", None),
        ),
    )
    evidence = await build_evidence(session, row.id, router=StubEmbedRouter(_vector))
    assert not evidence.has_learner_evidence()
    assert evidence.utterances == ()


async def test_evidence_rejects_unknown_session(session: Any) -> None:
    with pytest.raises(InsightsEvidenceError):
        await build_evidence(session, uuid.uuid4())
    with pytest.raises(InsightsEvidenceError):
        await build_evidence(session, "not-a-uuid")


def test_fluency_metrics_are_derived_from_the_utterance_columns() -> None:
    class Row:
        def __init__(self, speaker: str, verbatim: str, **values: Any) -> None:
            self.speaker = speaker
            self.transcript_verbatim = verbatim
            self.wpm = values.get("wpm")
            self.filler_count = values.get("filler_count")
            self.mean_length_run = values.get("mean_length_run")
            self.long_pause_count = values.get("long_pause_count")

    rows = [
        Row("learner", "one two three four", wpm=100.0, filler_count=2, mean_length_run=4.0, long_pause_count=1),
        Row("learner", "five six", wpm=130.0, filler_count=0, mean_length_run=3.0, long_pause_count=2),
        Row("tutor", "seven eight nine ten eleven", wpm=300.0, filler_count=9),
    ]
    metrics = compute_fluency_metrics(rows)
    assert metrics["wpm"] == pytest.approx((100.0 * 4 + 130.0 * 2) / 6, abs=0.01)
    assert metrics["fillers_per_100w"] == pytest.approx(100 * 2 / 6, abs=0.01)
    assert metrics["mean_length_run"] == pytest.approx((4.0 * 4 + 3.0 * 2) / 6, abs=0.01)
    assert metrics["long_pauses"] == 3


# --------------------------------------------------------------------------- #
# Synthesizer
# --------------------------------------------------------------------------- #
async def test_synthesizer_uses_the_canonical_prompt_and_the_diagnostic_profile(
    session: Any,
) -> None:
    row = await make_session(session)
    ids = await learner_utterance_ids(session, row.id)
    evidence = await build_evidence(session, row.id, router=StubEmbedRouter(_vector))
    router = FakeRouter()
    router.queue_structured(DIAGNOSTIC_PROFILE, canonical_payload(str(row.id), ids))
    outcome = await synthesize(evidence, router=router, session=session)
    assert outcome.model == "fake/diagnostic_frontier"
    assert router.prompts[0][0] == DIAGNOSTIC_PROFILE
    messages = router.prompts[0][1]
    assert messages[0].content == default_prompt()
    assert ids[0] in messages[1].content
    assert "taxonomy" in messages[1].content
    assert outcome.insights.session_id == row.id
    assert outcome.prompt_sha256
    usage_rows = list((await session.execute(select(ProviderUsage))).scalars().all())
    assert len(usage_rows) == 2
    assert {row.unit for row in usage_rows} == {"tokens_in", "tokens_out"}
    assert {row.profile for row in usage_rows} == {DIAGNOSTIC_PROFILE}


async def test_synthesizer_keeps_the_evidence_session_id(session: Any) -> None:
    row = await make_session(session)
    ids = await learner_utterance_ids(session, row.id)
    payload = canonical_payload(str(uuid.uuid4()), ids)
    router = FakeRouter()
    router.queue_structured(DIAGNOSTIC_PROFILE, payload)
    evidence = await build_evidence(session, row.id, router=StubEmbedRouter(_vector))
    outcome = await synthesize(evidence, router=router, session=session)
    assert outcome.insights.session_id == row.id


async def test_synthesizer_rejects_an_answer_outside_the_schema(session: Any) -> None:
    row = await make_session(session)
    evidence = await build_evidence(session, row.id, router=StubEmbedRouter(_vector))
    with pytest.raises(InsightsSynthesisError):
        await synthesize(evidence, router=WrongShapeRouter(), session=session)


async def test_fake_router_enforces_the_json_schema(session: Any) -> None:
    """The schema itself is the contract: FakeRouter validates before we parse."""
    row = await make_session(session)
    ids = await learner_utterance_ids(session, row.id)
    broken = canonical_payload(str(row.id), ids)
    broken["cards"] = [card(0, "x")] * 7  # maxItems = 6
    router = FakeRouter()
    router.queue_structured(DIAGNOSTIC_PROFILE, broken)
    evidence = await build_evidence(session, row.id, router=StubEmbedRouter(_vector))
    with pytest.raises(SchemaValidationError):
        await synthesize(evidence, router=router, session=session)


# --------------------------------------------------------------------------- #
# Validator
# --------------------------------------------------------------------------- #
async def test_validator_drops_unknown_utterance_and_quote_not_in_verbatim(session: Any) -> None:
    row = await make_session(session)
    ids = await learner_utterance_ids(session, row.id)
    evidence = await build_evidence(session, row.id, router=StubEmbedRouter(_vector))
    payload = insight_payload(
        str(row.id),
        patterns=[
            pattern("pro_drop_syntax", "missing_dummy_it", "utt-does-not-exist", "anything"),
            pattern("pro_drop_syntax", "null_object", ids[0], "a sentence the learner never said"),
            pattern("pro_drop_syntax", "missing_expletive_there", ids[0], ids[0]),
        ],
    )
    report = validate_insights(sentence_insights(payload), evidence)
    assert len(report.insights.error_patterns) == 0
    reasons = report.reasons()
    assert "invalid_utterance" in reasons
    assert "quote_not_in_verbatim" in reasons


async def test_validator_normalises_case_and_whitespace_of_a_quote(session: Any) -> None:
    row = await make_session(session)
    ids = await learner_utterance_ids(session, row.id)
    evidence = await build_evidence(session, row.id, router=StubEmbedRouter(_vector))
    payload = insight_payload(
        str(row.id),
        patterns=[
            pattern(
                "pro_drop_syntax",
                "missing_dummy_it",
                ids[0],
                "  IS   VERY important to ALIGN the timeline ",
            )
        ],
    )
    report = validate_insights(sentence_insights(payload), evidence)
    assert len(report.insights.error_patterns) == 1
    assert normalise_text(report.insights.error_patterns[0].evidence[0].quote).startswith("is very")


async def test_validator_always_empties_pronunciation_findings(session: Any) -> None:
    row = await make_session(session)
    ids = await learner_utterance_ids(session, row.id)
    evidence = await build_evidence(session, row.id, router=StubEmbedRouter(_vector))
    payload = insight_payload(
        str(row.id),
        pronunciation=[
            {
                "word": "ship",
                "expected_ipa": "ʃɪp",
                "heard_ipa": "ʃiːp",
                "taxonomy": "vowel_collapse",
                "source": "azure",
                "score": 42.0,
                "utterance_id": ids[0],
            }
        ],
    )
    report = validate_insights(sentence_insights(payload), evidence)
    assert report.insights.pronunciation_findings == []
    assert report.dropped_count == 1
    assert report.dropped[0].reason == "v1_no_acoustic_evidence"


async def test_validator_drops_acoustic_taxonomies_in_v1(session: Any) -> None:
    row = await make_session(session)
    ids = await learner_utterance_ids(session, row.id)
    evidence = await build_evidence(session, row.id, router=StubEmbedRouter(_vector))
    payload = insight_payload(
        str(row.id),
        patterns=[
            pattern("stress_timing", "lexical_stress_shift", ids[0], "align"),
            pattern("pro_drop_syntax", "missing_dummy_it", ids[0], "is very important to align"),
        ],
    )
    report = validate_insights(sentence_insights(payload), evidence)
    assert [item.taxonomy for item in report.insights.error_patterns] == ["pro_drop_syntax"]
    assert "v1_no_acoustic_evidence" in report.reasons()
    assert set(ACOUSTIC_TAXONOMIES) == {
        "pb_epenthesis",
        "pb_palatalization",
        "vowel_collapse",
        "stress_timing",
    }


async def test_validator_requires_verbatim_user_said_and_learner_evidence(session: Any) -> None:
    row = await make_session(session)
    ids = await learner_utterance_ids(session, row.id)
    evidence = await build_evidence(session, row.id, router=StubEmbedRouter(_vector))
    tutor_ids = [
        str(item.utterance_id)
        for item in evidence.utterances
        if item.speaker != "learner"
    ]
    payload = insight_payload(
        str(row.id),
        collocations=[
            {
                "user_said": "make a difficult decision",
                "better": {
                    "casual": "a",
                    "native": "b",
                    "formal": "c",
                },
                "evidence": [ids[1]],
            }
        ],
        pragmatic={
            "situation": "O cliente pediu sexta.",
            "issue": "Resposta evasiva.",
            "suggestion": "Recuse com alternativa.",
            "evidence": tutor_ids,
        },
        suggested=[
            {
                "term": "escopo",
                "reason_pt": "Você disse em português.",
                "evidence": tutor_ids,
            }
        ],
    )
    report = validate_insights(sentence_insights(payload), evidence)
    assert report.insights.collocations_missed == []
    assert report.insights.pragmatic_note is None
    assert report.insights.suggested_words == []
    reasons = report.reasons()
    assert "user_said_not_in_verbatim" in reasons
    assert "no_learner_evidence" in reasons
    assert "invalid_utterance" in reasons


async def test_validator_remaps_references_after_a_drop(session: Any) -> None:
    row = await make_session(session)
    ids = await learner_utterance_ids(session, row.id)
    evidence = await build_evidence(session, row.id, router=StubEmbedRouter(_vector))
    payload = insight_payload(
        str(row.id),
        patterns=[
            pattern("pro_drop_syntax", "missing_dummy_it", "nope", "nothing"),
            pattern("collocation_gap", "literal_collocation", ids[1], "make a fast decision"),
        ],
        cards=[card(1, "We need to make a quick decision."), card(0, "It's important to align.")],
        activities=[
            activity("chunk_drill", "Blocos de colocação", 1),
            activity("self_repair_drill", "Sujeito expletivo", 0),
        ],
    )
    report = validate_insights(sentence_insights(payload), evidence)
    assert len(report.insights.error_patterns) == 1
    assert report.insights.cards[0].error_pattern_ref == 0
    assert report.insights.activities[0].error_pattern_ref == 0
    assert len(report.insights.cards) == 1
    assert len(report.insights.activities) == 1
    assert "dangling_pattern_ref" in report.reasons()


async def test_validator_enforces_the_activity_type_map(session: Any) -> None:
    row = await make_session(session)
    ids = await learner_utterance_ids(session, row.id)
    evidence = await build_evidence(session, row.id, router=StubEmbedRouter(_vector))
    payload = insight_payload(
        str(row.id),
        patterns=[pattern("pro_drop_syntax", "missing_dummy_it", ids[0], "is very important to align")],
        activities=[
            activity("self_repair_drill", "Autorreparo do expletivo", 0),
            activity("minimal_pairs", "Pares mínimos do expletivo", 0),
        ],
    )
    report = validate_insights(sentence_insights(payload), evidence)
    assert [item.type.value for item in report.insights.activities] == ["self_repair_drill"]
    assert "type_not_in_taxonomy_map" in report.reasons()


def test_validator_limits_come_from_the_injected_caps() -> None:
    bundle = EvidenceBundle.from_mapping(
        {
            "session": {"session_id": "33333333-3333-4333-8333-333333333333"},
            "utterances": [
                {
                    "utterance_id": "utt_1",
                    "turn_index": 1,
                    "speaker": "learner",
                    "verbatim": "is very important to align the timeline",
                }
            ],
        }
    )
    payload = insight_payload(
        bundle.session_id,
        patterns=[
            pattern("pro_drop_syntax", "missing_dummy_it", "utt_1", "is very important to align")
        ],
        cards=[card(0, f"Card sentence {index}.") for index in range(6)],
        activities=[
            activity("self_repair_drill", f"Atividade {index}", 0) for index in range(4)
        ],
        strengths=[
            {"text": f"Strength {index}", "evidence": ["utt_1"]} for index in range(2)
        ],
    )
    limits = insight_limits()
    limits["cards"] = [3, 4]
    limits["activities"] = [2, 3]
    limits["strengths"] = 1
    report = validate_insights(sentence_insights(payload), bundle, limits=limits)
    assert len(report.insights.cards) == 4
    assert len(report.insights.activities) == 3
    assert len(report.insights.strengths) == 1
    assert "over_limit" in report.reasons()
    assert insight_limits()["cards"] == [3, 6]
    assert insight_limits()["activities"] == [2, 4]


# --------------------------------------------------------------------------- #
# Post-processing
# --------------------------------------------------------------------------- #
async def test_pipeline_writes_schema_valid_session_insights(session: Any, bus: Any) -> None:
    row = await make_session(session)
    ids = await learner_utterance_ids(session, row.id)
    evidence = await build_evidence(session, row.id, router=StubEmbedRouter(_vector))
    router = FakeRouter()
    router.queue_structured(DIAGNOSTIC_PROFILE, canonical_payload(str(row.id), ids))
    outcome = await synthesize(evidence, router=router, session=session)
    report = validate_insights(outcome.insights, evidence)
    with frozen_time(NOW):
        result = await apply_insights(
            session,
            evidence,
            validated(outcome, report),
            router=router,
            audio=recording_audio(),
        )
    stored = (
        await session.execute(
            select(SessionInsight).where(SessionInsight.session_id == row.id)
        )
    ).scalar_one()
    schema = ext_config.read_yaml("content/schemas/session_insights.json")
    jsonschema.validate(stored.insights_json, schema)
    assert stored.version == INSIGHTS_VERSION
    assert stored.model == "fake/diagnostic_frontier"
    assert len(result.error_node_ids) == 2
    assert len(result.card_ids) == 3
    assert len(result.activity_ids) == 2
    assert result.reprocessed is False


async def test_postprocess_cards_activities_and_nodes_have_the_canonical_shape(
    session: Any, bus: Any
) -> None:
    row = await make_session(session)
    ids = await learner_utterance_ids(session, row.id)
    evidence = await build_evidence(session, row.id, router=StubEmbedRouter(_vector))
    router = FakeRouter()
    router.queue_structured(DIAGNOSTIC_PROFILE, canonical_payload(str(row.id), ids))
    outcome = await synthesize(evidence, router=router, session=session)
    report = validate_insights(outcome.insights, evidence)
    with frozen_time(NOW):
        result = await apply_insights(
            session, evidence, validated(outcome, report), router=router, audio=recording_audio()
        )
    cards = list(
        (await session.execute(select(SpokenCard).where(SpokenCard.user_id == USER))).scalars()
    )
    assert {item.status for item in cards} == {"proposed"}
    assert {item.source for item in cards} == {"insight"}
    expected_retention = float(ext_config.flags()["srs"]["desired_retention"])
    assert all(
        float(item.desired_retention) == pytest.approx(expected_retention) for item in cards
    )
    assert all(item.fsrs_state_json for item in cards)
    assert {as_utc(item.due_at) for item in cards} == {NOW}
    assert {item.reference_audio_url for item in cards} == {
        "https://minio.test/cards/x/target_1.0.mp3"
    }
    assert len(result.activity_ids) == 2
    activities = list(
        (await session.execute(select(Activity).where(Activity.user_id == USER))).scalars()
    )
    keys = ext_config.taxonomy_keys()["activities"]
    assert {item.strand for item in activities} == {
        keys[item.type]["strand"] for item in activities
    }
    assert {item.status for item in activities} == {"pending"}
    assert [str(item.id) for item in cards] == [str(value) for value in result.card_ids]
    assert [str(item.id) for item in activities] == [str(value) for value in result.activity_ids]


async def test_reprocessing_the_same_session_duplicates_nothing(session: Any, bus: Any) -> None:
    row = await make_session(session)
    ids = await learner_utterance_ids(session, row.id)
    payload = canonical_payload(str(row.id), ids)
    evidence = await build_evidence(session, row.id, router=StubEmbedRouter(_vector))
    router = FakeRouter()
    router.queue_structured(DIAGNOSTIC_PROFILE, payload)
    router.queue_structured(DIAGNOSTIC_PROFILE, payload)
    insights_events = collect_events(bus, INSIGHTS_READY_EVENT)
    card_events = collect_events(bus, CARD_CREATED_EVENT)

    async def run_once() -> Any:
        outcome = await synthesize(evidence, router=router, session=session)
        report = validate_insights(outcome.insights, evidence)
        with frozen_time(NOW):
            return await apply_insights(
                session, evidence, validated(outcome, report), router=router, audio=recording_audio()
            )

    first = await run_once()
    second = await run_once()
    assert first.insight_id == second.insight_id
    assert first.error_node_ids == second.error_node_ids
    assert first.card_ids == second.card_ids
    assert first.activity_ids == second.activity_ids
    assert second.reprocessed is True
    assert second.nodes_created == 0
    assert second.cards_created == 0
    assert second.activities_created == 0
    assert len((await session.execute(select(SessionInsight))).scalars().all()) == 1
    assert len((await session.execute(select(SpokenCard))).scalars().all()) == 3
    assert len((await session.execute(select(Activity))).scalars().all()) == 2
    nodes = list((await session.execute(select(ErrorNode))).scalars().all())
    assert len(nodes) == 2
    assert {node.recurrence_count for node in nodes} == {1}
    assert len(drain(insights_events)) == 1
    assert len(drain(card_events)) == 3


async def test_matched_error_node_id_links_instead_of_creating(session: Any, bus: Any) -> None:
    row = await make_session(session)
    ids = await learner_utterance_ids(session, row.id)
    node = await add_node(session, recurrence=4, mastery=0.6)
    evidence = await build_evidence(session, row.id, router=StubEmbedRouter(_vector))
    payload = insight_payload(
        str(row.id),
        patterns=[
            pattern(
                "pro_drop_syntax",
                "missing_dummy_it",
                ids[0],
                "is very important to align",
                node_id=str(node.id),
                recurring=True,
                severity=3,
            )
        ],
    )
    router = FakeRouter()
    router.queue_structured(DIAGNOSTIC_PROFILE, payload)
    outcome = await synthesize(evidence, router=router, session=session)
    report = validate_insights(outcome.insights, evidence)
    with frozen_time(NOW):
        result = await apply_insights(
            session, evidence, validated(outcome, report), router=router, audio=recording_audio()
        )
    assert result.error_node_ids == (node.id,)
    await session.refresh(node)
    assert node.recurrence_count == 5
    assert as_utc(node.last_seen_at) == NOW
    assert float(node.ewma_mastery) == pytest.approx(0.6 * (1 - 0.3), abs=0.001)


async def test_dedup_reuses_a_similar_node_inside_the_same_taxonomy(
    session: Any, bus: Any
) -> None:
    row = await make_session(session)
    ids = await learner_utterance_ids(session, row.id)
    existing = await add_node(
        session,
        pattern_key="dummy_it_missing",
        description="expletivo 'it' omitido",
        embedding=_vector(1.0),
        recurrence=2,
    )
    evidence = await build_evidence(session, row.id, router=StubEmbedRouter(_vector))
    payload = insight_payload(
        str(row.id),
        patterns=[
            pattern(
                "pro_drop_syntax",
                "missing_dummy_it",
                ids[0],
                "is very important to align",
                explanation="expletivo 'it' omitido no início da oração",
            )
        ],
    )

    def embedder(text: str) -> list[float]:
        return _vector(0.99, 0.05) if "expletivo" in text else _vector(0.0, 1.0)

    embed_router = StubEmbedRouter(embedder)
    fake = FakeRouter()
    fake.queue_structured(DIAGNOSTIC_PROFILE, payload)
    outcome = await synthesize(evidence, router=fake, session=session)
    report = validate_insights(outcome.insights, evidence)
    with frozen_time(NOW):
        result = await apply_insights(
            session, evidence, validated(outcome, report), router=embed_router, audio=recording_audio()
        )
    assert result.error_node_ids == (existing.id,)
    assert result.nodes_created == 0
    await session.refresh(existing)
    assert existing.recurrence_count == 3
    assert dedup_similarity() == ext_config.flags()["insights"]["dedup_similarity"]


async def test_dedup_is_scoped_to_the_taxonomy_and_the_threshold(
    session: Any, bus: Any
) -> None:
    row = await make_session(session)
    ids = await learner_utterance_ids(session, row.id)
    other_taxonomy = await add_node(
        session,
        taxonomy="collocation_gap",
        pattern_key="literal_collocation",
        description="colocação literal",
        embedding=_vector(1.0),
    )
    evidence = await build_evidence(session, row.id, router=StubEmbedRouter(_vector))
    payload = insight_payload(
        str(row.id),
        patterns=[
            pattern(
                "pro_drop_syntax",
                "missing_dummy_it",
                ids[0],
                "is very important to align",
                explanation="expletivo omitido",
            )
        ],
    )
    fake = FakeRouter()
    fake.queue_structured(DIAGNOSTIC_PROFILE, payload)
    outcome = await synthesize(evidence, router=fake, session=session)
    report = validate_insights(outcome.insights, evidence)

    def same_embedding_other_taxonomy(text: str) -> list[float]:
        return _vector(1.0)

    with frozen_time(NOW):
        result = await apply_insights(
            session,
            evidence,
            validated(outcome, report),
            router=StubEmbedRouter(same_embedding_other_taxonomy),
            audio=recording_audio(),
        )
    assert result.error_node_ids != (other_taxonomy.id,)
    assert result.nodes_created == 1
    created = await session.get(ErrorNode, result.error_node_ids[0])
    assert created is not None
    assert created.taxonomy == "pro_drop_syntax"
    assert created.recurrence_count == 1


async def test_dissimilar_pattern_creates_a_node_at_the_threshold(session: Any, bus: Any) -> None:
    row = await make_session(session)
    ids = await learner_utterance_ids(session, row.id)
    await add_node(
        session,
        pattern_key="dummy_it_missing",
        description="expletivo omitido",
        embedding=_vector(1.0),
        recurrence=2,
    )
    evidence = await build_evidence(session, row.id, router=StubEmbedRouter(_vector))
    payload = insight_payload(
        str(row.id),
        patterns=[
            pattern(
                "pro_drop_syntax",
                "null_object",
                ids[0],
                "is very important to align",
                explanation="objeto nulo depois de send",
            )
        ],
    )
    fake = FakeRouter()
    fake.queue_structured(DIAGNOSTIC_PROFILE, payload)
    outcome = await synthesize(evidence, router=fake, session=session)
    report = validate_insights(outcome.insights, evidence)
    with frozen_time(NOW):
        result = await apply_insights(
            session,
            evidence,
            validated(outcome, report),
            router=StubEmbedRouter(lambda _text: _vector(1.0, 1.0)),
            audio=recording_audio(),
        )
    assert result.nodes_created == 1
    nodes = list((await session.execute(select(ErrorNode))).scalars().all())
    assert len(nodes) == 2


async def test_card_and_activity_limits_come_from_the_config(session: Any, bus: Any) -> None:
    row = await make_session(session)
    ids = await learner_utterance_ids(session, row.id)
    evidence = await build_evidence(session, row.id, router=StubEmbedRouter(_vector))
    payload = insight_payload(
        str(row.id),
        patterns=[
            pattern("pro_drop_syntax", "missing_dummy_it", ids[0], "is very important to align")
        ],
        cards=[card(0, f"Card sentence {index}.") for index in range(6)],
        activities=[activity("self_repair_drill", f"Drill {index}", 0) for index in range(4)],
    )
    router = FakeRouter()
    router.queue_structured(DIAGNOSTIC_PROFILE, payload)
    outcome = await synthesize(evidence, router=router, session=session)
    report = validate_insights(outcome.insights, evidence)
    limits = insight_limits()
    limits["cards"] = [3, 4]
    limits["activities"] = [2, 3]
    with frozen_time(NOW):
        result = await apply_insights(
            session,
            evidence,
            validated(outcome, report),
            router=router,
            audio=recording_audio(),
            limits=limits,
        )
    assert len(result.card_ids) == 4
    assert len(result.activity_ids) == 3


async def test_audio_failure_never_loses_the_card(session: Any, bus: Any) -> None:
    row = await make_session(session)
    ids = await learner_utterance_ids(session, row.id)
    evidence = await build_evidence(session, row.id, router=StubEmbedRouter(_vector))
    router = FakeRouter()
    router.queue_structured(DIAGNOSTIC_PROFILE, canonical_payload(str(row.id), ids))
    outcome = await synthesize(evidence, router=router, session=session)
    report = validate_insights(outcome.insights, evidence)
    with frozen_time(NOW):
        result = await apply_insights(
            session, evidence, validated(outcome, report), router=router, audio=failing_audio()
        )
    cards = list((await session.execute(select(SpokenCard))).scalars().all())
    assert len(cards) == len(result.card_ids) == 3
    assert {item.reference_audio_url for item in cards} == {None}


async def test_events_are_published_and_not_before_the_commit(session: Any, bus: Any) -> None:
    row = await make_session(session)
    ids = await learner_utterance_ids(session, row.id)
    evidence = await build_evidence(session, row.id, router=StubEmbedRouter(_vector))
    router = FakeRouter()
    router.queue_structured(DIAGNOSTIC_PROFILE, canonical_payload(str(row.id), ids))
    router.queue_structured(DIAGNOSTIC_PROFILE, canonical_payload(str(row.id), ids))
    outcome = await synthesize(evidence, router=router, session=session)
    report = validate_insights(outcome.insights, evidence)

    async def run_once(*, commit: bool) -> Any:
        return await apply_insights(
            session,
            evidence,
            validated(outcome, report),
            router=router,
            audio=recording_audio(),
            commit=commit,
            publish=True,
        )

    insights_events = collect_events(bus, INSIGHTS_READY_EVENT)
    card_events = collect_events(bus, CARD_CREATED_EVENT)
    uncommitted = await run_once(commit=False)
    assert drain(insights_events) == []
    assert drain(card_events) == []
    committed = await run_once(commit=True)
    assert uncommitted.card_ids == committed.card_ids
    ready = drain(insights_events)
    assert len(ready) == 1
    assert ready[0].key == f"{row.id}:{INSIGHTS_VERSION}"
    assert ready[0].payload == {"session_id": str(row.id), "version": INSIGHTS_VERSION}
    created = drain(card_events)
    assert len(created) == 3
    assert {item.key for item in created} == {str(value) for value in committed.card_ids}


def test_observe_failure_weights_the_severity() -> None:
    assert observe_failure(0.9, 3, alpha=0.3) == pytest.approx(0.63)
    assert observe_failure(0.9, 1, alpha=0.3) == pytest.approx(0.81)
    assert observe_failure(0.9, 3, alpha=0.0) == pytest.approx(0.9)
    assert observe_failure(0.0, 3) == 0.0


# --------------------------------------------------------------------------- #
# Worker
# --------------------------------------------------------------------------- #
def test_worker_group_is_registered_in_the_shared_seam() -> None:
    from app.ext.workers.__main__ import GROUPS

    assert GROUPS["insights"] == (("session.ended",), "app.ext.insights.worker:handle")
    assert worker.GROUP == "insights"
    assert worker.EVENTS == ("session.ended",)


async def test_worker_consumes_session_ended(
    session: Any, bus: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = await make_session(session)
    ids = await learner_utterance_ids(session, row.id)
    evidence = await build_evidence(session, row.id, router=StubEmbedRouter(_vector))
    router = FakeRouter()
    router.queue_structured(DIAGNOSTIC_PROFILE, canonical_payload(str(row.id), ids))
    set_router(router)
    monkeypatch.setattr(worker, "session_scope", _fixed_scope(session))
    monkeypatch.setattr(
        "app.ext.insights.postprocess.generate_card_audio", recording_audio()
    )
    try:
        await bus.publish("session.ended", str(row.id), {"session_id": str(row.id), "kind": "roleplay"})
        handled = await bus.consume(["session.ended"], "insights", worker.handle, block_ms=0)
    finally:
        set_router(None)
    assert handled == 1
    stored = (
        await session.execute(
            select(SessionInsight).where(SessionInsight.session_id == row.id)
        )
    ).scalar_one()
    assert stored.version == INSIGHTS_VERSION
    assert len((await session.execute(select(SpokenCard))).scalars().all()) == 3
    assert len((await session.execute(select(Activity))).scalars().all()) == 2
    assert evidence.session_id == str(row.id)


async def test_worker_process_session_skips_a_session_without_evidence(session: Any) -> None:
    row = await make_session(
        session,
        turns=(("learner", "", "only a stream transcript"),),
    )
    outcome = await worker.process_session(session, row.id)
    assert outcome is None
    assert (await session.execute(select(SessionInsight))).scalars().all() == []


async def test_worker_rejects_an_envelope_without_session_id(session: Any) -> None:
    envelope = Envelope(id="1-1", event="session.ended", key="", payload={})
    with pytest.raises(InsightsError):
        await worker.handle(envelope)


async def test_worker_ignores_other_events(session: Any) -> None:
    envelope = Envelope(id="1-1", event="utterance.recorded", key="x", payload={})
    await worker.handle(envelope)  # no exception, nothing written
    assert (await session.execute(select(SessionInsight))).scalars().all() == []


def _fixed_scope(session: Any) -> Any:
    @asynccontextmanager
    async def scope() -> Any:
        yield session

    return scope


# --------------------------------------------------------------------------- #
# Eval harness
# --------------------------------------------------------------------------- #
def load_eval_module() -> Any:
    path = REPO_ROOT / "eval" / "eval_synthesizer.py"
    spec = importlib.util.spec_from_file_location("ep_eval_synthesizer", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_eval_scoring_counts_recall_and_precision_per_taxonomy() -> None:
    module = load_eval_module()
    gold = [
        module.GoldPattern("pro_drop_syntax", "missing_dummy_it", "is very important"),
        module.GoldPattern("collocation_gap", "literal_collocation", "make a fast decision"),
        module.GoldPattern("passive_overlap", "subjectless_passive", "was decided"),
    ]
    predictions = [
        module.Prediction("pro_drop_syntax", "missing_dummy_it", ("is very important",), ("utt_1",)),
        module.Prediction("collocation_gap", "literal_collocation", ("make a fast decision",), ("utt_2",)),
        module.Prediction("collocation_gap", "wrong_preposition_collocation", ("doubt",), ("utt_3",)),
    ]
    score = module.score_predictions(predictions, gold)
    assert score["gold"] == 3
    assert score["predicted"] == 3
    assert score["matched"] == 2
    assert score["recall"] == pytest.approx(2 / 3, abs=1e-4)
    assert score["precision"] == pytest.approx(2 / 3, abs=1e-4)
    assert score["by_taxonomy"]["collocation_gap"]["recall"] == 1.0
    assert score["by_taxonomy"]["collocation_gap"]["precision"] == pytest.approx(0.5)
    assert score["missed"] == [{"taxonomy": "passive_overlap", "pattern_key": "subjectless_passive"}]
    assert score["false_positives"][0]["pattern_key"] == "wrong_preposition_collocation"


def test_eval_offline_run_passes_the_golden_thresholds(tmp_path: Path) -> None:
    module = load_eval_module()
    out = tmp_path / "report.json"
    code = module.main(["--out", str(out)])
    assert code == 0
    report = module.json.loads(out.read_text(encoding="utf-8"))
    assert report["mode"] == "offline-fixture"
    assert report["passed"] is True
    assert report["overall"]["gold"] == 6
    assert report["overall"]["matched"] == 5
    assert report["overall"]["recall"] == pytest.approx(5 / 6, abs=1e-4)
    assert report["overall"]["precision"] == pytest.approx(5 / 6, abs=1e-4)


def test_eval_dry_run_calls_no_model(tmp_path: Path) -> None:
    module = load_eval_module()
    out = tmp_path / "never.json"
    assert module.main(["--dry-run", "--out", str(out)]) == 0
    assert not out.exists()


def test_eval_requires_a_budget_in_live_mode(tmp_path: Path) -> None:
    module = load_eval_module()
    code = module.main(["--live", "--out", str(tmp_path / "live.json")])
    assert code == 2

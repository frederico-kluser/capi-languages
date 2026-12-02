"""Tests of the oral review queue (ROADMAP §7 T4.3, Apêndice A.4).

What is proven here, in the order of the acceptance criteria:

* **semantic validation** — prompt A.4 goes through ``structured`` with the
  ``review_result`` schema, and an answer that violates
  ``content/schemas/review_result.json`` is refused locally (missing field, an
  enum outside the schema, a rating out of 1–4, more than six deviations);
* **the fallback table at every threshold** — the boundary of each rule of
  ``review_rubric.yaml['fallback_without_capt']`` is exercised on both sides
  (onset 1,49/1,5/3,49/3,5/5,99/6,0/6,01 s; 0–3 fillers), and the thresholds are
  proven to come from the YAML, not from Python;
* **the override is logged** — ``POST /reviews/{card_id}`` with
  ``override_rating`` appends a second, append-only row with ``is_override``;
* **the due queue** — order by ``due_at``, the ``limit``, the daily new-card
  budget, the counters, and the rule that the payload never carries the target
  sentence nor the reference audio.

Everything is offline: ``FakeRouter`` for the model, the in-memory object store of
``app.ext.tts.cache``, SQLite for the ``ep`` schema and the in-memory event bus.
"""

from __future__ import annotations

import copy
import json
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ROUTER_PACKAGE = REPO_ROOT / "packages" / "llm_router"
if str(ROUTER_PACKAGE) not in sys.path:
    # The package is a sibling of backend/ and is not installed in every venv.
    sys.path.insert(0, str(ROUTER_PACKAGE))

import httpx  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.ext.api import PUBLIC_PREFIX, build_router  # noqa: E402
from app.ext.api import reviews as reviews_api  # noqa: E402
from app.ext.api.deps import CurrentUser, current_user  # noqa: E402
from app.ext.capt.azure import (  # noqa: E402
    CaptAuthError,
    CaptBudgetError,
    CaptConfigurationError,
    CaptProviderError,
    CaptTimeoutError,
)
from app.ext.core import config as ext_config  # noqa: E402
from app.ext.core.clock import frozen_time  # noqa: E402
from app.ext.db.models import SpokenCard, SpokenReviewLog  # noqa: E402
from app.ext.grading import rubric as review_rubric  # noqa: E402
from app.ext.grading import semantic  # noqa: E402
from app.ext.srs import service as srs_service  # noqa: E402
from app.ext.tts.cache import MemoryTTSStore, card_audio_key  # noqa: E402
from llm_router import (  # noqa: E402
    FakeRouter,
    Message,
    ProviderError,
    SchemaValidationError,
    set_router,
)

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
USER = 7
OTHER_USER = 9
PROMPT_CUE = "Recuse o prazo do cliente sem parecer evasivo"
TARGET = "I would push back on that deadline, if I were you."
ANSWER = "Um, I would push back on that deadline if I were you."
PROFILE = semantic.SEMANTIC_PROFILE
AUDIO_BYTES = b"RIFF....WAVEfmt fake-pcm16"
AUDIO_TYPE = "audio/wav"


# --------------------------------------------------------------------------- #
# Fixtures and helpers
# --------------------------------------------------------------------------- #
@pytest.fixture
def store() -> Iterator[MemoryTTSStore]:
    """In-memory object store installed as the recording/reference store."""
    memory = MemoryTTSStore()
    reviews_api.set_audio_store(memory)
    yield memory
    reviews_api.set_audio_store(None)


@pytest.fixture
def router() -> Iterator[FakeRouter]:
    """Offline router: the model never answers for real in this suite."""
    fake = FakeRouter()
    set_router(fake)
    yield fake
    set_router(None)


@pytest.fixture(autouse=True)
def no_transcriber() -> Iterator[None]:
    """Every test starts with no transcriber installed (T4.2 plugs in there)."""
    reviews_api.set_transcriber(None)
    yield
    reviews_api.set_transcriber(None)


@pytest.fixture(autouse=True)
def no_capt_assessor() -> Iterator[None]:
    """Every test starts on the T4.3 path; T6.2 tests install their own assessor."""
    reviews_api.set_capt_assessor(None)
    yield
    reviews_api.set_capt_assessor(None)


@pytest.fixture
def patched_scope(session, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the router at the test session (no global engine, no file)."""

    @asynccontextmanager
    async def scope() -> AsyncIterator[Any]:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        await session.commit()

    monkeypatch.setattr(reviews_api, "session_scope", scope)


def build_app(*, user_id: int = USER) -> FastAPI:
    """The reviews router mounted like ``app.ext.api.mount_ext`` does."""
    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("reviews",)))
    application.dependency_overrides[current_user] = lambda: CurrentUser(id=user_id)
    return application


def client(application: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application), base_url="http://test"
    )


class RawRouter:
    """Router that returns whatever the test queued, skipping its own schema guard."""

    def __init__(self, payload: Any) -> None:
        self.payload = payload
        self.calls: list[tuple[str, list[Message]]] = []

    async def structured(
        self, profile: str, messages: Any, schema: Any, **kwargs: Any
    ) -> Any:
        self.calls.append((profile, list(messages)))
        return SimpleNamespace(data=self.payload, attempts=2)


async def make_card(
    session: Any,
    *,
    user_id: int = USER,
    status: str = "active",
    due_at: datetime | None = NOW - timedelta(hours=1),
    prompt_cue: str = PROMPT_CUE,
    target_sentence: str = TARGET,
    reference_audio_url: str | None = None,
    state: dict[str, Any] | None = None,
) -> SpokenCard:
    """Insert one ``ep.spoken_cards`` row (the card API itself is T4.4's)."""
    card = SpokenCard(
        user_id=user_id,
        source="manual",
        prompt_cue=prompt_cue,
        target_sentence=target_sentence,
        register_casual="I'd push back on that deadline.",
        register_native="I'd push back on the deadline, honestly.",
        register_formal="I would respectfully push back on that deadline.",
        target_ipa="aɪ wʊd pʊʃ bæk",
        pb_trap_tip="'push back on' — não 'push back in'.",
        reference_audio_url=reference_audio_url,
        status=status,
        due_at=due_at,
        desired_retention=0.90,
        fsrs_state_json=state,
    )
    session.add(card)
    await session.flush()
    return card


def graded_answer(
    *,
    structure: bool = True,
    meaning: bool = True,
    rating: int = 3,
    deviations: list[dict[str, str]] | None = None,
    reason: str = "A estrutura-alvo apareceu e o sentido se manteve.",
) -> dict[str, Any]:
    """A canonical ``review_result`` payload for ``FakeRouter.queue_structured``."""
    return {
        "target_structure_present": structure,
        "meaning_ok": meaning,
        "deviations": deviations or [],
        "suggested_rating_without_capt": rating,
        "reason_pt": reason,
    }


def capt_words() -> list[dict[str, Any]]:
    """Two words of T5.1 evidence: one heard as expected, one with an NBest candidate."""
    return [
        {
            "word": "I",
            "accuracy_score": 95.0,
            "error_type": "none",
            "offset_ms": 0,
            "duration_ms": 200,
            "phonemes": [{"phoneme": "aɪ", "score": 95.0, "expected": True, "heard": None}],
        },
        {
            "word": "would",
            "accuracy_score": 92.0,
            "error_type": "none",
            "offset_ms": 260,
            "duration_ms": 320,
            "phonemes": [{"phoneme": "wʊd", "score": 92.0, "expected": True, "heard": "wud"}],
        },
    ]


def capt_evidence(**overrides: Any) -> dict[str, Any]:
    """A canonical ``acoustic_evidence`` of T5.1, shaped like the normaliser output."""
    payload: dict[str, Any] = {
        "engine": "azure",
        "utterance_id": str(uuid.uuid4()),
        "mode": "scripted",
        "reference_text": TARGET,
        "overall": {
            "accuracy_score": 95.0,
            "prosody_score": 90.0,
            "pron_score": 95.0,
            "fluency_score": 88.0,
        },
        "prosody": {"unexpected_break": False, "missing_break": False, "monotone": False},
        "words": capt_words(),
        "deviations": [],
    }
    payload.update(overrides)
    return payload


class CaptStub:
    """Offline CAPT assessor: returns the queued evidence or raises the queued error."""

    def __init__(
        self, *, evidence: Any = None, error: BaseException | None = None
    ) -> None:
        self.evidence = evidence
        self.error = error
        self.calls: list[tuple[bytes, str, str]] = []

    async def __call__(self, audio: bytes, content_type: str, reference_text: str) -> Any:
        self.calls.append((audio, content_type, reference_text))
        if self.error is not None:
            raise self.error
        return self.evidence


def install_capt(assessor: CaptStub) -> CaptStub:
    """Install the T6.2 assessor of the review route and return it for assertions."""
    reviews_api.set_capt_assessor(assessor)
    return assessor


def answer_form(**overrides: Any) -> tuple[dict[str, str], dict[str, tuple[str, bytes, str]]]:
    """Multipart body of a normal submission: (data, files)."""
    data: dict[str, str] = {"transcript": ANSWER, "onset_latency_ms": "1200"}
    files: dict[str, tuple[str, bytes, str]] = {
        "audio": ("answer.wav", AUDIO_BYTES, AUDIO_TYPE)
    }
    for key, value in overrides.items():
        if value is None:
            data.pop(key, None)
            files.pop(key, None)
        elif key == "audio":
            files[key] = value
        else:
            data[key] = str(value)
    return data, files


async def post_answer(
    application: FastAPI, card_id: uuid.UUID, **overrides: Any
) -> httpx.Response:
    data, files = answer_form(**overrides)
    async with client(application) as http:
        return await http.post(f"/api/ext/reviews/{card_id}", data=data, files=files)


async def log_rows(session: Any) -> list[SpokenReviewLog]:
    session.expire_all()
    rows = await session.execute(select(SpokenReviewLog).order_by(SpokenReviewLog.id.asc()))
    return list(rows.scalars().all())


# --------------------------------------------------------------------------- #
# Prompt A.4 and the `review_result` contract
# --------------------------------------------------------------------------- #
def test_schema_is_the_canonical_review_result_file() -> None:
    schema = semantic.load_schema()
    on_disk = json.loads((REPO_ROOT / semantic.SCHEMA_PATH).read_text(encoding="utf-8"))

    assert schema == on_disk
    assert set(schema["required"]) == {
        "target_structure_present",
        "meaning_ok",
        "deviations",
        "suggested_rating_without_capt",
        "reason_pt",
    }
    deviation = schema["properties"]["deviations"]["items"]
    assert set(deviation["properties"]["type"]["enum"]) >= {
        "missing_subject",
        "wrong_preposition",
        "literal_translation",
    }


def test_the_schema_example_is_valid() -> None:
    example = json.loads(
        (REPO_ROOT / "content/schemas/examples/review_result.json").read_text(encoding="utf-8")
    )
    assert semantic.validate_result(example) == example


@pytest.mark.parametrize(
    ("mutation", "expected"),
    [
        ({"meaning_ok": "yes"}, "meaning_ok"),
        ({"suggested_rating_without_capt": 0}, "suggested_rating_without_capt"),
        ({"suggested_rating_without_capt": 5}, "suggested_rating_without_capt"),
        ({"reason_pt": ""}, "reason_pt"),
        ({"target_structure_present": None}, "target_structure_present"),
        ({"deviations": [{"type": "accent", "quote": "x", "expected": "y"}]}, "type"),
        ({"deviations": [{"type": "other", "quote": ""}]}, "expected"),
        ({"extra_field": 1}, "extra_field"),
    ],
)
def test_invalid_answers_are_refused(mutation: dict[str, Any], expected: str) -> None:
    payload = {**graded_answer(), **mutation}
    with pytest.raises(semantic.SemanticAnswerError) as error:
        semantic.validate_result(payload)
    assert expected in str(error.value)


def test_more_than_six_deviations_are_refused() -> None:
    payload = graded_answer(
        deviations=[
            {"type": "other", "quote": f"q{index}", "expected": "e"} for index in range(7)
        ]
    )
    with pytest.raises(semantic.SemanticAnswerError, match="deviations"):
        semantic.validate_result(payload)


def test_a_non_object_answer_is_refused() -> None:
    with pytest.raises(semantic.SemanticAnswerError, match="JSON object"):
        semantic.validate_result(["not", "an", "object"])


def test_build_messages_carries_prompt_a4_and_the_card() -> None:
    messages = semantic.build_messages(
        prompt_cue=PROMPT_CUE,
        target_sentence=TARGET,
        transcript=ANSWER,
        onset_latency_ms=1200,
        fillers=1,
    )
    assert [message.role for message in messages] == ["system", "user"]
    assert messages[0].content == ext_config.read_prompt("review_semantic.txt").strip()
    payload = json.loads(messages[1].content)
    assert payload["card"] == {"prompt_cue_pt": PROMPT_CUE, "target_sentence": TARGET}
    assert payload["answer"] == {"verbatim": ANSWER, "speech_onset_ms": 1200, "fillers": 1}
    assert payload["context"]["judge_pronunciation"] is False


async def test_grade_answer_uses_the_profile_prompt_and_schema(router: FakeRouter) -> None:
    router.queue_structured(PROFILE, graded_answer())

    grading = await semantic.grade_answer(
        prompt_cue=PROMPT_CUE,
        target_sentence=TARGET,
        transcript=ANSWER,
        onset_latency_ms=1200,
    )

    assert router.prompts[0][0] == PROFILE
    assert router.prompts[0][1][0].content == ext_config.read_prompt(
        "review_semantic.txt"
    ).strip()
    assert grading.result == graded_answer()
    assert (grading.decision.key, grading.decision.rating) == ("good", 3)
    assert grading.attempts == 1


async def test_grade_answer_maps_a_bad_answer_to_an_answer_error() -> None:
    router = RawRouter({"target_structure_present": True})
    with pytest.raises(semantic.SemanticAnswerError, match="review_result"):
        await semantic.grade_answer(
            prompt_cue=PROMPT_CUE,
            target_sentence=TARGET,
            transcript="I would push back.",
            onset_latency_ms=1000,
            router=router,
        )
    assert router.calls[0][0] == PROFILE


async def test_grade_answer_maps_a_router_schema_failure(router: FakeRouter) -> None:
    router.queue_failure(PROFILE, SchemaValidationError("not json", errors=["<root>: x"]))
    with pytest.raises(semantic.SemanticAnswerError, match="review_result"):
        await semantic.grade_answer(
            prompt_cue=PROMPT_CUE,
            target_sentence=TARGET,
            transcript="I would push back.",
            onset_latency_ms=1000,
        )


async def test_grade_answer_maps_a_provider_failure(router: FakeRouter) -> None:
    router.queue_failure(PROFILE, ProviderError("HTTP 429", status_code=429))
    with pytest.raises(semantic.SemanticUnavailable, match="429"):
        await semantic.grade_answer(
            prompt_cue=PROMPT_CUE,
            target_sentence=TARGET,
            transcript="I would push back.",
            onset_latency_ms=1000,
        )


@pytest.mark.parametrize("transcript", ["", "   ", "\n\t"])
async def test_grade_answer_refuses_an_empty_transcript(
    router: FakeRouter, transcript: str
) -> None:
    with pytest.raises(semantic.SemanticInputError, match="transcript"):
        await semantic.grade_answer(
            prompt_cue=PROMPT_CUE,
            target_sentence=TARGET,
            transcript=transcript,
            onset_latency_ms=1000,
        )
    assert router.prompts == [], "nothing is asked to the model without an answer"


@pytest.mark.parametrize("latency", [-1, 1.5, True, "1200"])
async def test_grade_answer_refuses_a_bad_latency(router: FakeRouter, latency: Any) -> None:
    with pytest.raises(semantic.SemanticInputError, match="onset_latency_ms"):
        await semantic.grade_answer(
            prompt_cue=PROMPT_CUE,
            target_sentence=TARGET,
            transcript="I would push back.",
            onset_latency_ms=latency,
        )


# --------------------------------------------------------------------------- #
# count_fillers / onset_seconds
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("transcript", "expected"),
    [
        ("I would push back on that deadline.", 0),
        ("Um, I would push back.", 1),
        ("Uh, um, I mean, er...", 4),
        ("I'd like to push back.", 1),  # "like" counts, as in the R4.3 annotation
        ("hmm, let me think, mmm", 1),
        ("You know, it is, like, hard.", 2),  # the multi-word filler of T4.2
        ("[laughter] I would push back.", 0),
    ],
)
def test_count_fillers_uses_the_canonical_t4_2_lexicon(
    transcript: str, expected: int
) -> None:
    assert semantic.count_fillers(transcript) == expected


@pytest.mark.parametrize(
    ("milliseconds", "seconds"), [(0, 0.0), (1200, 1.2), (3499, 3.499), (6001, 6.001)]
)
def test_onset_seconds_converts_milliseconds(milliseconds: int, seconds: float) -> None:
    assert semantic.onset_seconds(milliseconds) == seconds


# --------------------------------------------------------------------------- #
# The rubric: fallback_without_capt at every threshold
# --------------------------------------------------------------------------- #
def expected_key(
    *, structure: bool, meaning: bool, fillers: int, onset_s: float
) -> tuple[str, int]:
    """The canonical table of ROADMAP §3.6, transcribed by hand on purpose.

    The test must fail if the code and the documented table ever disagree, so the
    expected value is *not* derived from the implementation.
    """
    if not structure or not meaning or onset_s > 6.0:
        return "again", 1
    if fillers >= 2 or 3.5 <= onset_s <= 6.0:
        return "hard", 2
    if fillers == 0 and onset_s < 1.5:
        return "easy", 4
    return "good", 3


@pytest.mark.parametrize(
    "onset_s", [0.0, 1.499, 1.5, 2.0, 3.499, 3.5, 4.0, 5.999, 6.0, 6.001, 7.5]
)
@pytest.mark.parametrize("fillers", [0, 1, 2, 3])
@pytest.mark.parametrize(("structure", "meaning"), [(True, True), (True, False), (False, True)])
def test_fallback_table_at_every_threshold(
    onset_s: float, fillers: int, structure: bool, meaning: bool
) -> None:
    facts = semantic.AnswerFacts(
        target_structure_present=structure,
        meaning_ok=meaning,
        fillers=fillers,
        speech_onset_s=onset_s,
    )
    key, rating = expected_key(
        structure=structure, meaning=meaning, fillers=fillers, onset_s=onset_s
    )

    decision = semantic.evaluate_fallback(facts)

    assert (decision.key, decision.rating) == (key, rating), (
        f"onset={onset_s}s fillers={fillers} structure={structure} meaning={meaning}"
    )
    assert decision.reason_pt


def test_the_rating_scale_is_the_fsrs_one() -> None:
    assert semantic.RATING_BY_KEY == {"again": 1, "hard": 2, "good": 3, "easy": 4}
    for key, rating in semantic.RATING_BY_KEY.items():
        assert semantic.rating_for_key(key) == rating
    with pytest.raises(semantic.SemanticRubricError, match="unknown rating key"):
        semantic.rating_for_key("perfect")


def test_thresholds_come_from_the_yaml_not_from_python() -> None:
    rubric = copy.deepcopy(ext_config.review_rubric())
    rubric["fallback_without_capt"]["again"]["any_of"]["speech_onset_gt_s"] = 2.0
    facts = semantic.AnswerFacts(True, True, 0, 2.5)

    assert semantic.evaluate_fallback(facts).key == "good"  # canonical table
    modified = semantic.evaluate_fallback(facts, rubric=rubric)
    assert (modified.key, modified.rating) == ("again", 1)


def test_a_rule_without_a_match_falls_back_to_the_default() -> None:
    rubric = {
        "precedence": ["again", "hard", "easy", "good"],
        "default": "hard",
        "fallback_without_capt": {
            "again": {"any_of": {"target_structure_present": False}},
            "hard": {"any_of": {"fillers_gte": 99}},
            "easy": {"all_of": {"fillers_eq": 99}},
            "good": {"all_of": {"fillers_eq": 98}},
        },
    }
    decision = semantic.evaluate_fallback(
        semantic.AnswerFacts(True, True, 0, 1.0), rubric=rubric
    )

    assert (decision.key, decision.rating) == ("default", 2)
    assert decision.is_default
    assert "Difícil" in decision.reason_pt


def test_unknown_facts_and_missing_tables_are_loud() -> None:
    with pytest.raises(semantic.SemanticRubricError, match="accuracy"):
        semantic.evaluate_fallback(
            semantic.AnswerFacts(True, True, 0, 1.0),
            rubric={
                "precedence": ["again"],
                "default": "hard",
                "fallback_without_capt": {"again": {"any_of": {"accuracy_lt": 65}}},
            },
        )
    with pytest.raises(semantic.SemanticRubricError, match="fallback_without_capt"):
        semantic.evaluate_fallback(
            semantic.AnswerFacts(True, True, 0, 1.0), rubric={"precedence": ["again"]}
        )


def test_the_reason_is_short_portuguese_without_generic_praise() -> None:
    decision = semantic.evaluate_fallback(semantic.AnswerFacts(True, True, 0, 1.2))

    assert decision.reason_pt.endswith(".")
    assert len(decision.reason_pt) <= 160
    assert "1,2 s" in decision.reason_pt
    for praise in ("Muito bem", "Parabéns", "Excelente", "Ótimo trabalho", "Incrível"):
        assert praise not in decision.reason_pt


def test_deviations_are_quoted_in_the_reason() -> None:
    result = graded_answer(
        deviations=[
            {"type": "wrong_preposition", "quote": "push back in", "expected": "push back on"},
            {"type": "missing_object", "quote": "I'll check", "expected": "I'll check it"},
        ]
    )

    assert semantic.deviation_note(result) == (
        "preposição: 'push back in' → 'push back on' · "
        "objeto ausente: 'I'll check' → 'I'll check it'"
    )
    assert semantic.deviation_note(graded_answer()) is None


# --------------------------------------------------------------------------- #
# GET /reviews/due — order, limit, budget, counters, cue-only payload
# --------------------------------------------------------------------------- #
async def test_due_queue_puts_the_soonest_first_and_respects_the_limit(
    patched_scope: None, session
) -> None:
    third = await make_card(session, due_at=NOW - timedelta(hours=1))
    first = await make_card(session, due_at=NOW - timedelta(hours=3))
    second = await make_card(session, due_at=NOW - timedelta(hours=2))
    await make_card(session, status="suspended", due_at=NOW - timedelta(hours=4))
    await make_card(session, status="archived", due_at=NOW - timedelta(hours=5))
    later = await make_card(session, due_at=NOW + timedelta(hours=1))
    # Already reviewed once: an active card that is not due yet is not "new".
    session.add(
        SpokenReviewLog(
            card_id=later.id,
            user_id=USER,
            rating=3,
            mode="active_drill",
            review_datetime_utc=NOW - timedelta(days=2),
        )
    )
    await session.commit()

    with frozen_time(NOW):
        async with client(build_app()) as http:
            page = await http.get("/api/ext/reviews/due", params={"limit": 2})
            everything = await http.get("/api/ext/reviews/due", params={"limit": 20})

    assert page.status_code == 200, page.text
    payload = page.json()
    assert [item["card_id"] for item in payload["items"]] == [str(first.id), str(second.id)]
    assert payload["count"] == 2
    assert payload["due_total"] == 3
    assert [item["card_id"] for item in everything.json()["items"]] == [
        str(first.id),
        str(second.id),
        str(third.id),
    ]


async def test_due_payload_never_reveals_the_target(patched_scope: None, session) -> None:
    card = await make_card(session)
    await session.commit()

    with frozen_time(NOW):
        async with client(build_app()) as http:
            response = await http.get("/api/ext/reviews/due")

    assert response.status_code == 200
    body = response.json()
    assert list(body["items"][0]) == ["card_id", "kind", "prompt_cue", "due_at"]
    assert body["items"][0]["prompt_cue"] == PROMPT_CUE
    assert body["items"][0]["kind"] == "review"
    for secret in (TARGET, "register_casual", "reference_audio", "I'd push back", "target_ipa"):
        assert secret not in response.text, secret
    assert str(card.id) in response.text


async def test_due_total_agrees_with_the_queue_it_describes(
    patched_scope: None, session
) -> None:
    for index in range(4):
        await make_card(session, due_at=NOW - timedelta(minutes=10 * (index + 1)))
    await session.commit()

    with frozen_time(NOW):
        async with client(build_app()) as http:
            payload = (await http.get("/api/ext/reviews/due", params={"limit": 2})).json()

    assert payload["count"] == 2
    assert payload["due_total"] == 4, "the header counter is not the page size"


async def test_new_cards_are_queued_until_the_daily_budget_is_used(
    patched_scope: None, session
) -> None:
    new_cards = [await make_card(session, status="active", due_at=None) for _ in range(3)]
    await session.commit()
    budget = ext_config.flags()["srs"]["new_cards_per_day"]

    with frozen_time(NOW):
        async with client(build_app()) as http:
            before = (await http.get("/api/ext/reviews/due")).json()
        assert before["new_remaining"] == budget
        assert before["new_limit"] == budget
        assert {item["kind"] for item in before["items"]} == {"new"}
        assert {item["card_id"] for item in before["items"]} == {
            str(card.id) for card in new_cards
        }

        # Introduce `budget` cards today through the service layer: the queue may
        # not hand out a single new card beyond the budget of §3.6.
        for _ in range(budget):
            card = await make_card(session, status="active", due_at=None)
            await srs_service.log_review(
                session, card.id, 3, "active_drill", user_id=USER, now=NOW, commit=False
            )
        await session.commit()

        async with client(build_app()) as http:
            after = (await http.get("/api/ext/reviews/due")).json()

    assert after["new_remaining"] == 0
    assert after["items"] == []
    assert after["due_total"] == 0


async def test_a_proposed_card_is_not_reviewable_before_it_is_accepted(
    patched_scope: None, session
) -> None:
    proposed = await make_card(session, status="proposed", due_at=None)
    due_proposal = await make_card(session, status="proposed")
    await session.commit()

    with frozen_time(NOW):
        async with client(build_app()) as http:
            queue = (await http.get("/api/ext/reviews/due")).json()

    assert queue["items"] == [], "T4.4 accepts the card before FSRS sees it"
    assert queue["due_total"] == 0
    assert str(proposed.id) not in json.dumps(queue)
    assert str(due_proposal.id) not in json.dumps(queue)

    # Accepting it (the T4.4 transition) is what puts it in the queue.
    proposed.status = "active"
    proposed.due_at = None
    await session.commit()
    with frozen_time(NOW):
        async with client(build_app()) as http:
            accepted = (await http.get("/api/ext/reviews/due")).json()

    assert [item["card_id"] for item in accepted["items"]] == [str(proposed.id)]
    assert accepted["items"][0]["kind"] == "new"


async def test_done_today_counts_only_this_users_reviews_of_the_utc_day(
    patched_scope: None, session
) -> None:
    mine = await make_card(session)
    theirs = await make_card(session, user_id=OTHER_USER)
    yesterday = await make_card(session, due_at=NOW - timedelta(days=1))
    await session.commit()
    for card, user_id, when in (
        (mine, USER, NOW),
        (theirs, OTHER_USER, NOW),
        (yesterday, USER, NOW - timedelta(days=1)),
    ):
        await srs_service.log_review(
            session, card.id, 3, "active_drill", user_id=user_id, now=when, commit=False
        )
    await session.commit()

    with frozen_time(NOW):
        async with client(build_app()) as http:
            payload = (await http.get("/api/ext/reviews/due")).json()

    assert payload["done_today"] == 1


async def test_the_queue_requires_the_upstream_jwt() -> None:
    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("reviews",)))

    async with client(application) as http:
        anonymous = await http.get("/api/ext/reviews/due")
        with_header = await http.get(
            "/api/ext/reviews/due", headers={"Authorization": "Bearer token"}
        )

    assert anonymous.status_code == 401
    assert with_header.status_code == 501, "the JWT seam lands with T3.3"


# --------------------------------------------------------------------------- #
# POST /reviews/{card_id} — grading, storage, reveal
# --------------------------------------------------------------------------- #
async def test_submit_grades_stores_the_answer_and_reveals_the_target(
    patched_scope: None, session, store: MemoryTTSStore, router: FakeRouter, bus
) -> None:
    card = await make_card(
        session, reference_audio_url="https://minio.test/cards/x/target_1.0.mp3"
    )
    card_id = card.id
    await session.commit()
    await store.put(
        card_audio_key(str(card_id), "target", 0.75),
        b"slow-clip",
        cache_key="slow",
        content_type="audio/mpeg",
    )
    router.queue_structured(
        PROFILE,
        graded_answer(
            deviations=[
                {"type": "missing_subject", "quote": "would push back", "expected": "I would"}
            ]
        ),
    )
    queue = bus.subscribe("review.logged")

    with frozen_time(NOW):
        response = await post_answer(build_app(), card_id)

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["rating"] == 3, "structure+meaning, 1 filler, 1,2 s -> good"
    assert payload["suggested_rating"] == 3
    assert payload["matched"] == "good"
    assert payload["is_override"] is False
    assert payload["mode"] == "active_drill"
    assert payload["semantic"]["target_structure_present"] is True
    assert payload["semantic"]["suggested_rating_without_capt"] == 3
    assert payload["semantic"]["deviations"][0]["type"] == "missing_subject"
    assert "sujeito ausente" in payload["reason_pt"]
    assert datetime.fromisoformat(payload["due_at"]) > NOW

    reveal = payload["reveal"]
    assert reveal["target_sentence"] == TARGET
    assert reveal["registers"] == {
        "casual": "I'd push back on that deadline.",
        "native": "I'd push back on the deadline, honestly.",
        "formal": "I would respectfully push back on that deadline.",
    }
    assert reveal["target_ipa"] == "aɪ wʊd pʊʃ bæk"
    assert reveal["pb_trap_tip"].startswith("'push back on'")
    assert reveal["answer_transcript"] == ANSWER
    assert [variant["speed"] for variant in reveal["audio"]] == [0.75, 1.0]
    assert reveal["audio"][0]["url"].startswith("memory://ep-memory/cards/")
    assert reveal["audio"][1]["url"] == "https://minio.test/cards/x/target_1.0.mp3"
    assert reveal["answer_audio_url"].startswith("memory://ep-memory/takes/")

    rows = await log_rows(session)
    assert len(rows) == 1
    log = rows[0]
    assert log.card_id == card_id
    assert log.user_id == USER
    assert int(log.rating) == 3
    assert log.mode == "active_drill"
    assert int(log.recall_latency_ms) == 1200
    assert log.is_override is False
    assert log.semantic_json["review_result"]["meaning_ok"] is True
    assert log.semantic_json["rubric"]["matched"] == "good"
    assert log.semantic_json["rubric"]["facts"] == {
        "target_structure_present": True,
        "meaning_ok": True,
        "fillers": 1,
        "speech_onset_s": 1.2,
    }
    assert log.semantic_json["transcript"] == ANSWER
    assert log.semantic_json["onset_latency_ms"] == 1200
    assert log.semantic_json["take_key"].startswith(f"takes/{card_id}/")
    assert log.semantic_json["take_key"].endswith(".wav")

    envelope = queue.get_nowait()
    assert envelope.event == "review.logged"
    assert envelope.key == str(log.id)
    assert envelope.payload == {
        "log_id": int(log.id),
        "card_id": str(card_id),
        "mode": "active_drill",
    }

    stored = await session.get(SpokenCard, card_id)
    assert stored is not None
    assert stored.status == "active"
    assert stored.due_at is not None


async def test_the_audio_object_carries_the_review_metadata(
    patched_scope: None, session, store: MemoryTTSStore, router: FakeRouter
) -> None:
    card = await make_card(session)
    await session.commit()
    router.queue_structured(PROFILE, graded_answer())

    with frozen_time(NOW):
        response = await post_answer(build_app(), card.id)

    assert response.status_code == 200
    (key,) = store.puts
    assert key.startswith(f"takes/{card.id}/")
    assert store.objects[key] == AUDIO_BYTES
    metadata = store.metadata[key]
    assert metadata["ep-kind"] == "review-answer"
    assert metadata["ep-source"] == "review_queue"
    assert metadata["content-type"] == AUDIO_TYPE


async def test_the_rubric_rating_wins_over_the_model_suggestion(
    patched_scope: None, session, router: FakeRouter
) -> None:
    card = await make_card(session)
    await session.commit()
    router.queue_structured(PROFILE, graded_answer(rating=4, structure=False))

    with frozen_time(NOW):
        response = await post_answer(build_app(), card.id, onset_latency_ms=800)

    payload = response.json()
    assert payload["semantic"]["suggested_rating_without_capt"] == 4
    assert payload["rating"] == 1, "the model cannot override the rubric"
    assert payload["suggested_rating"] == 1
    assert payload["matched"] == "again"


@pytest.mark.parametrize("latency_ms,expected", [(800, 4), (2000, 3), (4000, 2), (7000, 1)])
async def test_the_speech_onset_latency_decides_the_rating(
    patched_scope: None, session, router: FakeRouter, latency_ms: int, expected: int
) -> None:
    card = await make_card(session)
    await session.commit()
    router.queue_structured(PROFILE, graded_answer())

    with frozen_time(NOW):
        response = await post_answer(
            build_app(), card.id, onset_latency_ms=latency_ms, transcript="I would push back."
        )

    assert response.json()["rating"] == expected
    rows = await log_rows(session)
    assert int(rows[0].recall_latency_ms) == latency_ms


async def test_fillers_measured_on_the_verbatim_lower_the_rating(
    patched_scope: None, session, router: FakeRouter
) -> None:
    card = await make_card(session)
    await session.commit()
    router.queue_structured(PROFILE, graded_answer())

    with frozen_time(NOW):
        response = await post_answer(
            build_app(),
            card.id,
            transcript="Um, uh, I would push back on that deadline.",
            onset_latency_ms=1200,
        )

    payload = response.json()
    assert payload["rating"] == 2
    assert payload["matched"] == "hard"
    assert "2 hesitações" in payload["reason_pt"]


async def test_an_installed_transcriber_supplies_the_verbatim(
    patched_scope: None, session, router: FakeRouter
) -> None:
    card = await make_card(session)
    await session.commit()
    router.queue_structured(PROFILE, graded_answer())
    seen: list[tuple[bytes, str]] = []

    async def transcriber(data: bytes, content_type: str) -> str:
        seen.append((data, content_type))
        return "I would push back on that deadline, if I were you."

    reviews_api.set_transcriber(transcriber)

    with frozen_time(NOW):
        data, files = answer_form(transcript=None)
        async with client(build_app()) as http:
            response = await http.post(f"/api/ext/reviews/{card.id}", data=data, files=files)

    assert response.status_code == 200, response.text
    assert seen == [(AUDIO_BYTES, AUDIO_TYPE)]
    assert response.json()["reveal"]["answer_transcript"] == (
        "I would push back on that deadline, if I were you."
    )


async def test_without_a_transcript_the_route_answers_503(
    patched_scope: None, session, router: FakeRouter, store: MemoryTTSStore
) -> None:
    card = await make_card(session)
    await session.commit()

    with frozen_time(NOW):
        data, files = answer_form(transcript=None)
        async with client(build_app()) as http:
            response = await http.post(f"/api/ext/reviews/{card.id}", data=data, files=files)

    assert response.status_code == 503
    assert "transcriber" in response.json()["detail"]
    assert store.puts == [], "nothing is stored for a review that was not graded"
    assert await log_rows(session) == []


async def test_a_grader_failure_does_not_write_a_review(
    patched_scope: None, session, router: FakeRouter, store: MemoryTTSStore, bus
) -> None:
    card = await make_card(session)
    await session.commit()
    router.queue_failure(PROFILE, ProviderError("HTTP 503", status_code=503))
    queue = bus.subscribe("review.logged")

    with frozen_time(NOW):
        response = await post_answer(build_app(), card.id)

    assert response.status_code == 502
    assert "could not rate" in response.json()["detail"]
    assert await log_rows(session) == []
    assert store.puts == []
    assert queue.empty()


# --------------------------------------------------------------------------- #
# POST /reviews/{card_id} — the manual override
# --------------------------------------------------------------------------- #
async def test_override_is_an_appended_row_with_the_flag(
    patched_scope: None, session, router: FakeRouter
) -> None:
    card = await make_card(session)
    card_id = card.id
    await session.commit()
    router.queue_structured(PROFILE, graded_answer())

    with frozen_time(NOW):
        graded = await post_answer(build_app(), card_id)
        assert graded.status_code == 200, graded.text
        first_row_id = int((await log_rows(session))[0].id)
        async with client(build_app()) as http:
            overridden = await http.post(
                f"/api/ext/reviews/{card_id}", data={"override_rating": "1"}
            )

    assert overridden.status_code == 200, overridden.text
    payload = overridden.json()
    assert payload["rating"] == 1
    assert payload["is_override"] is True
    assert payload["suggested_rating"] is None
    assert payload["semantic"] is None
    assert "ajustada" in payload["reason_pt"]
    assert payload["reveal"]["target_sentence"] == TARGET

    rows = await log_rows(session)
    assert len(rows) == 2, "the append-only log keeps both ratings"
    assert int(rows[0].id) == first_row_id
    assert int(rows[1].rating) == 1
    assert rows[1].is_override is True
    assert rows[1].semantic_json["override"]["rating"] == 1
    assert rows[1].semantic_json["reason_pt"]

    stored = await session.get(SpokenCard, card_id)
    assert stored is not None
    assert stored.due_at is not None

    with frozen_time(NOW):
        async with client(build_app()) as http:
            queue = (await http.get("/api/ext/reviews/due")).json()
    assert queue["done_today"] == 1, "an override is not a second card reviewed"


async def test_override_cannot_carry_audio_again(patched_scope: None, session) -> None:
    card = await make_card(session)
    await session.commit()

    with frozen_time(NOW):
        data, files = answer_form(override_rating=2)
        async with client(build_app()) as http:
            response = await http.post(f"/api/ext/reviews/{card.id}", data=data, files=files)

    assert response.status_code == 422
    assert "override_rating cannot be combined" in response.json()["detail"]
    assert await log_rows(session) == []


async def test_override_out_of_range_is_a_validation_error(
    patched_scope: None, session
) -> None:
    card = await make_card(session)
    await session.commit()

    with frozen_time(NOW):
        async with client(build_app()) as http:
            too_high = await http.post(
                f"/api/ext/reviews/{card.id}", data={"override_rating": "5"}
            )
            too_low = await http.post(
                f"/api/ext/reviews/{card.id}", data={"override_rating": "0"}
            )

    assert too_high.status_code == 422
    assert too_low.status_code == 422
    assert await log_rows(session) == []


# --------------------------------------------------------------------------- #
# Validation, ownership and card state
# --------------------------------------------------------------------------- #
async def test_an_answer_without_audio_is_a_422(patched_scope: None, session) -> None:
    card = await make_card(session)
    await session.commit()

    with frozen_time(NOW):
        async with client(build_app()) as http:
            response = await http.post(
                f"/api/ext/reviews/{card.id}",
                data={"transcript": ANSWER, "onset_latency_ms": "1200"},
            )

    assert response.status_code == 422
    assert "audio is required" in response.json()["detail"]


async def test_an_answer_without_the_latency_is_a_422(patched_scope: None, session) -> None:
    card = await make_card(session)
    await session.commit()

    with frozen_time(NOW):
        data, files = answer_form(onset_latency_ms=None)
        async with client(build_app()) as http:
            response = await http.post(f"/api/ext/reviews/{card.id}", data=data, files=files)

    assert response.status_code == 422
    assert "onset_latency_ms is required" in response.json()["detail"]


async def test_empty_and_oversized_audio_are_refused(
    patched_scope: None, session, monkeypatch: pytest.MonkeyPatch
) -> None:
    card = await make_card(session)
    await session.commit()

    with frozen_time(NOW):
        empty = await post_answer(build_app(), card.id, audio=("answer.wav", b"", AUDIO_TYPE))
        assert empty.status_code == 422
        assert "empty" in empty.json()["detail"]

        monkeypatch.setattr(reviews_api, "MAX_AUDIO_BYTES", 4)
        oversized = await post_answer(
            build_app(), card.id, audio=("answer.wav", b"12345", AUDIO_TYPE)
        )

    assert oversized.status_code == 413
    assert "at most 4 bytes" in oversized.json()["detail"]
    assert await log_rows(session) == []


async def test_an_unknown_card_is_a_404(patched_scope: None, router: FakeRouter) -> None:
    with frozen_time(NOW):
        response = await post_answer(build_app(), uuid.uuid4())

    assert response.status_code == 404


async def test_another_users_card_is_a_404(
    patched_scope: None, session, router: FakeRouter
) -> None:
    card = await make_card(session, user_id=OTHER_USER)
    await session.commit()

    with frozen_time(NOW):
        response = await post_answer(build_app(), card.id)

    assert response.status_code == 404, "no existence leak"
    assert await log_rows(session) == []


async def test_a_suspended_card_cannot_be_reviewed(
    patched_scope: None, session, router: FakeRouter
) -> None:
    card = await make_card(session, status="suspended")
    await session.commit()

    with frozen_time(NOW):
        response = await post_answer(build_app(), card.id)

    assert response.status_code == 409
    assert "suspended" in response.json()["detail"]
    assert await log_rows(session) == []


async def test_the_review_route_requires_the_upstream_jwt() -> None:
    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("reviews",)))

    async with client(application) as http:
        response = await http.post(
            f"/api/ext/reviews/{uuid.uuid4()}",
            data={"transcript": ANSWER, "onset_latency_ms": "1200"},
            files={"audio": ("answer.wav", AUDIO_BYTES, AUDIO_TYPE)},
        )

    assert response.status_code == 401


# --------------------------------------------------------------------------- #
# T6.2 — the route grades with the full CAPT table (ROADMAP §7 T6.2)
# --------------------------------------------------------------------------- #
async def test_capt_evidence_grades_with_the_full_table(
    patched_scope: None, session, router: FakeRouter, store: MemoryTTSStore
) -> None:
    """Accuracy + prosody + onset + fillers decide the rating and reach the log."""
    card = await make_card(session)
    await session.commit()
    router.queue_structured(
        PROFILE,
        graded_answer(
            deviations=[
                {"type": "wrong_preposition", "quote": "push back in", "expected": "push back on"}
            ]
        ),
    )
    stub = install_capt(CaptStub(evidence=capt_evidence()))

    with frozen_time(NOW):
        response = await post_answer(build_app(), card.id, onset_latency_ms=2000)

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["rubric_table"] == "capt"
    assert (payload["matched"], payload["rating"]) == ("good", 3)
    assert payload["open_studio"] is False
    assert payload["suggested_rating"] == 3
    assert "acurácia 95" in payload["reason_pt"]
    assert "prosódia 90" in payload["reason_pt"]
    assert "preposição: 'push back in' → 'push back on'" in payload["reason_pt"]
    assert "acurácia 95" in payload["reason_pt"]
    assert stub.calls == [(AUDIO_BYTES, AUDIO_TYPE, TARGET)], "scripted with the card target"
    assert len(store.puts) == 1

    rows = await log_rows(session)
    assert len(rows) == 1
    log = rows[0]
    assert int(log.rating) == 3
    assert float(log.pron_score) == 95.0
    assert float(log.prosody_score) == 90.0
    assert float(log.fluency_score) == 88.0
    assert int(log.recall_latency_ms) == 2000
    assert log.heard_ipa == "aɪ wud"
    assert log.is_override is False
    assert log.review_datetime_utc.replace(tzinfo=UTC) == NOW, "the log is UTC (ADR-006)"
    semantic_json = log.semantic_json
    assert semantic_json["rubric"]["table"] == "capt"
    assert semantic_json["rubric"]["facts"]["accuracy"] == 95.0
    assert semantic_json["rubric"]["facts"]["prosody"] == 90.0
    assert semantic_json["acoustic_evidence"]["overall"]["prosody_score"] == 90.0
    assert semantic_json["scores"] == {
        "pron_score": 95.0,
        "prosody_score": 90.0,
        "fluency_score": 88.0,
        "heard_ipa": "aɪ wud",
    }
    assert semantic_json["studio"]["guide_speeds"] == [0.75, 1.0]
    assert "capt_error" not in semantic_json


async def test_a_capt_again_opens_the_take_studio(
    patched_scope: None, session, router: FakeRouter
) -> None:
    """Again/Hard from the CAPT table is the trigger the Take Studio reads (T6.1)."""
    card = await make_card(session)
    await session.commit()
    router.queue_structured(PROFILE, graded_answer())
    install_capt(
        CaptStub(
            evidence=capt_evidence(
                overall={
                    "accuracy_score": 60.0,
                    "prosody_score": 70.0,
                    "pron_score": 60.0,
                    "fluency_score": 70.0,
                }
            )
        )
    )

    with frozen_time(NOW):
        response = await post_answer(build_app(), card.id, onset_latency_ms=2000)

    payload = response.json()
    assert payload["rubric_table"] == "capt"
    assert (payload["matched"], payload["rating"]) == ("again", 1)
    assert payload["open_studio"] is True
    assert "Acurácia 60" in payload["reason_pt"]

    log = (await log_rows(session))[0]
    assert int(log.rating) == 1
    assert log.semantic_json["rubric"]["matched"] == "again"
    assert log.semantic_json["studio"]["open_studio"] is True
    assert log.semantic_json["studio"]["max_reps_per_passage"] == 8


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (CaptProviderError("HTTP 503", status_code=503), "capt_provider_error"),
        (CaptAuthError("HTTP 401", status_code=401), "capt_auth_error"),
        (CaptTimeoutError("timeout"), "capt_timeout_error"),
        (CaptBudgetError("free tier exhausted"), "capt_budget_error"),
        (CaptConfigurationError("no AZURE_SPEECH_KEY"), "capt_configuration_error"),
        (RuntimeError("unexpected"), "capt_error"),
    ],
)
async def test_a_capt_failure_falls_back_with_the_reason_recorded(
    patched_scope: None,
    session,
    router: FakeRouter,
    store: MemoryTTSStore,
    error: BaseException,
    code: str,
) -> None:
    """Azure fails: the review is still rated by T4.3 and says why (criterion 2)."""
    card = await make_card(session)
    await session.commit()
    router.queue_structured(PROFILE, graded_answer())
    install_capt(CaptStub(error=error))

    with frozen_time(NOW):
        response = await post_answer(build_app(), card.id, onset_latency_ms=1200)

    assert response.status_code == 200, "a provider fault never loses the review"
    payload = response.json()
    assert payload["rubric_table"] == "fallback_without_capt"
    assert (payload["matched"], payload["rating"]) == ("good", 3)
    assert payload["open_studio"] is False
    assert "Avaliação sem CAPT" in payload["reason_pt"]
    assert len(store.puts) == 1, "the recording is still stored"

    rows = await log_rows(session)
    assert len(rows) == 1
    log = rows[0]
    assert int(log.recall_latency_ms) == 1200
    for column in (log.pron_score, log.prosody_score, log.fluency_score):
        assert column is None
    assert log.heard_ipa is None
    semantic_json = log.semantic_json
    assert semantic_json["capt_error"]["code"] == code
    assert semantic_json["rubric"]["fallback_reason"] == code
    assert semantic_json["rubric"]["table"] == "fallback_without_capt"
    assert "acoustic_evidence" not in semantic_json


async def test_evidence_without_prosody_falls_back_but_keeps_the_pron_score(
    patched_scope: None, session, router: FakeRouter
) -> None:
    """ADR-019: an en-GB take has accuracy but no prosody — never a guessed score."""
    card = await make_card(session)
    await session.commit()
    router.queue_structured(PROFILE, graded_answer())
    install_capt(
        CaptStub(
            evidence=capt_evidence(
                overall={
                    "accuracy_score": 88.0,
                    "prosody_score": None,
                    "pron_score": 88.0,
                    "fluency_score": 80.0,
                },
                prosody=None,
            )
        )
    )

    with frozen_time(NOW):
        response = await post_answer(build_app(), card.id, onset_latency_ms=1200)

    payload = response.json()
    assert payload["rubric_table"] == "fallback_without_capt"
    assert (payload["matched"], payload["rating"]) == ("good", 3)
    assert "prosódia indisponível no CAPT" in payload["reason_pt"]

    log = (await log_rows(session))[0]
    assert float(log.pron_score) == 88.0
    assert log.prosody_score is None
    assert float(log.fluency_score) == 80.0
    assert log.heard_ipa == "aɪ wud"
    assert log.semantic_json["capt_error"]["code"] == "capt_missing_prosody"
    assert log.semantic_json["acoustic_evidence"]["overall"]["accuracy_score"] == 88.0


@pytest.mark.parametrize(
    "evidence",
    [
        {"overall": {}},
        ["not", "an", "object"],
        {"overall": {"accuracy_score": "high"}},
    ],
)
async def test_an_assessment_outside_the_contract_falls_back(
    patched_scope: None, session, router: FakeRouter, evidence: Any
) -> None:
    card = await make_card(session)
    await session.commit()
    router.queue_structured(PROFILE, graded_answer())
    install_capt(CaptStub(evidence=evidence))

    with frozen_time(NOW):
        response = await post_answer(build_app(), card.id)

    assert response.status_code == 200
    payload = response.json()
    assert payload["rubric_table"] == "fallback_without_capt"
    assert payload["rating"] == 3
    assert "evidência acústica inválida" in payload["reason_pt"]
    log = (await log_rows(session))[0]
    assert log.semantic_json["capt_error"]["code"] == "capt_invalid_evidence"
    assert log.pron_score is None


async def test_without_an_assessor_the_t4_3_path_is_unchanged(
    patched_scope: None, session, router: FakeRouter
) -> None:
    """No CAPT installed: the payload and the log columns are exactly T4.3's."""
    card = await make_card(session)
    await session.commit()
    router.queue_structured(PROFILE, graded_answer())
    assert reviews_api.get_capt_assessor() is None

    with frozen_time(NOW):
        response = await post_answer(build_app(), card.id)

    payload = response.json()
    assert payload["rubric_table"] == review_rubric.FALLBACK_TABLE
    assert (payload["matched"], payload["rating"]) == ("good", 3)
    assert payload["open_studio"] is False

    log = (await log_rows(session))[0]
    assert log.pron_score is None
    assert log.prosody_score is None
    assert log.fluency_score is None
    assert log.heard_ipa is None
    assert int(log.recall_latency_ms) == 1200
    assert set(log.semantic_json) == {
        "review_result",
        "rubric",
        "reason_pt",
        "transcript",
        "take_key",
        "onset_latency_ms",
    }
    assert log.semantic_json["rubric"]["facts"] == {
        "target_structure_present": True,
        "meaning_ok": True,
        "fillers": 1,
        "speech_onset_s": 1.2,
    }


async def test_the_manual_override_is_preserved_with_capt_installed(
    patched_scope: None, session, router: FakeRouter
) -> None:
    """The override stays an appended row and does not re-run the CAPT (criterion 3)."""
    card = await make_card(session)
    card_id = card.id
    await session.commit()
    router.queue_structured(PROFILE, graded_answer())
    stub = install_capt(
        CaptStub(
            evidence=capt_evidence(
                overall={
                    "accuracy_score": 60.0,
                    "prosody_score": 70.0,
                    "pron_score": 60.0,
                    "fluency_score": 70.0,
                }
            )
        )
    )

    with frozen_time(NOW):
        graded = await post_answer(build_app(), card_id, onset_latency_ms=2000)
        assert graded.status_code == 200, graded.text
        async with client(build_app()) as http:
            overridden = await http.post(
                f"/api/ext/reviews/{card_id}", data={"override_rating": "3"}
            )

    assert graded.json()["rating"] == 1
    payload = overridden.json()
    assert overridden.status_code == 200, overridden.text
    assert payload["rating"] == 3
    assert payload["is_override"] is True
    assert payload["suggested_rating"] is None
    assert payload["semantic"] is None
    assert payload["rubric_table"] is None
    assert payload["open_studio"] is False
    assert len(stub.calls) == 1, "an override is the learner's correction, not a new take"

    rows = await log_rows(session)
    assert len(rows) == 2, "the append-only log keeps both ratings"
    assert int(rows[0].rating) == 1
    assert float(rows[0].pron_score) == 60.0
    assert int(rows[1].rating) == 3
    assert rows[1].is_override is True
    assert rows[1].pron_score is None
    assert rows[1].semantic_json["override"]["rating"] == 3

    with frozen_time(NOW):
        async with client(build_app()) as http:
            queue = (await http.get("/api/ext/reviews/due")).json()
    assert queue["done_today"] == 1

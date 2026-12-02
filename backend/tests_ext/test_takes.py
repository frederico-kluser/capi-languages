"""The Estúdio de Takes end to end, offline (ROADMAP §7 T6.1).

What is exercised here, with no provider, no network and no MinIO:

* the **canonical limits** — guided speeds, target score, repetition cap and the
  session window come from ``config/providers.yaml``,
  ``content/rubrics/review_rubric.yaml`` and ``content/protocols/shadowing.yaml``,
  never from numbers written in Python (preamble, rule 5);
* the **audited sentence** — amber 70–79 / red < 70 word marks, expected vs heard
  IPA, and the PB→EN tip of ``content/taxonomy/pb_en.yaml`` (T0.4);
* the **history and progression** — best take, 0,75x → 1,0x at the target score,
  fatigue at the repetition cap and one attempt per studio session;
* the **routes** — ``GET /takes/{card_id}``, ``POST /takes`` and
  ``GET /takes/{card_id}/history`` with their error contract (404/409/413/422/502/
  503, auth seam, idempotency key, persisted recording and JSON sidecars);
* the **synchronous re-evaluation** — one POST takes the T5.1 path
  (``app.ext.capt.sync_takes.evaluate_take``) with the fake Azure transport of
  ``test_capt`` and answers under the 2 s p50 SLA.

Every route runs against the offline seams: the in-memory object store, an
injected fast assessor (:class:`FakeAssessor`) and the fake CAPT client of T5.1.
"""

from __future__ import annotations

import asyncio
import json
import uuid
import wave
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.ext.api import PUBLIC_PREFIX, build_router
from app.ext.api import takes as takes_api
from app.ext.api.deps import CurrentUser, current_user
from app.ext.capt import normalize
from app.ext.capt.azure import (
    CaptBudgetError,
    CaptNoSpeechError,
    CaptProviderError,
)
from app.ext.core.clock import utcnow
from app.ext.db.models import ProviderUsage, SpokenCard
from app.ext.tts.cache import MemoryTTSStore, TTSStorageError, card_audio_key
from tests_ext.test_capt import FakeAzureClient, install_fork_capt_profiles

NOW = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
USER = 7
OTHER_USER = 9
CUE = "Peça o prazo revisado sem parecer evasivo"
TARGET = "The ship left."
REG_CASUAL = "The ship took off."
REG_NATIVE = "The ship has left."
REG_FORMAL = "The vessel departed."
IPA = "ðə ʃɪp lɛft"
TRAP = "'ship' — não 'sheep'."


# --------------------------------------------------------------------------- #
# Fixtures and helpers
# --------------------------------------------------------------------------- #
@pytest.fixture(autouse=True)
def fork_capt_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """The CAPT engine is kept for forks; the tests install its profile."""
    install_fork_capt_profiles(monkeypatch)


def _wav(ms: float = 2000, *, sample_rate: int = 16_000, channels: int = 1) -> bytes:
    """A valid PCM16 16 kHz mono WAV of ``ms`` milliseconds (ADR-006)."""
    import io

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(channels)
        writer.setsampwidth(2)
        writer.setframerate(sample_rate)
        writer.writeframes(b"\x10\x00" * int(sample_rate * ms / 1000) * channels)
    return buffer.getvalue()


TAKE_AUDIO = ("take.wav", _wav(2000), "audio/wav")


@pytest.fixture
def store() -> Iterator[MemoryTTSStore]:
    """In-memory object store installed as the take store."""
    memory = MemoryTTSStore(bucket="ep-takes")
    takes_api.set_audio_store(memory)
    yield memory
    takes_api.set_audio_store(None)


@pytest.fixture(autouse=True)
def clean_seams() -> Iterator[None]:
    """Every test starts with no assessor and no CAPT client installed."""
    takes_api.set_assessor(None)
    takes_api.set_capt_client(None)
    yield
    takes_api.set_assessor(None)
    takes_api.set_capt_client(None)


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

    monkeypatch.setattr(takes_api, "session_scope", scope)


def build_app(*, user_id: int = USER) -> FastAPI:
    """The takes router mounted like ``app.ext.api.mount_ext`` does."""
    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("takes",)))
    application.dependency_overrides[current_user] = lambda: CurrentUser(id=user_id)
    return application


def client(application: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application), base_url="http://test"
    )


async def make_card(
    session: Any,
    *,
    user_id: int = USER,
    status: str = "active",
    prompt_cue: str = CUE,
    target_sentence: str = TARGET,
    register_casual: str | None = REG_CASUAL,
    register_native: str | None = REG_NATIVE,
    register_formal: str | None = REG_FORMAL,
    target_ipa: str | None = IPA,
    pb_trap_tip: str | None = TRAP,
) -> SpokenCard:
    """Insert one ``ep.spoken_cards`` row (the card API itself is T4.4's)."""
    card = SpokenCard(
        user_id=user_id,
        source="manual",
        prompt_cue=prompt_cue,
        target_sentence=target_sentence,
        register_casual=register_casual,
        register_native=register_native,
        register_formal=register_formal,
        target_ipa=target_ipa,
        pb_trap_tip=pb_trap_tip,
        status=status,
        due_at=NOW,
        desired_retention=0.90,
    )
    session.add(card)
    await session.flush()
    return card


async def post_take(
    application: FastAPI,
    card_id: uuid.UUID | str,
    *,
    audio: tuple[str, bytes, str] | None = None,
    headers: Mapping[str, str] | None = None,
    **fields: Any,
) -> httpx.Response:
    data = {"card_id": str(card_id)}
    data.update({key: str(value) for key, value in fields.items() if value is not None})
    files = {"audio": audio or TAKE_AUDIO}
    async with client(application) as http:
        return await http.post(
            "/api/ext/takes", data=data, files=files, headers=dict(headers or {})
        )


async def get_studio(application: FastAPI, card_id: uuid.UUID | str) -> httpx.Response:
    async with client(application) as http:
        return await http.get(f"/api/ext/takes/{card_id}")


async def get_history(application: FastAPI, card_id: uuid.UUID | str) -> httpx.Response:
    async with client(application) as http:
        return await http.get(f"/api/ext/takes/{card_id}/history")


# --------------------------------------------------------------------------- #
# Canonical acoustic evidence fixtures
# --------------------------------------------------------------------------- #
def phoneme(
    symbol: str, *, score: float = 100.0, heard: str | None = None
) -> dict[str, Any]:
    return {"phoneme": symbol, "score": score, "expected": True, "heard": heard}


def word(
    text: str,
    score: float,
    *,
    phonemes: Sequence[Mapping[str, Any]] = (),
    error: str = "none",
) -> dict[str, Any]:
    return {
        "word": text,
        "accuracy_score": score,
        "error_type": error,
        "offset_ms": 0,
        "duration_ms": 400,
        "phonemes": [dict(item) for item in phonemes],
    }


def deviation(
    taxonomy: str,
    text: str,
    *,
    expected_ipa: str = "ɪ",
    heard_ipa: str = "i",
    score: float = 40.0,
    rule: str = "vowel_i_ih_merge",
) -> dict[str, Any]:
    return {
        "taxonomy": taxonomy,
        "word": text,
        "expected_ipa": expected_ipa,
        "heard_ipa": heard_ipa,
        "score": score,
        "rule": rule,
    }


def evidence(
    *,
    words: Sequence[Mapping[str, Any]],
    deviations: Sequence[Mapping[str, Any]] = (),
    accuracy: float = 72.0,
    fluency: float | None = 88.0,
    mode: str = "scripted",
    reference: str | None = None,
    engine: str = "azure",
) -> dict[str, Any]:
    """A canonical ``acoustic_evidence`` document (validated by the T5.1 model)."""
    payload: dict[str, Any] = {
        "engine": engine,
        "utterance_id": str(uuid.uuid4()),
        "mode": mode,
        "audio_duration_ms": 2000,
        "overall": {
            "accuracy_score": accuracy,
            "fluency_score": fluency,
            "completeness_score": 100.0,
            "prosody_score": 81.0,
            "pron_score": 78.4,
        },
        "words": [dict(item) for item in words],
        "deviations": [dict(item) for item in deviations],
    }
    if reference is not None:
        payload["reference_text"] = reference
    return normalize.validate_evidence(payload)


def default_evidence(*, accuracy: float = 72.0) -> dict[str, Any]:
    """The audited sentence of ``TARGET`` as the fake assessor returns it."""
    return evidence(
        words=[
            word("the", 100.0, phonemes=[phoneme("ð")]),
            word(
                "ship",
                42.0,
                phonemes=[
                    phoneme("ʃ"),
                    phoneme("ɪ", score=40.0, heard="i"),
                    phoneme("p"),
                ],
                error="mispronunciation",
            ),
            word("left", 90.0, phonemes=[phoneme("l"), phoneme("ɛ"), phoneme("f"), phoneme("t")]),
        ],
        deviations=[deviation("vowel_collapse", "ship", score=40.0)],
        accuracy=accuracy,
        reference=TARGET,
    )


class FakeAssessor:
    """Fast evaluator installed in place of the CAPT call (no HTTP, no ledger)."""

    def __init__(
        self,
        *,
        evidence_payload: Mapping[str, Any] | None = None,
        latency_ms: int = 850,
        requests: int = 2,
        error: Exception | None = None,
    ) -> None:
        self.evidence = dict(evidence_payload or default_evidence())
        self.latency_ms = latency_ms
        self.requests = requests
        self.error = error
        self.calls: list[tuple[bytes, str]] = []

    async def __call__(self, audio: bytes, *, reference_text: str) -> Any:
        self.calls.append((audio, reference_text))
        if self.error is not None:
            raise self.error
        return SimpleNamespace(
            evidence=self.evidence,
            latency_ms=self.latency_ms,
            requests=self.requests,
        )


# --------------------------------------------------------------------------- #
# Stored take index fixtures
# --------------------------------------------------------------------------- #
def summary(
    take_id: uuid.UUID,
    attempt_id: uuid.UUID,
    *,
    score: float = 70.0,
    speed: float = 0.75,
    created_at: datetime | None = None,
    register: str = "target",
    idempotency_key: str = "",
) -> dict[str, Any]:
    return {
        "take_id": str(take_id),
        "attempt_id": str(attempt_id),
        "score": score,
        "register": register,
        "guide_speed": speed,
        "created_at": (created_at or utcnow()).isoformat().replace("+00:00", "Z"),
        "latency_ms": 820,
        "is_best": False,
        "idempotency_key": idempotency_key,
    }


def take_index(
    card_id: uuid.UUID,
    *summaries: Mapping[str, Any],
    best: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "version": 1,
        "card_id": str(card_id),
        "takes": [dict(item) for item in summaries],
        "best": dict(best) if best is not None else None,
    }


def best_entry(take_id: uuid.UUID, score: float) -> dict[str, Any]:
    return {
        "take_id": str(take_id),
        "score": score,
        "created_at": utcnow().isoformat().replace("+00:00", "Z"),
        "register": "target",
        "guide_speed": 0.75,
    }


# --------------------------------------------------------------------------- #
# Canonical limits
# --------------------------------------------------------------------------- #
def test_the_studio_limits_come_from_the_canonical_files() -> None:
    config = takes_api.load_studio_config()

    assert config.guide_speeds == (0.75, 1.0, 1.15), "config/providers.yaml tts_reference"
    assert config.target_score == 80.0, "content/rubrics/review_rubric.yaml"
    assert config.min_reps == 5, "content/protocols/shadowing.yaml repetitions.min"
    assert config.max_reps == 8, "rubric max_reps_per_passage caps shadowing.max(8)"
    assert config.session_minutes == 15, "shadowing.session.minutes_max"
    assert config.passage_max_seconds == 90, "shadowing.passage.seconds_max"


def test_the_reference_speed_is_the_native_reading_and_start_is_the_slowest() -> None:
    config = takes_api.load_studio_config()

    assert config.reference_speed == 1.0
    assert config.start_speed == 0.75


def _patch_document(
    monkeypatch: pytest.MonkeyPatch, relative_path: str, mutate: Any
) -> None:
    """Patch one canonical YAML document and drop the cached loaders."""
    from app.ext.core import config as ext_config

    original = ext_config.read_yaml

    def read_yaml(path: str) -> dict[str, Any]:
        document = original(path)
        if path != relative_path:
            return document
        mutate(document)
        return document

    monkeypatch.setattr(ext_config, "read_yaml", read_yaml)
    for loader in (
        ext_config.providers,
        ext_config.flags,
        ext_config.review_rubric,
        ext_config.word_game_rubric,
        ext_config.taxonomy_keys,
    ):
        loader.cache_clear()


def _patch_protocol(monkeypatch: pytest.MonkeyPatch, mutate: Any) -> None:
    _patch_document(monkeypatch, takes_api.SHADOWING_PROTOCOL_PATH, mutate)


def test_a_protocol_without_repetitions_is_a_config_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_protocol(monkeypatch, lambda document: document.pop("repetitions"))

    with pytest.raises(takes_api.TakeConfigError, match="repetitions"):
        takes_api.load_studio_config()


def test_min_reps_above_max_is_a_config_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def mutate(document: dict[str, Any]) -> None:
        document["repetitions"]["min"] = 9
        document["repetitions"]["max"] = 8

    _patch_protocol(monkeypatch, mutate)

    with pytest.raises(takes_api.TakeConfigError, match="exceeds max"):
        takes_api.load_studio_config()


def test_a_rubric_without_the_studio_block_is_a_config_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_document(
        monkeypatch,
        takes_api.REVIEW_RUBRIC_PATH,
        lambda document: document.pop(takes_api.STUDIO_RUBRIC_KEY),
    )

    with pytest.raises(takes_api.TakeConfigError, match="on_again_or_hard"):
        takes_api.load_studio_config()


def test_a_target_score_above_one_hundred_is_a_config_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def mutate(document: dict[str, Any]) -> None:
        document[takes_api.STUDIO_RUBRIC_KEY]["target_score"] = 101

    _patch_document(monkeypatch, takes_api.REVIEW_RUBRIC_PATH, mutate)

    with pytest.raises(takes_api.TakeConfigError, match="at most 100"):
        takes_api.load_studio_config()


def test_a_single_guided_speed_is_a_config_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(takes_api, "reference_speeds", lambda: (1.0,))

    with pytest.raises(takes_api.TakeConfigError, match="guided speeds"):
        takes_api.load_studio_config()


def test_broken_tts_speeds_are_a_config_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> tuple[float, ...]:
        raise ValueError("speeds are not a list")

    monkeypatch.setattr(takes_api, "reference_speeds", broken)

    with pytest.raises(takes_api.TakeConfigError, match="invalid tts_reference"):
        takes_api.load_studio_config()


def test_the_effective_cap_is_the_strictest_of_both_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def mutate(document: dict[str, Any]) -> None:
        document[takes_api.STUDIO_RUBRIC_KEY]["max_reps_per_passage"] = 6

    _patch_document(monkeypatch, takes_api.REVIEW_RUBRIC_PATH, mutate)

    assert takes_api.load_studio_config().max_reps == 6


# --------------------------------------------------------------------------- #
# Word marks and the audited sentence
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("score", "expected"),
    [
        (0.0, "red"),
        (69.99, "red"),
        (70.0, "amber"),
        (79.99, "amber"),
        (80.0, "none"),
        (100.0, "none"),
        (None, "none"),
    ],
)
def test_the_word_marks_use_the_roadmap_bands(
    score: float | None, expected: str
) -> None:
    assert takes_api.word_mark(score) == expected


def test_the_amber_band_matches_the_rubrics_target_score() -> None:
    config = takes_api.load_studio_config()

    assert takes_api.AMBER_MIN == 70.0
    assert takes_api.UNMARKED_MIN == config.target_score


def test_the_pb_tip_is_the_canonical_portuguese_tip() -> None:
    from app.ext.capt import taxonomy_map

    tip = taxonomy_map.pb_en()["vowel_collapse"]["tip_pt"]

    assert takes_api.pb_tip("vowel_collapse") == tip
    assert takes_api.pb_tip("no_such_taxonomy") is None


def test_a_broken_taxonomy_never_breaks_the_take(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.ext.capt import taxonomy_map

    def broken() -> Mapping[str, Any]:
        raise OSError("taxonomy file is missing")

    monkeypatch.setattr(taxonomy_map, "pb_en", broken)

    assert takes_api.pb_tip("vowel_collapse") is None


def test_align_words_pairs_tokens_with_the_assessed_words() -> None:
    assessed = [{"word": "the"}, {"word": "ship"}, {"word": "left"}]

    pairs = takes_api.align_words(["The", "ship", "left."], assessed)

    assert [pair and pair["word"] for pair in pairs] == ["the", "ship", "left"]


def test_align_words_resynchronises_after_an_inserted_word() -> None:
    assessed = [{"word": "the"}, {"word": "uh"}, {"word": "ship"}, {"word": "left"}]

    pairs = takes_api.align_words(["The", "ship", "left"], assessed)

    assert [pair and pair["word"] for pair in pairs] == ["the", "ship", "left"]


def test_align_words_leaves_an_omitted_token_unpaired() -> None:
    assessed = [{"word": "the"}, {"word": "left"}]

    pairs = takes_api.align_words(["The", "ship", "left"], assessed)

    assert [pair and pair["word"] for pair in pairs] == ["the", None, "left"]


def test_align_words_falls_back_to_the_positional_pairing() -> None:
    assessed = [{"word": "I"}, {"word": "am"}, {"word": "going"}]

    pairs = takes_api.align_words(["I'm", "gonna", "go"], assessed)

    assert pairs == assessed


def test_the_audit_marks_amber_and_red_words_with_ipa_and_tips() -> None:
    audit = takes_api.build_audit(default_evidence(), TARGET)

    marks = [item.mark for item in audit.words]
    assert marks == ["none", "red", "none"]
    ship = audit.words[1]
    assert ship.word == "ship"
    assert ship.score == 42.0
    assert ship.expected_ipa == "ʃɪp"
    assert ship.heard_ipa == "ʃip"
    assert ship.taxonomy == "vowel_collapse"
    assert ship.rule == "vowel_i_ih_merge"
    assert ship.pb_hint and "ship" in ship.pb_hint
    assert audit.deviations[0].taxonomy == "vowel_collapse"
    assert audit.deviations[0].pb_hint == ship.pb_hint
    assert audit.tips == [ship.pb_hint]


def test_the_audit_bands_a_seventy_and_a_seventy_nine_as_amber() -> None:
    payload = evidence(
        words=[word("the", 70.0), word("ship", 79.9), word("left", 80.0)],
        reference=TARGET,
    )

    audit = takes_api.build_audit(payload, TARGET)

    assert [item.mark for item in audit.words] == ["amber", "amber", "none"]


def test_the_audit_never_invents_a_score_for_an_unmatched_word() -> None:
    payload = evidence(words=[word("the", 100.0)], reference=TARGET)

    audit = takes_api.build_audit(payload, TARGET)

    assert audit.words[0].score == 100.0
    assert audit.words[1].score is None
    assert audit.words[1].mark == "none"
    assert audit.words[1].expected_ipa is None
    assert audit.words[1].heard_ipa is None


def test_the_audit_keeps_ipa_null_without_phonemes() -> None:
    payload = evidence(words=[word("the", 90.0), word("ship", 90.0), word("left", 90.0)])

    audit = takes_api.build_audit(payload, TARGET)

    assert all(item.expected_ipa is None for item in audit.words)
    assert all(item.heard_ipa is None for item in audit.words)


def test_the_audit_deduplicates_the_tips() -> None:
    payload = evidence(
        words=[word("the", 90.0), word("ship", 40.0), word("left", 40.0)],
        deviations=[
            deviation("vowel_collapse", "ship"),
            deviation("vowel_collapse", "left", expected_ipa="ɛ", heard_ipa="e"),
        ],
        reference=TARGET,
    )

    audit = takes_api.build_audit(payload, TARGET)

    assert len(audit.tips) == 1
    assert audit.words[1].pb_hint == audit.words[2].pb_hint


def test_the_audit_carries_the_overall_scores() -> None:
    audit = takes_api.build_audit(default_evidence(accuracy=72.5), TARGET)

    assert audit.sentence == TARGET
    assert audit.overall.accuracy_score == 72.5
    assert audit.overall.fluency_score == 88.0
    assert audit.overall.completeness_score == 100.0
    assert audit.overall.prosody_score == 81.0
    assert audit.overall.pron_score == 78.4


def test_the_audit_keeps_a_deviation_that_points_at_no_token() -> None:
    payload = evidence(
        words=[word("the", 90.0)],
        deviations=[deviation("stress_timing", "elsewhere", rule="even_syllable_timing")],
        reference=TARGET,
    )

    audit = takes_api.build_audit(payload, TARGET)

    assert [item.word for item in audit.deviations] == ["elsewhere"]
    assert audit.words[0].taxonomy is None


# --------------------------------------------------------------------------- #
# History
# --------------------------------------------------------------------------- #
def test_the_history_returns_the_newest_first_and_flags_the_best_take() -> None:
    card_id = uuid.uuid4()
    attempt = uuid.uuid4()
    first, second = uuid.uuid4(), uuid.uuid4()
    index = take_index(
        card_id,
        summary(first, attempt, score=61.0),
        summary(second, attempt, score=84.0),
        best=best_entry(second, 84.0),
    )

    history = takes_api.history_from_index(index)

    assert history.count == 2
    assert [row.take_id for row in history.takes] == [second, first]
    assert [row.is_best for row in history.takes] == [True, False]
    assert history.best_score == 84.0
    assert history.best_take_id == second


def test_the_history_skips_unreadable_summaries() -> None:
    card_id = uuid.uuid4()
    attempt = uuid.uuid4()
    valid = uuid.uuid4()
    index = take_index(
        card_id,
        {"take_id": "not-a-uuid", "score": 50.0},
        {"take_id": str(uuid.uuid4()), "score": "NaN", "created_at": "now"},
        summary(valid, attempt, score=75.0),
    )

    history = takes_api.history_from_index(index)

    assert [row.take_id for row in history.takes] == [valid]
    assert history.count == 3


def test_the_history_without_takes_is_empty() -> None:
    history = takes_api.history_from_index(take_index(uuid.uuid4()))

    assert history.takes == []
    assert history.count == 0
    assert history.best_score is None
    assert history.best_take_id is None


def test_the_history_is_capped_at_the_newest_rows() -> None:
    card_id = uuid.uuid4()
    attempt = uuid.uuid4()
    summaries = [
        summary(uuid.uuid4(), attempt, score=50.0 + index) for index in range(25)
    ]

    history = takes_api.history_from_index(take_index(card_id, *summaries))

    assert len(history.takes) == takes_api.MAX_HISTORY
    assert history.count == 25
    assert history.takes[0].take_id == uuid.UUID(summaries[-1]["take_id"])


# --------------------------------------------------------------------------- #
# Repetition loop and progression
# --------------------------------------------------------------------------- #
def test_a_fresh_attempt_starts_at_the_slowest_guide() -> None:
    config = takes_api.load_studio_config()

    progression = takes_api.progression_for(
        take_index(uuid.uuid4()), uuid.uuid4(), config=config
    )

    assert progression.reps == 0
    assert progression.next_speed == 0.75
    assert progression.fatigue is False
    assert progression.suggest_other_passage is False
    assert progression.can_take_more is True
    assert progression.target_reached is False
    assert progression.guide_speeds == [0.75, 1.0, 1.15]


@pytest.mark.parametrize(("score", "next_speed"), [(79.9, 0.75), (80.0, 1.0), (95.0, 1.0)])
def test_progression_promotes_from_075_to_10_at_the_target_score(
    score: float, next_speed: float
) -> None:
    config = takes_api.load_studio_config()
    attempt = uuid.uuid4()
    index = take_index(uuid.uuid4(), summary(uuid.uuid4(), attempt, score=score))

    progression = takes_api.progression_for(index, attempt, config=config)

    assert progression.next_speed == next_speed
    assert progression.target_reached is (score >= 80.0)


def test_progression_never_promotes_to_the_115_clip() -> None:
    config = takes_api.load_studio_config()
    attempt = uuid.uuid4()
    index = take_index(
        uuid.uuid4(), summary(uuid.uuid4(), attempt, score=100.0, speed=1.0)
    )

    progression = takes_api.progression_for(index, attempt, config=config, last_speed=1.0)

    assert progression.next_speed == 1.0
    assert 1.15 in progression.guide_speeds, "1.15x stays a manual choice"


def test_progression_stops_at_the_repetition_cap_with_a_fatigue_warning() -> None:
    config = takes_api.load_studio_config()
    card_id, attempt = uuid.uuid4(), uuid.uuid4()
    summaries = [summary(uuid.uuid4(), attempt, score=60.0) for _ in range(8)]
    index = take_index(card_id, *summaries)

    progression = takes_api.progression_for(index, attempt, config=config)

    assert progression.reps == 8 == progression.max_reps
    assert progression.fatigue is True
    assert progression.suggest_other_passage is True
    assert progression.can_take_more is False


def test_reaching_the_target_clears_the_fatigue_of_a_full_attempt() -> None:
    config = takes_api.load_studio_config()
    attempt = uuid.uuid4()
    summaries = [summary(uuid.uuid4(), attempt, score=60.0) for _ in range(7)]
    summaries.append(summary(uuid.uuid4(), attempt, score=88.0))
    index = take_index(uuid.uuid4(), *summaries)

    progression = takes_api.progression_for(index, attempt, config=config)

    assert progression.fatigue is False
    assert progression.target_reached is True
    assert progression.can_take_more is False


def test_progression_counts_only_the_takes_of_the_attempt() -> None:
    config = takes_api.load_studio_config()
    attempt = uuid.uuid4()
    index = take_index(
        uuid.uuid4(),
        summary(uuid.uuid4(), attempt, score=70.0),
        summary(uuid.uuid4(), uuid.uuid4(), score=70.0),
        summary(uuid.uuid4(), uuid.uuid4(), score=70.0),
    )

    progression = takes_api.progression_for(index, attempt, config=config)

    assert progression.reps == 1


def test_a_recent_attempt_is_reused_by_the_route() -> None:
    config = takes_api.load_studio_config()
    card_id, attempt = uuid.uuid4(), uuid.uuid4()
    index = take_index(
        card_id,
        summary(uuid.uuid4(), attempt, score=70.0, created_at=utcnow()),
    )

    resolved = takes_api.resolve_attempt(index, config=config, now=utcnow())

    assert resolved == attempt


def test_a_stale_attempt_starts_a_new_studio_session() -> None:
    config = takes_api.load_studio_config()
    card_id, attempt = uuid.uuid4(), uuid.uuid4()
    stale = utcnow() - timedelta(minutes=config.session_minutes + 1)
    index = take_index(card_id, summary(uuid.uuid4(), attempt, score=70.0, created_at=stale))

    resolved = takes_api.resolve_attempt(index, config=config, now=utcnow())

    assert resolved != attempt


def test_an_explicit_attempt_is_honoured() -> None:
    config = takes_api.load_studio_config()
    requested = uuid.uuid4()

    resolved = takes_api.resolve_attempt(
        take_index(uuid.uuid4()), config=config, now=utcnow(), requested=requested
    )

    assert resolved == requested


def test_attempt_takes_filters_the_index() -> None:
    attempt = uuid.uuid4()
    wanted = summary(uuid.uuid4(), attempt)
    index = take_index(
        uuid.uuid4(), wanted, summary(uuid.uuid4(), uuid.uuid4()), wanted
    )

    assert takes_api.attempt_takes(index, attempt) == [wanted, wanted]


# --------------------------------------------------------------------------- #
# Guide audio and variants
# --------------------------------------------------------------------------- #
async def test_the_studio_offers_the_target_and_three_registers_with_clips(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    card = await make_card(session)
    await session.commit()
    for register in ("target", "casual", "native", "formal"):
        for speed in (0.75, 1.0, 1.15):
            await store.put(
                card_audio_key(str(card.id), register, speed),
                b"clip",
                cache_key=f"{register}-{speed}",
                content_type="audio/mpeg",
            )

    response = await get_studio(build_app(), card.id)

    assert response.status_code == 200, response.text
    payload = response.json()
    assert [variant["register"] for variant in payload["variants"]] == [
        "target",
        "casual",
        "native",
        "formal",
    ]
    casual = payload["variants"][1]
    assert casual["text"] == REG_CASUAL
    assert [item["speed"] for item in casual["audio"]] == [0.75, 1.0, 1.15]
    assert casual["audio"][0]["url"].startswith("memory://ep-takes/cards/")
    assert payload["card"]["target_sentence"] == TARGET
    assert payload["card"]["target_ipa"] == IPA
    assert payload["card"]["pb_trap_tip"] == TRAP
    assert payload["latest"] is None
    assert payload["history"]["count"] == 0


async def test_only_the_guide_clips_that_exist_are_offered(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    card = await make_card(session)
    await session.commit()
    await store.put(
        card_audio_key(str(card.id), "target", 0.75),
        b"clip",
        cache_key="slow",
        content_type="audio/mpeg",
    )
    await store.put(
        card_audio_key(str(card.id), "target", 1.0),
        b"clip",
        cache_key="native",
        content_type="audio/mpeg",
    )

    response = await get_studio(build_app(), card.id)

    assert response.status_code == 200, response.text
    target = response.json()["variants"][0]
    assert [item["speed"] for item in target["audio"]] == [0.75, 1.0]


async def test_a_register_without_text_is_not_offered(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    card = await make_card(session, register_casual=None, register_formal=None)
    await session.commit()

    response = await get_studio(build_app(), card.id)

    assert response.status_code == 200, response.text
    registers = [variant["register"] for variant in response.json()["variants"]]
    assert registers == ["target", "native"]


async def test_a_clip_that_cannot_be_signed_is_left_out(
    patched_scope: None, session
) -> None:
    class UnsignedStore(MemoryTTSStore):
        async def signed_url(self, key: str, *, ttl_s: int | None = None) -> str:
            raise TTSStorageError(f"cannot sign {key}")

    store = UnsignedStore(bucket="ep-takes")
    takes_api.set_audio_store(store)
    card = await make_card(session)
    await session.commit()
    await store.put(
        card_audio_key(str(card.id), "target", 1.0),
        b"clip",
        cache_key="native",
        content_type="audio/mpeg",
    )

    response = await get_studio(build_app(), card.id)

    assert response.status_code == 200, response.text
    assert response.json()["variants"][0]["audio"] == []


async def test_a_corrupt_take_index_resets_to_empty(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    card = await make_card(session)
    await session.commit()
    await store.put(
        takes_api.take_index_key(card.id),
        b"{not json",
        cache_key="corrupt",
        content_type="application/json",
    )

    response = await get_studio(build_app(), card.id)

    assert response.status_code == 200, response.text
    assert response.json()["history"]["count"] == 0


# --------------------------------------------------------------------------- #
# POST /takes — the happy path
# --------------------------------------------------------------------------- #
async def test_a_take_is_scored_stored_and_audited(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    assessor = FakeAssessor()
    takes_api.set_assessor(assessor)
    card = await make_card(session)
    await session.commit()

    response = await post_take(build_app(), card.id)

    assert response.status_code == 200, response.text
    payload = response.json()
    take = payload["take"]
    assert take["card_id"] == str(card.id)
    assert take["score"] == 72.0
    assert take["register"] == "target"
    assert take["guide_speed"] == 0.75, "the fresh attempt starts at the slowest clip"
    assert take["latency_ms"] == 850
    assert take["requests"] == 2
    assert take["is_best"] is True
    assert take["best_score"] == 72.0
    assert take["target_reached"] is False
    assert take["audio_url"].startswith("memory://ep-takes/takes/")
    assert [item["mark"] for item in take["audit"]["words"]] == ["none", "red", "none"]
    assert payload["evidence"]["mode"] == "scripted"
    assert payload["evidence"]["overall"]["accuracy_score"] == 72.0
    assert payload["idempotent_replay"] is False
    assert payload["history"]["count"] == 1
    assert payload["progression"]["reps"] == 1
    assert payload["progression"]["next_speed"] == 0.75
    assert assessor.calls and assessor.calls[0][1] == TARGET

    audio_key = takes_api.take_audio_key(card.id, take["take_id"])
    assert audio_key in store.objects
    assert store.metadata[audio_key]["ep-kind"] == "take"
    assert store.metadata[audio_key]["ep-source"] == "studio"
    assert store.metadata[audio_key]["ep-card"] == str(card.id)
    assert store.metadata[audio_key]["ep-register"] == "target"
    record_key = takes_api.take_record_key(card.id, take["take_id"])
    record = json.loads(store.objects[record_key])
    assert record["evidence"]["mode"] == "scripted"
    assert record["score"] == 72.0
    assert record["user_id"] == USER
    assert record["reference_text"] == TARGET
    assert takes_api.take_index_key(card.id) in store.objects


async def test_the_stored_take_can_be_reopened_by_the_studio(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    takes_api.set_assessor(FakeAssessor())
    card = await make_card(session)
    await session.commit()
    created = (await post_take(build_app(), card.id)).json()["take"]

    response = await get_studio(build_app(), card.id)

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["latest"]["take_id"] == created["take_id"]
    assert payload["latest"]["score"] == 72.0
    assert payload["latest"]["audio_url"] == created["audio_url"]
    assert payload["history"]["best_take_id"] == created["take_id"]
    assert [item["mark"] for item in payload["latest"]["audit"]["words"]] == [
        "none",
        "red",
        "none",
    ]


async def test_the_register_sentence_is_the_reference_of_the_take(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    assessor = FakeAssessor()
    takes_api.set_assessor(assessor)
    card = await make_card(session)
    await session.commit()

    response = await post_take(build_app(), card.id, register="casual")

    assert response.status_code == 200, response.text
    assert assessor.calls[0][1] == REG_CASUAL
    assert response.json()["take"]["register"] == "casual"


async def test_a_register_without_text_falls_back_to_the_target_sentence(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    assessor = FakeAssessor()
    takes_api.set_assessor(assessor)
    card = await make_card(session, register_casual=None)
    await session.commit()

    response = await post_take(build_app(), card.id, register="casual")

    assert response.status_code == 200, response.text
    assert assessor.calls[0][1] == TARGET
    assert response.json()["take"]["register"] == "target"


async def test_the_guide_speed_comes_from_the_take(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    takes_api.set_assessor(FakeAssessor())
    card = await make_card(session)
    await session.commit()

    response = await post_take(build_app(), card.id, guide_speed=1.0)

    assert response.status_code == 200, response.text
    assert response.json()["take"]["guide_speed"] == 1.0


async def test_the_rubric_target_promotes_the_next_guide_speed(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    takes_api.set_assessor(
        FakeAssessor(evidence_payload=default_evidence(accuracy=86.0))
    )
    card = await make_card(session)
    await session.commit()

    response = await post_take(build_app(), card.id)

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["take"]["target_reached"] is True
    assert payload["progression"]["target_reached"] is True
    assert payload["progression"]["next_speed"] == 1.0


async def test_an_idempotent_replay_does_not_pay_twice(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    assessor = FakeAssessor()
    takes_api.set_assessor(assessor)
    card = await make_card(session)
    await session.commit()

    first = await post_take(
        build_app(), card.id, headers={"Idempotency-Key": "studio-1"}
    )
    second = await post_take(
        build_app(), card.id, headers={"Idempotency-Key": "studio-1"}
    )

    assert first.status_code == second.status_code == 200
    assert len(assessor.calls) == 1, "the retry returned the stored take"
    assert second.json()["idempotent_replay"] is True
    assert second.json()["take"]["take_id"] == first.json()["take"]["take_id"]
    assert first.json()["idempotent_replay"] is False
    assert len(store.puts) == 3, "one audio, one record, one index"


async def test_an_idempotency_key_is_bounded(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    takes_api.set_assessor(FakeAssessor())
    card = await make_card(session)
    await session.commit()

    response = await post_take(
        build_app(), card.id, headers={"Idempotency-Key": "x" * 201}
    )

    assert response.status_code == 422, response.text


async def test_the_ninth_take_of_the_same_passage_is_refused(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    assessor = FakeAssessor()
    takes_api.set_assessor(assessor)
    card = await make_card(session)
    await session.commit()
    attempt = uuid.uuid4()
    await takes_api.write_index(
        card.id,
        take_index(
            card.id,
            *[summary(uuid.uuid4(), attempt, score=60.0) for _ in range(8)],
        ),
        store=store,
    )

    response = await post_take(build_app(), card.id, attempt_id=attempt)

    assert response.status_code == 409, response.text
    assert "take limit" in response.json()["detail"]
    assert assessor.calls == []


async def test_the_eighth_take_warns_about_fatigue(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    takes_api.set_assessor(FakeAssessor())
    card = await make_card(session)
    await session.commit()
    attempt = uuid.uuid4()
    await takes_api.write_index(
        card.id,
        take_index(
            card.id,
            *[summary(uuid.uuid4(), attempt, score=60.0) for _ in range(7)],
        ),
        store=store,
    )

    response = await post_take(build_app(), card.id, attempt_id=attempt)

    assert response.status_code == 200, response.text
    progression = response.json()["progression"]
    assert progression["reps"] == 8
    assert progression["fatigue"] is True
    assert progression["suggest_other_passage"] is True
    assert progression["can_take_more"] is False


async def test_a_stale_session_lifts_the_repetition_cap(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    takes_api.set_assessor(FakeAssessor())
    card = await make_card(session)
    await session.commit()
    stale = utcnow() - timedelta(minutes=30)
    old_attempt = uuid.uuid4()
    await takes_api.write_index(
        card.id,
        take_index(
            card.id,
            *[
                summary(uuid.uuid4(), old_attempt, score=60.0, created_at=stale)
                for _ in range(8)
            ],
        ),
        store=store,
    )

    response = await post_take(build_app(), card.id)

    assert response.status_code == 200, response.text
    assert response.json()["progression"]["reps"] == 1


# --------------------------------------------------------------------------- #
# POST /takes — the error contract
# --------------------------------------------------------------------------- #
async def test_an_unknown_card_is_a_404(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    response = await post_take(build_app(), uuid.uuid4())

    assert response.status_code == 404


async def test_another_users_card_is_a_404(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    card = await make_card(session, user_id=OTHER_USER)
    await session.commit()

    response = await post_take(build_app(), card.id)

    assert response.status_code == 404


async def test_an_archived_card_cannot_be_rehearsed(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    card = await make_card(session, status="archived")
    await session.commit()

    response = await post_take(build_app(), card.id)

    assert response.status_code == 409
    assert "archived" in response.json()["detail"]


async def test_an_unknown_register_is_a_422(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    card = await make_card(session)
    await session.commit()

    response = await post_take(build_app(), card.id, register="shouty")

    assert response.status_code == 422


async def test_a_non_canonical_guide_speed_is_a_422(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    card = await make_card(session)
    await session.commit()

    response = await post_take(build_app(), card.id, guide_speed=1.2)

    assert response.status_code == 422


async def test_an_empty_recording_is_a_422(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    card = await make_card(session)
    await session.commit()

    response = await post_take(build_app(), card.id, audio=("take.wav", b"", "audio/wav"))

    assert response.status_code == 422


async def test_a_non_canonical_recording_is_a_422(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    card = await make_card(session)
    await session.commit()

    response = await post_take(build_app(), card.id, audio=("take.wav", b"not a wav", "audio/wav"))

    assert response.status_code == 422


async def test_an_oversized_recording_is_a_413(
    patched_scope: None,
    session,
    store: MemoryTTSStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    card = await make_card(session)
    await session.commit()
    monkeypatch.setattr(takes_api, "MAX_AUDIO_BYTES", 1000)

    response = await post_take(build_app(), card.id)

    assert response.status_code == 413


async def test_a_take_longer_than_the_passage_cap_is_a_422(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    card = await make_card(session)
    await session.commit()

    response = await post_take(
        build_app(), card.id, audio=("take.wav", _wav(91_000), "audio/wav")
    )

    assert response.status_code == 422
    assert "shadowing protocol" in response.json()["detail"]


async def test_a_provider_failure_answers_502(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    takes_api.set_assessor(FakeAssessor(error=CaptProviderError("azure is down")))
    card = await make_card(session)
    await session.commit()

    response = await post_take(build_app(), card.id)

    assert response.status_code == 502, response.text
    assert store.puts == [], "nothing is persisted when the assessment fails"


async def test_a_budget_refusal_answers_503(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    takes_api.set_assessor(FakeAssessor(error=CaptBudgetError("free hours spent")))
    card = await make_card(session)
    await session.commit()

    response = await post_take(build_app(), card.id)

    assert response.status_code == 503, response.text


async def test_a_silent_take_answers_422(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    takes_api.set_assessor(FakeAssessor(error=CaptNoSpeechError("no speech in the take")))
    card = await make_card(session)
    await session.commit()

    response = await post_take(build_app(), card.id)

    assert response.status_code == 422, response.text


async def test_a_storage_failure_answers_502(
    patched_scope: None, session
) -> None:
    class FailingStore(MemoryTTSStore):
        async def put(
            self,
            key: str,
            data: bytes,
            *,
            cache_key: str,
            content_type: str,
            metadata: Mapping[str, str] | None = None,
        ) -> None:
            raise TTSStorageError("minio is down")

    takes_api.set_audio_store(FailingStore(bucket="ep-takes"))
    takes_api.set_assessor(FakeAssessor())
    card = await make_card(session)
    await session.commit()

    response = await post_take(build_app(), card.id)

    assert response.status_code == 502, response.text


async def test_a_broken_configuration_answers_500(
    patched_scope: None,
    session,
    store: MemoryTTSStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    card = await make_card(session)
    await session.commit()

    def broken() -> Any:
        raise takes_api.TakeConfigError("target_score is missing")

    monkeypatch.setattr(takes_api, "load_studio_config", broken)

    assert (await post_take(build_app(), card.id)).status_code == 500
    assert (await get_studio(build_app(), card.id)).status_code == 500


async def test_the_studio_routes_require_the_upstream_jwt() -> None:
    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("takes",)))
    card_id = uuid.uuid4()

    async with client(application) as http:
        studio = await http.get(f"/api/ext/takes/{card_id}")
        history = await http.get(f"/api/ext/takes/{card_id}/history")
        take = await http.post(
            "/api/ext/takes",
            data={"card_id": str(card_id)},
            files={"audio": TAKE_AUDIO},
        )
        seam = await http.get(
            f"/api/ext/takes/{card_id}", headers={"Authorization": "Bearer token"}
        )

    assert studio.status_code == 401
    assert history.status_code == 401
    assert take.status_code == 401
    assert seam.status_code == 401, "an unverifiable JWT is a 401"


async def test_a_capt_client_without_a_key_answers_503(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    card = await make_card(session)
    await session.commit()

    response = await post_take(build_app(), card.id)

    assert response.status_code == 503, response.text


# --------------------------------------------------------------------------- #
# GET /takes/{card_id}/history
# --------------------------------------------------------------------------- #
async def test_the_history_route_returns_the_best_score(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    takes_api.set_assessor(FakeAssessor(evidence_payload=default_evidence(accuracy=61.0)))
    card = await make_card(session)
    await session.commit()
    first = (await post_take(build_app(), card.id)).json()["take"]
    takes_api.set_assessor(FakeAssessor(evidence_payload=default_evidence(accuracy=84.0)))
    second = (await post_take(build_app(), card.id)).json()["take"]

    response = await get_history(build_app(), card.id)

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["count"] == 2
    assert payload["best_score"] == 84.0
    assert payload["best_take_id"] == second["take_id"]
    assert [row["take_id"] for row in payload["takes"]] == [
        second["take_id"],
        first["take_id"],
    ]
    assert [row["is_best"] for row in payload["takes"]] == [True, False]


async def test_the_best_take_survives_a_worse_retake(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    card = await make_card(session)
    await session.commit()
    takes_api.set_assessor(FakeAssessor(evidence_payload=default_evidence(accuracy=91.0)))
    best = (await post_take(build_app(), card.id)).json()["take"]
    takes_api.set_assessor(FakeAssessor(evidence_payload=default_evidence(accuracy=45.0)))
    worse = (await post_take(build_app(), card.id)).json()["take"]

    payload = (await get_history(build_app(), card.id)).json()

    assert payload["best_score"] == 91.0
    assert payload["best_take_id"] == best["take_id"]
    assert worse["is_best"] is False
    assert worse["best_score"] == 91.0


async def test_the_history_route_of_an_unknown_card_is_a_404(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    response = await get_history(build_app(), uuid.uuid4())

    assert response.status_code == 404


# --------------------------------------------------------------------------- #
# The synchronous take path (T5.1) under the 2 s p50 SLA
# --------------------------------------------------------------------------- #
class SlowFakeClient(FakeAzureClient):
    """The T5.1 fake transport with a scripted 400 ms provider latency per request."""

    def __init__(self, *, latency_s: float = 0.4) -> None:
        super().__init__()
        self.latency_s = latency_s

    async def _request(self, request: Any) -> Mapping[str, Any]:
        await asyncio.sleep(self.latency_s)
        return await super()._request(request)


async def test_a_take_is_re_evaluated_synchronously_below_the_sla(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    takes_api.set_capt_client(SlowFakeClient())
    card = await make_card(session, target_sentence="The ship left")
    await session.commit()

    response = await post_take(build_app(), card.id)

    assert response.status_code == 200, response.text
    payload = response.json()
    take = payload["take"]
    assert take["requests"] == 2, "one request per locale pass, no polling"
    assert take["latency_ms"] < 2000, "the synchronous take answers under 2 s p50"
    assert take["latency_ms"] >= 350, "the wall time of the fake transport is measured"
    evidence_payload = payload["evidence"]
    assert evidence_payload["engine"] == "azure"
    assert evidence_payload["mode"] == "scripted"
    assert evidence_payload["reference_text"] == "The ship left"
    assert normalize.validate_evidence(evidence_payload) == evidence_payload
    ship = take["audit"]["words"][1]
    assert ship["word"] == "ship"
    assert ship["mark"] == "red"
    assert ship["taxonomy"] == "vowel_collapse"
    assert "ɪ" in ship["expected_ipa"]
    assert "i" in ship["heard_ipa"]
    assert ship["pb_hint"]
    assert store.objects[takes_api.take_audio_key(card.id, take["take_id"])]
    assert (await get_studio(build_app(), card.id)).json()["latest"]["score"] == 72.5


async def test_the_synchronous_take_bills_one_usage_row_per_request(
    patched_scope: None, session, store: MemoryTTSStore
) -> None:
    takes_api.set_capt_client(SlowFakeClient(latency_s=0.0))
    card = await make_card(session, target_sentence="The ship left")
    await session.commit()

    response = await post_take(build_app(), card.id)

    assert response.status_code == 200, response.text
    rows = list(
        (await session.execute(select(ProviderUsage))).scalars().all()
    )
    capt_rows = [row for row in rows if row.profile == "capt_primary"]
    assert len(capt_rows) == 2
    assert all(float(row.qty) > 0 for row in capt_rows)


# --------------------------------------------------------------------------- #
# Seams
# --------------------------------------------------------------------------- #
def test_the_studio_router_is_mounted_in_the_extension() -> None:
    from app.ext.api import PUBLIC_MODULES

    assert "takes" in PUBLIC_MODULES
    paths = {
        (route.path, tuple(sorted(route.methods or ())))
        for route in takes_api.router.routes
    }
    assert ("/takes", ("POST",)) in paths
    assert ("/takes/{card_id}", ("GET",)) in paths
    assert ("/takes/{card_id}/history", ("GET",)) in paths

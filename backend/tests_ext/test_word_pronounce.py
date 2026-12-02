"""Tests of the optional pronunciation step (ROADMAP §4.5 step 3, §7 T6.5).

Every test is offline: the pronunciation engine is a fake registered/injected
through the module seam, the audio store is :class:`~app.ext.tts.cache.
MemoryTTSStore` (no MinIO, no network) and the database is the SQLite ``ep`` of
the suite conftest.  What this file proves, in the order of the acceptance
criteria of §7 T6.5:

* the flag ``word_game.pronunciation.enabled`` comes from ``config/flags.yaml``
  with the documented in-code fallbacks, and turning it off removes the step
  without touching the two playable steps, the queue or the FSRS grade;
* when on, the step is the scripted CAPT of T5.1 with ``ReferenceText`` = the
  word, phoneme granularity/IPA, and returns expected vs heard IPA plus the
  PB→EN hint of the taxonomy;
* the score is indicative: ``affects_rating`` is read from the canonical block
  but code-gated off (ADR-012) until the golden set measures the per-word
  precision at ``min_word_precision_to_affect``;
* the engine is pluggable by config (today ``capt_primary``);
* the attempt is persisted in ``ep.word_game_answers`` with step ``pronounce``
  (``audio_s3_uri``, ``capt_json``, T4.6 ``is_correct``/``rt_ms`` semantics) and
  a recurrent error proposes one ``minimal_pairs``/``shadowing`` activity;
* the HTTP route ``POST /api/ext/word-game/pronounce`` (multipart, auth,
  idempotency, error contract) and the per-word precision evaluator of §R4.7
  (offline dry-run, honest "not measured").
"""

from __future__ import annotations

import io
import json
import uuid
import wave
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
import yaml
from sqlalchemy import select

from app.ext.capt.azure import MODE_SCRIPTED, CaptTimeoutError
from app.ext.capt.sync_takes import TakeAssessment
from app.ext.db.models import Activity, Word, WordDistractor, WordGameAnswer
from app.ext.tts.cache import MemoryTTSStore
from app.ext.verbatim.storage import set_audio_store
from app.ext.words import audio as word_audio
from app.ext.words import game, pronounce, ranking, selection
from app.ext.words.distractors import Candidate
from app.ext.words.selection import QueueKind
from eval import eval_word_pron

USER = 7
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _wav(milliseconds: int = 600, *, sample_rate: int = 16_000) -> bytes:
    """A valid ADR-006 WAV (PCM16, 16 kHz, mono)."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(sample_rate)
        writer.writeframes(b"\x10\x00" * int(sample_rate * milliseconds / 1000))
    return buffer.getvalue()


def _phoneme(symbol: str, score: float = 95.0, heard: str | None = None) -> dict[str, Any]:
    return {
        "phoneme": symbol,
        "score": score,
        "expected": True,
        "heard": heard,
    }


def _word_report(
    term: str = "ship",
    *,
    accuracy: float = 92.0,
    phonemes: list[dict[str, Any]] | None = None,
    error_type: str = "none",
) -> dict[str, Any]:
    return {
        "word": term,
        "accuracy_score": accuracy,
        "error_type": error_type,
        "offset_ms": 0,
        "duration_ms": 400,
        "phonemes": phonemes if phonemes is not None else [_phoneme(term)],
    }


def _deviation(
    taxonomy: str = "vowel_collapse",
    *,
    word: str = "ship",
    expected: str = "ɪ",
    heard: str = "i",
    score: float = 40.0,
    rule: str = "vowel_i_ih_merge",
) -> dict[str, Any]:
    return {
        "taxonomy": taxonomy,
        "word": word,
        "expected_ipa": expected,
        "heard_ipa": heard,
        "score": score,
        "rule": rule,
    }


def _evidence(
    *,
    reports: list[dict[str, Any]] | None = None,
    deviations: list[dict[str, Any]] | None = None,
    accuracy: float | None = 92.0,
) -> dict[str, Any]:
    if reports is None:
        reports = [_word_report(accuracy=92.0 if accuracy is None else accuracy)]
    payload: dict[str, Any] = {
        "engine": "azure",
        "utterance_id": str(uuid.uuid4()),
        "mode": "scripted",
        "reference_text": "ship",
        "audio_duration_ms": 600,
        "words": reports,
        "deviations": deviations if deviations is not None else [],
    }
    if accuracy is not None:
        payload["overall"] = {"accuracy_score": accuracy}
    return payload


class FakeEngine:
    """A pronunciation engine that answers with a fixed evidence document."""

    def __init__(
        self,
        evidence: dict[str, Any] | None = None,
        *,
        name: str = "capt_primary",
        error: BaseException | None = None,
        latency_ms: int = 25,
        requests: int = 1,
    ) -> None:
        self.name = name
        self.evidence = evidence if evidence is not None else _evidence()
        self.error = error
        self.latency_ms = latency_ms
        self.requests = requests
        self.calls: list[dict[str, Any]] = []

    async def assess(
        self,
        audio: bytes,
        *,
        reference_text: str,
        language: str | None = None,
        session: Any = None,
        utterance_id: Any = None,
    ) -> pronounce.EngineAssessment:
        self.calls.append(
            {
                "audio": audio,
                "reference_text": reference_text,
                "language": language,
                "session": session,
                "utterance_id": utterance_id,
            }
        )
        if self.error is not None:
            raise self.error
        return pronounce.EngineAssessment(
            evidence=self.evidence,
            engine=self.name,
            latency_ms=self.latency_ms,
            requests=self.requests,
        )


async def _word(
    session: Any,
    term: str = "ship",
    *,
    user_id: int = USER,
    ipa: str | None = "/ʃɪp/",
    translation: str | None = "navio",
) -> Word:
    word = Word(
        user_id=user_id,
        term=term,
        term_norm=term.casefold(),
        pos="noun",
        ipa=ipa,
        translation_main=translation,
        translations_accepted=[],
        homophones=[],
        example_en="The ship left the harbour.",
        example_pt="O navio deixou o porto.",
        status="ready",
        source="manual",
        audio_json=None,
        created_at=NOW - timedelta(days=1),
    )
    session.add(word)
    await session.flush()
    return word


async def _game_session(session: Any, user_id: int = USER):
    return await game.start_session(session, user_id, "endless", now=NOW)


async def _answer_row(
    session: Any,
    session_row: Any,
    word: Word,
    *,
    step: str = "listen",
    rt_ms: int | None = 1000,
    correct: bool = True,
) -> WordGameAnswer:
    row = WordGameAnswer(
        session_id=session_row.id,
        word_id=word.id,
        step=step,
        options_json={
            "step": step,
            "options": ["a", "b", "c", "d"],
            "correct_index": 0,
            "seed": 1,
            "correct_option": word.term,
        },
        chosen=word.term,
        is_correct=correct,
        rt_ms=rt_ms,
        replays=0,
        answered_at=NOW,
    )
    session.add(row)
    await session.flush()
    return row


def _clips(count: int = 4) -> tuple[word_audio.AudioChoice, ...]:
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


def _candidates(prefix: str, count: int = 8) -> tuple[Candidate, ...]:
    return tuple(Candidate(f"{prefix}{index}", "user_bank", 0.5) for index in range(count))


def user_rows(rows: Any, step: str) -> int:
    return sum(1 for row in rows if row.step == step)


async def _seed_playable(session: Any, term: str = "ship", translation: str = "navio") -> Word:
    """A word with audio and validated pools, so the two playable steps work."""
    word = Word(
        user_id=USER,
        term=term,
        term_norm=term.casefold(),
        pos="noun",
        ipa="/ʃɪp/",
        translation_main=translation,
        translations_accepted=[],
        homophones=[],
        example_en="The ship left the harbour.",
        example_pt="O navio deixou o porto.",
        status="ready",
        source="manual",
        audio_json=[choice.as_dict() for choice in _clips()],
        created_at=NOW - timedelta(days=1),
    )
    session.add(word)
    await session.flush()
    for step, prefix in (("listen", f"{term}-l"), ("translate", f"{translation}-t")):
        for candidate in _candidates(prefix):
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


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #
@pytest.fixture
def store() -> MemoryTTSStore:
    """The process-wide audio store becomes an in-memory bucket (no MinIO)."""
    backend = MemoryTTSStore(bucket="ep-test")
    set_audio_store(backend)
    yield backend
    set_audio_store(None)


def _engine_config(**overrides: Any) -> pronounce.PronounceConfig:
    values: dict[str, Any] = {"enabled": True, "engine": "capt_primary"}
    values.update(overrides)
    return pronounce.PronounceConfig(**values)


async def _prepare_played_step(session: Any) -> tuple[Any, Word]:
    word = await _word(session)
    session_row = await _game_session(session)
    await _answer_row(session, session_row, word)
    return session_row, word


# --------------------------------------------------------------------------- #
# Canonical configuration (§3.6)
# --------------------------------------------------------------------------- #
def test_the_canonical_pronunciation_block_is_read() -> None:
    config = pronounce.load_config()
    assert config.enabled is False
    assert config.affects_rating is False
    assert config.min_word_precision_to_affect == 0.80
    assert config.engine == "capt_primary"
    assert config.language is None


def test_the_canonical_flag_is_off_in_the_game_config() -> None:
    game_config = selection.load_config()
    assert game_config.pronunciation_enabled is False
    assert game_config.pronunciation_affects_rating is False


@pytest.mark.parametrize("flags", [{}, {"word_game": {}}, {"word_game": {"other": 1}}])
def test_an_older_generated_file_falls_back_to_the_documented_defaults(
    flags: dict[str, Any],
) -> None:
    config = pronounce.load_config(flags)
    assert config == pronounce.PronounceConfig()


def test_the_engine_and_language_come_from_the_block() -> None:
    config = pronounce.load_config(
        {
            "word_game": {
                "pronunciation": {
                    "enabled": True,
                    "affects_rating": True,
                    "min_word_precision_to_affect": 0.9,
                    "engine": " future-capt ",
                    "language": "en-GB",
                }
            }
        }
    )
    assert config.enabled is True
    assert config.affects_rating is True
    assert config.min_word_precision_to_affect == 0.9
    assert config.engine == "future-capt"
    assert config.language == "en-GB"


@pytest.mark.parametrize(
    ("block", "message"),
    [
        ({"word_game": {"pronunciation": "on"}}, "must be a mapping"),
        ({"word_game": {"pronunciation": {"enabled": "yes"}}}, "must be a boolean"),
        ({"word_game": {"pronunciation": {"affects_rating": 1}}}, "must be a boolean"),
        (
            {"word_game": {"pronunciation": {"min_word_precision_to_affect": 1.5}}},
            r"must be in \[0, 1\]",
        ),
        (
            {"word_game": {"pronunciation": {"min_word_precision_to_affect": True}}},
            "must be a number",
        ),
        ({"word_game": {"pronunciation": {"engine": "   "}}}, "profile name"),
    ],
)
def test_a_malformed_block_fails_loudly(block: dict[str, Any], message: str) -> None:
    with pytest.raises(pronounce.PronounceConfigError, match=message):
        pronounce.load_config(block)


def test_a_broken_flags_document_is_not_a_mapping() -> None:
    with pytest.raises(pronounce.PronounceConfigError, match="mapping"):
        pronounce.load_config(cast(Any, ["word_game"]))


# --------------------------------------------------------------------------- #
# Pluggable engine
# --------------------------------------------------------------------------- #
def test_the_capt_primary_engine_is_registered() -> None:
    assert pronounce.registered_engines() == ("capt_primary",)
    assert pronounce.engine_for(pronounce.load_config()).name == "capt_primary"


def test_an_unknown_engine_is_rejected() -> None:
    with pytest.raises(pronounce.PronounceEngineError, match="known engines"):
        pronounce.engine_for(pronounce.PronounceConfig(engine="does-not-exist"))


def test_registering_a_duplicate_engine_needs_replace() -> None:
    engine = FakeEngine(name="future-capt")
    try:
        pronounce.register_engine(engine)
        assert pronounce.engine_for(pronounce.PronounceConfig(engine="future-capt")) is engine
        with pytest.raises(pronounce.PronounceEngineError, match="already registered"):
            pronounce.register_engine(FakeEngine(name="future-capt"))
        replacement = FakeEngine(name="future-capt")
        pronounce.register_engine(replacement, replace=True)
        assert pronounce.engine_for(pronounce.PronounceConfig(engine="future-capt")) is replacement
    finally:
        pronounce.unregister_engine("future-capt")


def test_an_engine_needs_a_name() -> None:
    class Nameless:
        async def assess(self, audio: bytes, **kwargs: Any) -> Any:  # pragma: no cover
            raise AssertionError

    with pytest.raises(pronounce.PronounceEngineError, match="name"):
        pronounce.register_engine(cast(Any, Nameless()))


async def test_the_capt_primary_engine_sends_the_scripted_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def fake_evaluate_take(audio: bytes, **kwargs: Any) -> TakeAssessment:
        captured["audio"] = audio
        captured.update(kwargs)
        return TakeAssessment(
            evidence=_evidence(),
            assessment=cast(Any, SimpleNamespace(latency_ms=12)),
            latency_ms=12,
            requests=2,
        )

    closed: list[bool] = []

    async def fake_close() -> None:
        closed.append(True)

    monkeypatch.setattr(pronounce, "evaluate_take", fake_evaluate_take)
    engine = pronounce.CaptPrimaryEngine(lambda: cast(Any, SimpleNamespace(aclose=fake_close)))
    result = await engine.assess(
        _wav(), reference_text="ship", language="en-GB", utterance_id="digest"
    )
    assert captured["reference_text"] == "ship"
    assert captured["mode"] == MODE_SCRIPTED
    assert captured["language"] == "en-GB"
    assert captured["utterance_id"] == "digest"
    assert captured["record"] is True
    assert result.engine == "capt_primary"
    assert result.latency_ms == 12
    assert result.requests == 2
    assert closed == [True]


# --------------------------------------------------------------------------- #
# Result: expected vs heard IPA, verdict, PB hints
# --------------------------------------------------------------------------- #
def test_expected_and_heard_ipa_come_from_the_word_report() -> None:
    evidence = _evidence(
        reports=[
            _word_report(
                accuracy=82.0,
                phonemes=[
                    _phoneme("ʃ"),
                    _phoneme("ɪ", score=40.0, heard="i"),
                    _phoneme("p"),
                ]
            )
        ],
        accuracy=82.0,
    )
    word = SimpleNamespace(term="ship", ipa="/ʃɪp/")
    result = pronounce.build_result(evidence, cast(Any, word), config=_engine_config())
    assert result.expected_ipa == "ʃɪp"
    assert result.heard_ipa == "".join(["ʃ", "i", "p"])
    assert result.accuracy_score == 82.0
    assert result.is_correct is True
    assert result.verdict == "clear"


def test_the_word_bank_ipa_is_the_fallback_expectation() -> None:
    result = pronounce.build_result(
        _evidence(reports=[], accuracy=70.0),
        cast(Any, SimpleNamespace(term="ship", ipa="/ʃɪp/")),
        config=_engine_config(),
    )
    assert result.expected_ipa == "/ʃɪp/"
    assert result.heard_ipa is None
    assert result.accuracy_score == 70.0


@pytest.mark.parametrize(
    ("accuracy", "expected_correct", "expected_verdict"),
    [(59.9, False, "attention"), (60.0, True, "clear"), (92.0, True, "clear")],
)
def test_the_mispronunciation_boundary_decides_the_verdict(
    accuracy: float, expected_correct: bool, expected_verdict: str
) -> None:
    result = pronounce.build_result(
        _evidence(accuracy=accuracy),
        cast(Any, SimpleNamespace(term="ship", ipa=None)),
        config=_engine_config(),
    )
    assert result.is_correct is expected_correct
    assert result.verdict == expected_verdict


def test_a_payload_without_accuracy_is_unmeasured() -> None:
    result = pronounce.build_result(
        _evidence(reports=[], accuracy=None),
        cast(Any, SimpleNamespace(term="ship", ipa=None)),
        config=_engine_config(),
    )
    assert result.accuracy_score is None
    assert result.is_correct is False
    assert result.verdict == "unmeasured"


def test_the_first_word_report_is_used_when_the_exact_word_is_missing() -> None:
    evidence = _evidence(
        reports=[_word_report("sheep", accuracy=42.0)],
        accuracy=42.0,
    )
    result = pronounce.build_result(
        evidence,
        cast(Any, SimpleNamespace(term="ship", ipa=None)),
        config=_engine_config(),
    )
    assert result.accuracy_score == 42.0
    assert result.verdict == "attention"


def test_accuracy_falls_back_to_the_full_text_score() -> None:
    report = _word_report(phonemes=[])
    del report["accuracy_score"]
    result = pronounce.build_result(
        _evidence(reports=[report], accuracy=55.0),
        cast(Any, SimpleNamespace(term="ship", ipa=None)),
        config=_engine_config(),
    )
    assert result.accuracy_score == 55.0


def test_word_accuracy_uses_the_same_rule_as_the_step() -> None:
    evidence = _evidence(accuracy=71.5)
    assert pronounce.word_accuracy(evidence, "ship") == 71.5
    assert pronounce.word_accuracy(evidence, SimpleNamespace(term="ship")) == 71.5
    assert pronounce.word_accuracy(_evidence(reports=[], accuracy=None), "ship") is None


def test_the_indicative_flag_cannot_be_flipped_by_config() -> None:
    result = pronounce.build_result(
        _evidence(),
        cast(Any, SimpleNamespace(term="ship", ipa=None)),
        config=_engine_config(affects_rating=True, min_word_precision_to_affect=0.8),
    )
    assert pronounce.RATING_WRITE_ENABLED is False
    assert result.affects_rating is False
    assert result.indicative is True


def test_the_rating_note_states_the_canonical_threshold() -> None:
    note = pronounce.rating_note(_engine_config())
    assert "80%" in note
    assert "ADR-012" in note
    assert "indicativa" in note
    assert "Nota validada" not in note


def test_hints_come_from_the_canonical_taxonomy() -> None:
    evidence = _evidence(
        reports=[_word_report(accuracy=38.0)],
        deviations=[_deviation("vowel_collapse")],
        accuracy=38.0,
    )
    result = pronounce.build_result(
        evidence,
        cast(Any, SimpleNamespace(term="ship", ipa=None)),
        config=_engine_config(),
    )
    assert len(result.hints) == 1
    hint = result.hints[0]
    assert hint.taxonomy == "vowel_collapse"
    assert hint.expected_ipa == "ɪ"
    assert hint.heard_ipa == "i"
    assert hint.rule == "vowel_i_ih_merge"
    assert hint.label_pt  # copy comes from content/taxonomy/pb_en.yaml
    assert hint.tip_pt
    assert "minimal_pairs" in hint.activities


def test_hints_are_grouped_and_capped() -> None:
    deviations = [
        _deviation("vowel_collapse", score=55.0),
        _deviation("vowel_collapse", score=35.0),
        _deviation("pb_epenthesis", score=40.0),
        _deviation("stress_timing", score=30.0),
        _deviation("not_a_taxonomy", score=10.0),
    ]
    result = pronounce.build_result(
        _evidence(reports=[_word_report(accuracy=30.0)], deviations=deviations, accuracy=30.0),
        cast(Any, SimpleNamespace(term="ship", ipa=None)),
        config=_engine_config(),
    )
    taxonomies = [hint.taxonomy for hint in result.hints]
    assert len(taxonomies) <= pronounce.MAX_HINTS
    assert len(taxonomies) == len(set(taxonomies))
    assert "not_a_taxonomy" not in taxonomies
    assert taxonomies[0] == "vowel_collapse"
    assert result.hints[0].rule == "vowel_i_ih_merge"


def test_a_payload_without_deviations_has_no_hints() -> None:
    result = pronounce.build_result(
        _evidence(),
        cast(Any, SimpleNamespace(term="ship", ipa=None)),
        config=_engine_config(),
    )
    assert result.hints == ()


def test_the_public_result_carries_no_object_key() -> None:
    result = pronounce.build_result(
        _evidence(),
        cast(Any, SimpleNamespace(term="ship", ipa=None)),
        config=_engine_config(),
    )
    payload = result.public()
    assert "audio_s3_uri" not in payload
    assert "capt_json" not in payload
    assert payload["affects_rating"] is False
    assert payload["indicative"] is True
    assert payload["term"] == "ship"


# --------------------------------------------------------------------------- #
# Audio of one attempt (T4.2 path, ADR-006)
# --------------------------------------------------------------------------- #
def test_the_audio_digest_is_the_content_identity() -> None:
    wav = _wav()
    assert pronounce.audio_digest(wav) == pronounce.audio_digest(bytes(wav))
    assert pronounce.audio_digest(wav) != pronounce.audio_digest(_wav(300))


def test_the_object_key_follows_the_utterance_layout() -> None:
    digest = pronounce.audio_digest(_wav())
    session_id = uuid.uuid4()
    key = pronounce.expected_audio_key(USER, session_id, digest)
    assert key == f"utterances/{USER}/{session_id}/{digest}.wav"


async def test_a_stored_attempt_is_content_addressed(store: MemoryTTSStore) -> None:
    wav = _wav()
    session_id = uuid.uuid4()
    stored = await pronounce.store_audio(wav, user_id=USER, session_id=session_id)
    assert stored.uri == pronounce.expected_audio_key(USER, session_id, stored.sha256)
    assert stored.sha256 == pronounce.audio_digest(wav)
    assert stored.size_bytes == len(wav)
    assert stored.duration_ms >= 500
    assert store.objects[stored.uri] == wav
    second = await pronounce.store_audio(wav, user_id=USER, session_id=session_id)
    assert second.uri == stored.uri


@pytest.mark.parametrize(
    ("audio", "max_bytes", "message"),
    [
        (b"", 2 * 1024 * 1024, "empty"),
        (b"not a wav at all", 2 * 1024 * 1024, "WAV PCM16"),
        (_wav(), 10, "limit is 10"),
    ],
)
async def test_an_invalid_attempt_is_rejected(
    audio: bytes, max_bytes: int, message: str
) -> None:
    with pytest.raises(pronounce.PronounceAudioError, match=message):
        await pronounce.store_audio(
            audio, user_id=USER, session_id=uuid.uuid4(), max_bytes=max_bytes
        )


# --------------------------------------------------------------------------- #
# Reading and writing the answer row (§3.5)
# --------------------------------------------------------------------------- #
async def test_word_was_played_requires_a_playable_step(session: Any) -> None:
    word = await _word(session)
    session_row = await _game_session(session)
    await _answer_row(session, session_row, word, step=pronounce.STEP)
    assert await pronounce.word_was_played(session, session_id=session_row.id, word_id=word.id) is False
    await _answer_row(session, session_row, word, step="listen")
    assert await pronounce.word_was_played(session, session_id=session_row.id, word_id=word.id) is True


async def test_failed_attempts_count_per_learner_and_word(session: Any) -> None:
    word = await _word(session)
    other = await _word(session, "sheep", user_id=USER + 1)
    first = await _game_session(session)
    second = await _game_session(session)
    await _answer_row(session, first, word, step=pronounce.STEP, correct=False)
    assert await pronounce.count_failed_attempts(session, user_id=USER, word_id=word.id) == 1
    await _answer_row(session, second, word, step=pronounce.STEP, correct=False)
    assert await pronounce.count_failed_attempts(session, user_id=USER, word_id=word.id) == 2
    await _answer_row(session, second, word, step=pronounce.STEP, correct=True)
    assert await pronounce.count_failed_attempts(session, user_id=USER, word_id=word.id) == 2
    assert await pronounce.count_failed_attempts(session, user_id=USER + 1, word_id=other.id) == 0


# --------------------------------------------------------------------------- #
# The step
# --------------------------------------------------------------------------- #
async def test_the_attempt_is_persisted_with_the_t6_5_semantics(
    session: Any, store: MemoryTTSStore
) -> None:
    session_row, word = await _prepare_played_step(session)
    engine = FakeEngine()
    outcome = await pronounce.pronounce_word(
        session,
        session_row=session_row,
        word=word,
        audio=_wav(),
        rt_ms=1200,
        config=_engine_config(),
        engine=engine,
        now=NOW,
    )
    rows = (await session.execute(select(WordGameAnswer))).scalars().all()
    row = rows[-1]
    assert row.step == pronounce.STEP
    assert row.chosen is None
    assert row.is_correct is True
    assert row.rt_ms == 1200
    assert row.replays == 0
    assert row.voice is None
    assert row.audio_s3_uri is not None
    assert store.objects[row.audio_s3_uri] == _wav()
    assert row.capt_json == engine.evidence
    assert row.answered_at.replace(tzinfo=UTC) == NOW
    assert outcome.answer_id == row.id
    assert outcome.already_answered is False
    assert outcome.latency_ms == 25
    assert outcome.requests == 1
    assert outcome.practice_activity is None
    payload = outcome.public()
    assert payload["verdict"] == "clear"
    assert payload["rt_ms"] == 1200
    assert payload["rating_note"]


async def test_the_engine_receives_the_word_as_reference_text(session: Any) -> None:
    session_row, word = await _prepare_played_step(session)
    engine = FakeEngine()
    config = _engine_config(language="en-GB")
    await pronounce.pronounce_word(
        session,
        session_row=session_row,
        word=word,
        audio=_wav(),
        config=config,
        engine=engine,
    )
    assert len(engine.calls) == 1
    assert engine.calls[0]["reference_text"] == "ship"
    assert engine.calls[0]["language"] == "en-GB"
    assert engine.calls[0]["utterance_id"] == pronounce.audio_digest(_wav())


async def test_a_disabled_flag_removes_the_step(session: Any, store: MemoryTTSStore) -> None:
    session_row, word = await _prepare_played_step(session)
    engine = FakeEngine()
    with pytest.raises(pronounce.PronunciationDisabled, match="enabled"):
        await pronounce.pronounce_word(
            session,
            session_row=session_row,
            word=word,
            audio=_wav(),
            config=_engine_config(enabled=False),
            engine=engine,
        )
    assert engine.calls == []
    assert store.puts == []
    assert (await session.execute(select(WordGameAnswer))).scalars().all() != []


async def test_a_closed_session_cannot_pronounce(session: Any) -> None:
    session_row, word = await _prepare_played_step(session)
    session_row.ended_at = NOW
    await session.flush()
    with pytest.raises(pronounce.PronounceStateError, match="closed"):
        await pronounce.pronounce_word(
            session,
            session_row=session_row,
            word=word,
            audio=_wav(),
            config=_engine_config(),
            engine=FakeEngine(),
        )


async def test_the_step_comes_after_the_played_word(session: Any) -> None:
    word = await _word(session)
    session_row = await _game_session(session)
    engine = FakeEngine()
    with pytest.raises(pronounce.PronounceStateError, match="after the translation"):
        await pronounce.pronounce_word(
            session,
            session_row=session_row,
            word=word,
            audio=_wav(),
            config=_engine_config(),
            engine=engine,
        )
    assert engine.calls == []


@pytest.mark.parametrize("rt_ms", [-1, game.MAX_RT_MS + 1, True])
async def test_the_reaction_time_is_validated(session: Any, rt_ms: Any) -> None:
    session_row, word = await _prepare_played_step(session)
    with pytest.raises(pronounce.PronounceStateError, match="rt_ms"):
        await pronounce.pronounce_word(
            session,
            session_row=session_row,
            word=word,
            audio=_wav(),
            rt_ms=rt_ms,
            config=_engine_config(),
            engine=FakeEngine(),
        )


async def test_a_retried_upload_is_idempotent(session: Any) -> None:
    session_row, word = await _prepare_played_step(session)
    engine = FakeEngine()
    wav = _wav()
    first = await pronounce.pronounce_word(
        session,
        session_row=session_row,
        word=word,
        audio=wav,
        config=_engine_config(),
        engine=engine,
    )
    second = await pronounce.pronounce_word(
        session,
        session_row=session_row,
        word=word,
        audio=wav,
        config=_engine_config(),
        engine=engine,
    )
    assert len(engine.calls) == 1
    assert second.already_answered is True
    assert second.answer_id == first.answer_id
    rows = (await session.execute(select(WordGameAnswer))).scalars().all()
    assert len(rows) == 2  # the played listen step + one pronounce row
    assert user_rows(rows, pronounce.STEP) == 1
async def test_an_engine_failure_is_not_swallowed(session: Any) -> None:
    session_row, word = await _prepare_played_step(session)
    with pytest.raises(CaptTimeoutError, match="timed out"):
        await pronounce.pronounce_word(
            session,
            session_row=session_row,
            word=word,
            audio=_wav(),
            config=_engine_config(),
            engine=FakeEngine(error=CaptTimeoutError("timed out")),
        )


# --------------------------------------------------------------------------- #
# Recurrent errors → practice activity (§4.3, existing T3.5 path)
# --------------------------------------------------------------------------- #
async def test_a_correct_word_does_not_propose_practice(session: Any) -> None:
    session_row, word = await _prepare_played_step(session)
    outcome = await pronounce.pronounce_word(
        session,
        session_row=session_row,
        word=word,
        audio=_wav(),
        config=_engine_config(),
        engine=FakeEngine(_evidence(accuracy=92.0)),
    )
    assert outcome.practice_activity is None
    assert (await session.execute(select(Activity))).scalars().all() == []


async def test_a_recurrent_error_proposes_minimal_pairs(session: Any) -> None:
    session_row, word = await _prepare_played_step(session)
    evidence = _evidence(
        reports=[_word_report(accuracy=35.0)],
        deviations=[_deviation("vowel_collapse")],
        accuracy=35.0,
    )
    config = _engine_config()
    first = await pronounce.pronounce_word(
        session,
        session_row=session_row,
        word=word,
        audio=_wav(400),
        config=config,
        engine=FakeEngine(evidence),
    )
    assert first.practice_activity is None
    second = await pronounce.pronounce_word(
        session,
        session_row=session_row,
        word=word,
        audio=_wav(500),
        config=config,
        engine=FakeEngine(evidence),
    )
    assert second.practice_activity is not None
    assert second.practice_activity["type"] == "minimal_pairs"
    activities = (await session.execute(select(Activity))).scalars().all()
    assert len(activities) == 1
    activity = activities[0]
    assert activity.type == "minimal_pairs"
    assert activity.strand == "study"
    assert activity.status == "pending"
    assert word.term in activity.title
    assert word.term in activity.why_pt
    assert activity.payload_json["source"] == "word_game.pronounce"
    assert activity.payload_json["word_id"] == str(word.id)
    assert activity.payload_json["attempts"] == 2
    assert activity.payload_json["taxonomy"] == "vowel_collapse"


async def test_a_recurrent_error_without_a_deviation_proposes_shadowing(session: Any) -> None:
    session_row, word = await _prepare_played_step(session)
    evidence = _evidence(reports=[_word_report(accuracy=40.0)], deviations=[], accuracy=40.0)
    config = _engine_config()
    for milliseconds in (400, 500):
        outcome = await pronounce.pronounce_word(
            session,
            session_row=session_row,
            word=word,
            audio=_wav(milliseconds),
            config=config,
            engine=FakeEngine(evidence),
        )
    assert outcome.practice_activity is not None
    assert outcome.practice_activity["type"] == "shadowing"


async def test_the_pending_practice_activity_is_deduplicated(session: Any) -> None:
    session_row, word = await _prepare_played_step(session)
    evidence = _evidence(
        reports=[_word_report(accuracy=35.0)],
        deviations=[_deviation("vowel_collapse")],
        accuracy=35.0,
    )
    config = _engine_config()
    ids: list[Any] = []
    for milliseconds in (400, 500, 600):
        outcome = await pronounce.pronounce_word(
            session,
            session_row=session_row,
            word=word,
            audio=_wav(milliseconds),
            config=config,
            engine=FakeEngine(evidence),
        )
        if outcome.practice_activity is not None:
            ids.append(outcome.practice_activity["activity_id"])
    assert len(ids) == 2
    assert ids[0] == ids[1]
    assert len((await session.execute(select(Activity))).scalars().all()) == 1


def _result_with_hints(activities: tuple[str, ...]) -> pronounce.PronunciationResult:
    hint = pronounce.PbHint(
        taxonomy="vowel_collapse",
        label_pt="Colapso vocálico",
        tip_pt="Diferencie /ɪ/ de /i/.",
        expected_ipa="ɪ",
        heard_ipa="i",
        rule="vowel_i_ih_merge",
        activities=activities,
    )
    return pronounce.PronunciationResult(
        term="ship",
        expected_ipa="ʃɪp",
        heard_ipa="ʃip",
        accuracy_score=35.0,
        is_correct=False,
        verdict="attention",
        indicative=True,
        affects_rating=False,
        engine="capt_primary",
        hints=(hint,),
    )


@pytest.mark.parametrize(
    ("activities", "expected"),
    [
        (("minimal_pairs",), "minimal_pairs"),
        (("self_repair_drill",), None),
        (("shadowing", "minimal_pairs"), "shadowing"),
    ],
)
def test_practice_activity_type_uses_the_canonical_map(
    activities: tuple[str, ...], expected: str | None
) -> None:
    assert pronounce.practice_activity_type(_result_with_hints(activities)) == expected


def test_no_hint_falls_back_to_shadowing() -> None:
    result = _result_with_hints(())
    result = replace(result, hints=())
    assert pronounce.practice_activity_type(result) == pronounce.DEFAULT_PRACTICE_ACTIVITY


# --------------------------------------------------------------------------- #
# The rest of the game is untouched
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("enabled", [False, True])
def test_the_round_announces_the_flag_without_adding_a_step(enabled: bool) -> None:
    config = replace(selection.load_config(), pronunciation_enabled=enabled)
    round_ = game.WordRound(
        word_id=uuid.uuid4(),
        position=0,
        steps=(),
        audio=(),
        voice=word_audio.AudioChoice(voice="v", accent="us", speed=1.0, url="https://x", key="k"),
        slow=None,
        queue=QueueKind.NEW,
        config=config,
    )
    payload = round_.public()
    assert payload["pronunciation"]["enabled"] is enabled
    assert payload["pronunciation"]["affects_rating"] is False
    assert "pronunciation" in payload


async def test_pronounce_rows_are_ignored_by_the_match_statistics(session: Any) -> None:
    word = await _word(session)
    session_row = await _game_session(session)
    await _answer_row(session, session_row, word, step="listen", rt_ms=1000)
    await _answer_row(session, session_row, word, step="translate", rt_ms=1200)
    rows = (await session.execute(select(WordGameAnswer))).scalars().all()
    baseline = game.session_stats(rows)
    assert baseline.words_seen == 1
    assert baseline.words_correct == 1
    assert baseline.median_rt_ms == 1100
    await _answer_row(session, session_row, word, step=pronounce.STEP, rt_ms=9000, correct=False)
    rows = (await session.execute(select(WordGameAnswer))).scalars().all()
    after = game.session_stats(rows)
    assert after.words_seen == baseline.words_seen
    assert after.words_correct == baseline.words_correct
    assert after.median_rt_ms == 1100
    await game.refresh_session_stats(session, session_row)
    assert session_row.median_rt_ms == 1100


async def test_pronounce_rows_are_ignored_by_the_ranking(session: Any) -> None:
    word = await _word(session)
    session_row = await _game_session(session)
    await _answer_row(session, session_row, word, step="listen", rt_ms=1000)
    await _answer_row(session, session_row, word, step="translate", rt_ms=1200)
    await _answer_row(session, session_row, word, step=pronounce.STEP, rt_ms=9000)
    report = await ranking.build_ranking(session, USER, now=NOW)
    item = next(entry for entry in report.items if entry.word_id == word.id)
    assert item.median_rt_ms == 1100
    assert report.records.median_rt_ms == 1100


def test_the_playable_steps_are_still_the_two_answer_steps() -> None:
    assert game.PLAYABLE_STEPS == ("listen", "translate")


async def test_the_two_step_flow_is_unchanged_when_the_flag_is_on(session: Any) -> None:
    word = await _seed_playable(session)
    session_row = await _game_session(session)
    config = replace(selection.load_config(), pronunciation_enabled=True)
    first = await game.answer_step(
        session, session_row, word=word, step="listen", chosen="ship", rt_ms=900,
        now=NOW, config=config,
    )
    assert first.is_correct is True
    assert first.next_step == "translate"
    second = await game.answer_step(
        session, session_row, word=word, step="translate", chosen="navio", rt_ms=900,
        now=NOW + timedelta(seconds=2), config=config,
    )
    assert second.is_correct is True
    assert second.round_finished is True
    rows = (await session.execute(select(WordGameAnswer))).scalars().all()
    assert [row.step for row in rows] == ["listen", "translate"]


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
def api_session(session: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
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


@pytest.fixture
def enabled_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        pronounce, "load_config", lambda flags=None: _engine_config()
    )


async def _post_pronounce(
    client: Any,
    session_row: Any,
    word: Word,
    *,
    audio: bytes = b"",
    **fields: Any,
) -> Any:
    data = {"session_id": str(session_row.id), "word_id": str(word.id)}
    data.update({key: str(value) for key, value in fields.items()})
    return await client.post(
        "/api/ext/word-game/pronounce",
        files={"audio": ("word.wav", audio, "audio/wav")},
        data=data,
    )


async def test_http_pronounce_requires_the_bearer_token(api_session: Any) -> None:
    async with _client(_api_app(authenticated=False)) as client:
        response = await client.post(
            "/api/ext/word-game/pronounce",
            files={"audio": ("word.wav", _wav(), "audio/wav")},
            data={"session_id": str(uuid.uuid4()), "word_id": str(uuid.uuid4())},
        )
    assert response.status_code == 401


async def test_http_pronounce_is_forbidden_when_the_flag_is_off(api_session: Any) -> None:
    word = await _word(api_session)
    session_row = await _game_session(api_session)
    async with _client(_api_app()) as client:
        response = await _post_pronounce(client, session_row, word, audio=_wav())
    assert response.status_code == 403
    assert "enabled" in response.json()["detail"]


async def test_http_pronounce_rejects_an_empty_upload(
    api_session: Any, enabled_flag: None
) -> None:
    word = await _word(api_session)
    session_row = await _game_session(api_session)
    async with _client(_api_app()) as client:
        response = await _post_pronounce(client, session_row, word, audio=b"")
    assert response.status_code == 422
    assert "empty" in response.json()["detail"]


async def test_http_pronounce_rejects_an_oversized_upload(
    api_session: Any, enabled_flag: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pronounce, "MAX_PRONOUNCE_WAV_BYTES", 10)
    word = await _word(api_session)
    session_row = await _game_session(api_session)
    async with _client(_api_app()) as client:
        response = await _post_pronounce(client, session_row, word, audio=_wav())
    assert response.status_code == 413


async def test_http_pronounce_rejects_a_non_wav_upload(
    api_session: Any, enabled_flag: None
) -> None:
    word = await _word(api_session)
    session_row = await _game_session(api_session)
    await _answer_row(api_session, session_row, word)
    async with _client(_api_app()) as client:
        response = await _post_pronounce(
            client, session_row, word, audio=b"definitely not a wav"
        )
    assert response.status_code == 422
    assert "WAV" in response.json()["detail"]


async def test_http_pronounce_answers_the_indicative_result(
    api_session: Any, enabled_flag: None, store: MemoryTTSStore
) -> None:
    session_row, word = await _prepare_played_step(api_session)
    engine = FakeEngine()
    pronounce.register_engine(engine, replace=True)
    try:
        async with _client(_api_app()) as client:
            response = await _post_pronounce(
                client, session_row, word, audio=_wav(), rt_ms=1500
            )
    finally:
        pronounce.unregister_engine(engine.name)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["term"] == "ship"
    assert payload["verdict"] == "clear"
    assert payload["is_correct"] is True
    assert payload["expected_ipa"]
    assert payload["affects_rating"] is False
    assert payload["indicative"] is True
    assert payload["engine"] == "capt_primary"
    assert payload["rt_ms"] == 1500
    assert payload["already_answered"] is False
    assert "ADR-012" in payload["rating_note"]
    assert payload["practice_activity"] is None
    assert store.puts
    rows = (await api_session.execute(select(WordGameAnswer))).scalars().all()
    assert rows[-1].step == pronounce.STEP
    assert rows[-1].audio_s3_uri in store.objects


async def test_http_pronounce_is_idempotent_on_retry(
    api_session: Any, enabled_flag: None, store: MemoryTTSStore
) -> None:
    session_row, word = await _prepare_played_step(api_session)
    engine = FakeEngine()
    pronounce.register_engine(engine, replace=True)
    try:
        async with _client(_api_app()) as client:
            first = await _post_pronounce(client, session_row, word, audio=_wav())
            second = await _post_pronounce(client, session_row, word, audio=_wav())
    finally:
        pronounce.unregister_engine(engine.name)
    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()["already_answered"] is True
    assert len(engine.calls) == 1
    rows = (await api_session.execute(select(WordGameAnswer))).scalars().all()
    assert sum(1 for row in rows if row.step == pronounce.STEP) == 1


async def test_http_pronounce_maps_a_provider_failure(
    api_session: Any, enabled_flag: None
) -> None:
    session_row, word = await _prepare_played_step(api_session)
    engine = FakeEngine(error=CaptTimeoutError("provider took too long"))
    pronounce.register_engine(engine, replace=True)
    try:
        async with _client(_api_app()) as client:
            response = await _post_pronounce(client, session_row, word, audio=_wav())
    finally:
        pronounce.unregister_engine(engine.name)
    assert response.status_code == 504
    assert "too long" in response.json()["detail"]


async def test_http_pronounce_maps_a_closed_session_to_conflict(
    api_session: Any, enabled_flag: None
) -> None:
    session_row, word = await _prepare_played_step(api_session)
    session_row.ended_at = NOW
    await api_session.flush()
    async with _client(_api_app()) as client:
        response = await _post_pronounce(client, session_row, word, audio=_wav())
    assert response.status_code == 409


async def test_http_pronounce_rejects_an_unknown_word(
    api_session: Any, enabled_flag: None
) -> None:
    session_row, _ = await _prepare_played_step(api_session)
    async with _client(_api_app()) as client:
        response = await client.post(
            "/api/ext/word-game/pronounce",
            files={"audio": ("word.wav", _wav(), "audio/wav")},
            data={
                "session_id": str(session_row.id),
                "word_id": str(uuid.uuid4()),
            },
        )
    assert response.status_code == 404


async def test_http_pronounce_validates_the_reaction_time(
    api_session: Any, enabled_flag: None
) -> None:
    session_row, word = await _prepare_played_step(api_session)
    async with _client(_api_app()) as client:
        response = await _post_pronounce(
            client, session_row, word, audio=_wav(), rt_ms=-5
        )
    assert response.status_code == 422


# --------------------------------------------------------------------------- #
# §R4.7: per-word precision (offline, honest "not measured")
# --------------------------------------------------------------------------- #
def _manifest_file(tmp_path: Path, samples: list[dict[str, Any]]) -> Path:
    path = tmp_path / "word_pronunciation.yaml"
    path.write_text(
        yaml.safe_dump({"manifest_version": 1, "samples": samples}), encoding="utf-8"
    )
    return path


def _sample(sample_id: str, *, error: bool, status: str = "recorded", word: str = "ship"):
    return {
        "id": sample_id,
        "word": word,
        "status": status,
        "audio": f"{sample_id}.wav",
        "error": error,
    }


def test_the_word_manifest_is_honestly_not_measured(tmp_path: Path) -> None:
    manifest = eval_word_pron.load_word_manifest(tmp_path / "missing.yaml")
    assert manifest.samples == ()
    assert manifest.measured is False
    report = eval_word_pron.evaluate_findings(manifest, [])
    assert report.measured is False
    assert report.passed is None
    assert report.reason == eval_word_pron.NOT_MEASURED
    assert report.as_dict()["precision"] is None


def test_a_malformed_word_manifest_is_reported(tmp_path: Path) -> None:
    path = _manifest_file(
        tmp_path,
        [
            _sample("w01", error=True, status="unknown"),
            _sample("w01", error=False),
            {"id": "w02", "word": "", "audio": "w02.wav"},
            {"id": "w03", "word": "ship", "audio": "w03.wav", "taxonomy": "not_a_taxonomy"},
            {"id": "w04", "word": "ship", "audio": "w04.wav", "error": "yes"},
        ],
    )
    manifest = eval_word_pron.load_word_manifest(path)
    problems = "\n".join(manifest.problems)
    assert "unknown status" in problems
    assert "duplicate sample ids" in problems
    assert "no word" in problems
    assert "unknown word-level taxonomy" in problems
    assert "'error' must be a boolean" in problems


def _report_for(tmp_path: Path, samples: list[dict[str, Any]], findings: list[dict[str, Any]]):
    manifest = eval_word_pron.load_word_manifest(_manifest_file(tmp_path, samples))
    return eval_word_pron.evaluate_findings(
        manifest,
        [eval_word_pron.WordFinding(**finding) for finding in findings],
    )


def test_the_precision_gate_passes_at_the_canonical_threshold(tmp_path: Path) -> None:
    samples = [_sample(f"w{index:02d}", error=index < 4) for index in range(5)]
    findings = [
        {"sample_id": f"w{index:02d}", "flagged": index < 4} for index in range(5)
    ]
    report = _report_for(tmp_path, samples, findings)
    assert report.measured is True
    assert report.precision == 1.0
    assert report.recall == 1.0
    assert report.agreement == 1.0
    assert report.target == 0.80
    assert report.passed is True


def test_the_precision_gate_accepts_the_exact_threshold(tmp_path: Path) -> None:
    samples = [_sample(f"w{index:02d}", error=index < 4) for index in range(5)]
    findings = [
        {"sample_id": "w00", "flagged": True},
        {"sample_id": "w01", "flagged": True},
        {"sample_id": "w02", "flagged": True},
        {"sample_id": "w03", "flagged": True},
        {"sample_id": "w04", "flagged": False},
    ]
    report = _report_for(tmp_path, samples, findings)
    assert report.precision == 1.0
    assert report.passed is True


def test_the_precision_gate_fails_below_the_threshold(tmp_path: Path) -> None:
    samples = [_sample(f"w{index:02d}", error=index < 2) for index in range(4)]
    findings = [
        {"sample_id": "w00", "flagged": True},
        {"sample_id": "w01", "flagged": True},
        {"sample_id": "w02", "flagged": True},
        {"sample_id": "w03", "flagged": True},
    ]
    report = _report_for(tmp_path, samples, findings)
    assert report.precision == 0.5
    assert report.recall == 1.0
    assert report.passed is False
    assert "0.80" in report.reason


def test_the_precision_gate_skips_without_flagged_words(tmp_path: Path) -> None:
    samples = [_sample(f"w{index:02d}", error=index < 2) for index in range(4)]
    findings = [{"sample_id": f"w{index:02d}", "flagged": False} for index in range(4)]
    report = _report_for(tmp_path, samples, findings)
    assert report.precision is None
    assert report.passed is None
    assert "flagged no word" in report.reason


def test_an_unmeasured_word_is_not_a_false_positive(tmp_path: Path) -> None:
    samples = [_sample(f"w{index:02d}", error=False) for index in range(4)]
    findings = [{"sample_id": "w00", "flagged": False}]
    report = _report_for(tmp_path, samples, findings)
    assert report.samples == 1
    assert report.measured is True
    assert report.agreement == 1.0


def test_unknown_sample_ids_are_reported(tmp_path: Path) -> None:
    samples = [_sample("w01", error=True)]
    report = _report_for(
        tmp_path,
        samples,
        [{"sample_id": "w01", "flagged": True}, {"sample_id": "ghost", "flagged": False}],
    )
    assert report.unknown == ("ghost",)
    assert report.as_dict()["unknown_sample_ids"] == ["ghost"]


def test_the_dry_run_prints_the_honest_not_measured(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    exit_code = eval_word_pron.main(
        ["--manifest", str(tmp_path / "missing.yaml"), "--dry-run"]
    )
    output = capsys.readouterr().out
    assert exit_code == 0
    assert "not measured" in output
    assert "word samples" in output


def test_the_findings_file_is_rescored_offline(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    manifest_path = _manifest_file(
        tmp_path, [_sample(f"w{index:02d}", error=index < 3) for index in range(4)]
    )
    findings_path = tmp_path / "findings.json"
    findings_path.write_text(
        json.dumps(
            [
                {"sample_id": "w00", "flagged": True, "accuracy": 30.0},
                {"sample_id": "w01", "flagged": True, "accuracy": 40.0},
                {"sample_id": "w02", "flagged": True, "accuracy": 50.0},
                {"sample_id": "w03", "flagged": False, "accuracy": 95.0},
            ]
        ),
        encoding="utf-8",
    )
    report_path = tmp_path / "report.json"
    exit_code = eval_word_pron.main(
        [
            "--manifest",
            str(manifest_path),
            "--findings",
            str(findings_path),
            "--report",
            str(report_path),
        ]
    )
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert exit_code == 0
    assert report["precision"] == 1.0
    assert report["passed"] is True
    assert report["target"] == 0.80
    assert len(report["per_sample"]) == 4
    assert "per-word precision" in capsys.readouterr().out


def test_invalid_findings_are_rejected(tmp_path: Path) -> None:
    manifest_path = _manifest_file(tmp_path, [_sample("w01", error=True)])
    findings_path = tmp_path / "findings.json"
    findings_path.write_text(json.dumps([{"flagged": True}]), encoding="utf-8")
    exit_code = eval_word_pron.main(
        ["--manifest", str(manifest_path), "--findings", str(findings_path)]
    )
    assert exit_code == 2


def test_the_live_run_requires_a_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AZURE_SPEECH_KEY", raising=False)
    manifest_path = _manifest_file(tmp_path, [_sample("w01", error=True)])
    with pytest.raises(SystemExit, match="AZURE_SPEECH_KEY"):
        eval_word_pron.main(["--manifest", str(manifest_path), "--live"])

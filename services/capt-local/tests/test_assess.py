"""Tests of the offline assessment pipeline on synthetic frames (ROADMAP T6.4)."""

from __future__ import annotations

import uuid

import pytest

from capt_local.assess import LocalCaptAssessor
from capt_local.config import Settings
from capt_local.errors import AssessmentError
from tests.fakes import FakeEngine, FakeG2P, frames, tone_wav


def assessor(
    tokens: tuple[str, ...],
    *,
    peaks: dict[int, str] | None = None,
    settings: Settings | None = None,
) -> LocalCaptAssessor:
    return LocalCaptAssessor(
        engine=FakeEngine(frames(tokens, peaks=peaks)),
        g2p=FakeG2P(),
        settings=settings or Settings(),
    )


def test_the_evidence_has_the_canonical_acoustic_evidence_shape() -> None:
    evidence = assessor(("ʃ", "ɪ", "p")).assess(
        tone_wav(1_000), expected_text="ship"
    )
    assert evidence["engine"] == "local"
    assert uuid.UUID(evidence["utterance_id"])
    assert evidence["mode"] == "scripted"
    assert evidence["reference_text"] == "ship"
    assert evidence["audio_duration_ms"] == 1_000
    assert evidence["prosody"] is None
    assert evidence["deviations"] == []
    assert set(evidence["overall"]) == {
        "accuracy_score",
        "fluency_score",
        "completeness_score",
        "prosody_score",
        "pron_score",
        "cefr_score",
        "expected_score",
    }
    assert 0.0 <= evidence["overall"]["accuracy_score"] <= 100.0


def test_the_expected_phonemes_are_aligned_to_the_word() -> None:
    evidence = assessor(("ʃ", "ɪ", "p")).assess(
        tone_wav(), expected_text="ship"
    )
    assert len(evidence["words"]) == 1
    word = evidence["words"][0]
    assert word["word"] == "ship"
    assert word["error_type"] == "none"
    assert [phoneme["phoneme"] for phoneme in word["phonemes"]] == ["ʃ", "ɪ", "p"]
    assert all(phoneme["expected"] is True for phoneme in word["phonemes"])
    assert all(phoneme["heard"] is None for phoneme in word["phonemes"])
    assert all(phoneme["score"] > 80.0 for phoneme in word["phonemes"])
    assert word["accuracy_score"] > 80.0
    assert word["duration_ms"] >= 0
    assert word["offset_ms"] >= 0


def test_a_wrong_vowel_is_reported_as_the_heard_phoneme() -> None:
    evidence = assessor(("ʃ", "ɪ", "p"), peaks={1: "i"}).assess(tone_wav(), expected_text="ship")
    word = evidence["words"][0]
    vowel = word["phonemes"][1]
    assert vowel["phoneme"] == "ɪ"
    assert vowel["heard"] == "i"
    assert vowel["score"] < 20.0
    assert word["accuracy_score"] < 80.0
    # The mispronunciation flag follows the configured floor, not a hardcoded 60.
    assert word["error_type"] == "none"
    strict = LocalCaptAssessor(
        engine=FakeEngine(frames(("ʃ", "ɪ", "p"), peaks={1: "i"})),
        g2p=FakeG2P(),
        settings=Settings(mispronunciation_below=80.0),
    )
    strict_word = strict.assess(tone_wav(), expected_text="ship")["words"][0]
    assert strict_word["error_type"] == "mispronunciation"


def test_the_words_keep_the_reference_order() -> None:
    evidence = assessor(("ð", "ə", "ʃ", "ɪ", "p", "l", "ɛ", "f", "t")).assess(
        tone_wav(), expected_text="the ship left"
    )
    assert [word["word"] for word in evidence["words"]] == ["the", "ship", "left"]
    assert evidence["overall"]["accuracy_score"] > 80.0


def test_the_utterance_id_and_mode_are_forwarded() -> None:
    identifier = uuid.uuid4()
    evidence = assessor(("ʃ", "ɪ", "p")).assess(
        tone_wav(),
        expected_text="ship",
        utterance_id=identifier,
        mode="spontaneous",
    )
    assert evidence["utterance_id"] == str(identifier)
    assert evidence["mode"] == "spontaneous"


def test_an_empty_reference_is_rejected() -> None:
    with pytest.raises(AssessmentError, match="expected_text is required"):
        assessor(("ʃ",)).assess(tone_wav(), expected_text="   ")


def test_an_audio_format_error_surfaces_from_the_pipeline() -> None:
    with pytest.raises(Exception, match="WAV"):
        assessor(("ʃ",)).assess(b"not audio", expected_text="ship")


def test_the_canonical_schema_accepts_the_evidence() -> None:
    jsonschema = pytest.importorskip("jsonschema")
    import json
    from pathlib import Path

    schema_path = (
        Path(__file__).resolve().parents[3]
        / "content"
        / "schemas"
        / "acoustic_evidence.json"
    )
    if not schema_path.is_file():  # installed service, not the repo checkout
        pytest.skip("canonical schema is not part of the installed package")
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    evidence = assessor(("ʃ", "ɪ", "p"), peaks={1: "i"}).assess(
        tone_wav(), expected_text="ship"
    )
    jsonschema.validate(evidence, schema)

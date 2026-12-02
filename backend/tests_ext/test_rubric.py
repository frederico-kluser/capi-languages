"""Tests of the CAPT → FSRS rubric (ROADMAP §7 T6.2, §3.6, APÊNDICE K2 §3.2).

What is proven here, in the order of the acceptance criteria of T6.2:

* **the full table at every threshold and border** — the boundary of each rule of
  ``content/rubrics/review_rubric.yaml`` is exercised on both sides (accuracy
  64/65, 79/80, 89/90; prosody 59/60 → again and 74/75 → good, 84/85 → easy;
  speech onset 1,5 s / 3,5 s / 6 s; fillers 1/2), including a cross-product of
  accuracy × prosody × onset × fillers against a table transcribed by hand on
  purpose (the expected value is not derived from the implementation);
* **the two tables and their gating** — the CAPT table applies only when both
  acoustic axes were measured; otherwise ``fallback_without_capt`` applies through
  the T4.3 evaluator, bit for bit, with the reason recorded;
* **the fallback-without-CAPT matrix** — every typed T5.1 failure, a missing
  prosody pass (ADR-019) and a malformed payload degrade to the fallback table
  with a recorded code and a factual Portuguese note, never to an exception;
* **the metrics of the log** — ``pron_score``, ``prosody_score``,
  ``fluency_score`` and ``heard_ipa`` are read from the evidence; the review log
  itself keeps its single writer (T3.2, proven at the API level in
  ``test_review.py``);
* **the derived facts** — ``long_midclause_pause`` (T4.2 long-pause definition),
  ``anomalous_pauses`` (prosody feedback) and ``critical_pb_interference``
  (deviations), so a rule never reads a fact nobody measured;
* **the policies of the other blocks** — ``on_again_or_hard`` (Take Studio
  trigger of T6.1) and ``fsrs_on_good``/``fsrs_on_easy``, all read from the YAML.

Everything is offline: no provider, no database, no model.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

from app.ext.capt import azure as capt_azure  # noqa: E402
from app.ext.capt import sync_takes  # noqa: E402
from app.ext.core import config as ext_config  # noqa: E402
from app.ext.grading import rubric, semantic  # noqa: E402
from app.ext.verbatim.metrics import LONG_PAUSE_MS  # noqa: E402

TARGET = "I would push back on that deadline, if I were you."
UTTERANCE_ID = "6f1c3a3c-0d6e-4c2a-9d3b-1a2b3c4d5e6f"


# --------------------------------------------------------------------------- #
# Fixtures and helpers
# --------------------------------------------------------------------------- #
@pytest.fixture(autouse=True)
def canonical_rubric() -> Iterator[None]:
    """Every test reads the canonical YAML, never a cached copy of another test."""
    rubric.clear_caches()
    yield
    rubric.clear_caches()


def capt_facts(**overrides: Any) -> rubric.ReviewFacts:
    """Review facts with both acoustic axes measured, easy to bend per test."""
    values: dict[str, Any] = {
        "target_structure_present": True,
        "meaning_ok": True,
        "fillers": 0,
        "speech_onset_s": 2.0,
        "accuracy": 95.0,
        "prosody": 90.0,
        "long_midclause_pause": False,
        "anomalous_pauses": False,
        "critical_pb_interference": False,
    }
    values.update(overrides)
    return rubric.ReviewFacts(**values)


def review_result(
    *,
    structure: bool = True,
    meaning: bool = True,
    deviations: list[dict[str, str]] | None = None,
    suggested: int = 3,
) -> dict[str, Any]:
    """A canonical ``review_result`` (validated answer of prompt A.4)."""
    return {
        "target_structure_present": structure,
        "meaning_ok": meaning,
        "deviations": deviations or [],
        "suggested_rating_without_capt": suggested,
        "reason_pt": "A estrutura-alvo apareceu e o sentido se manteve.",
    }


def phoneme(
    symbol: str = "aɪ",
    *,
    heard: str | None = None,
    expected: bool = True,
    score: float = 95.0,
) -> dict[str, Any]:
    return {"phoneme": symbol, "score": score, "expected": expected, "heard": heard}


def word(
    text: str = "I",
    *,
    offset_ms: int | None = 0,
    duration_ms: int | None = 200,
    phonemes: list[dict[str, Any]] | None = None,
    accuracy: float = 95.0,
) -> dict[str, Any]:
    return {
        "word": text,
        "accuracy_score": accuracy,
        "error_type": "none",
        "offset_ms": offset_ms,
        "duration_ms": duration_ms,
        "phonemes": phonemes if phonemes is not None else [phoneme()],
    }


def deviation(taxonomy: str = "vowel_collapse") -> dict[str, Any]:
    return {
        "taxonomy": taxonomy,
        "word": "ship",
        "expected_ipa": "ʃɪp",
        "heard_ipa": "ʃip",
        "score": 55.0,
        "rule": "vowel_i_ih_merge",
    }


def acoustic_evidence(
    *,
    accuracy: float = 95.0,
    prosody: float | None = 90.0,
    pron: float | None = 95.0,
    fluency: float | None = 88.0,
    words: list[dict[str, Any]] | None = None,
    deviations: list[dict[str, Any]] | None = None,
    unexpected_break: bool = False,
) -> dict[str, Any]:
    """A canonical ``acoustic_evidence`` (T5.1) with the four axes the rubric reads."""
    payload: dict[str, Any] = {
        "engine": "azure",
        "utterance_id": UTTERANCE_ID,
        "mode": "scripted",
        "reference_text": TARGET,
        "overall": {
            "accuracy_score": accuracy,
            "prosody_score": prosody,
            "pron_score": pron,
            "fluency_score": fluency,
        },
        "words": words if words is not None else [],
        "deviations": deviations if deviations is not None else [],
        "prosody": None
        if prosody is None
        else {
            "unexpected_break": unexpected_break,
            "missing_break": False,
            "monotone": False,
        },
    }
    return payload


def expected_capt_key(
    *,
    target_structure_present: bool = True,
    accuracy: float = 95.0,
    prosody: float = 90.0,
    fillers: int = 0,
    speech_onset_s: float = 2.0,
    long_midclause_pause: bool = False,
    anomalous_pauses: bool = False,
    critical_pb_interference: bool = False,
    spontaneous_live_correct: bool = False,
) -> str:
    """The canonical CAPT table of ROADMAP §3.6, transcribed by hand on purpose.

    It is evaluated in the documented ``precedence`` (again → hard → easy → good)
    and no rule matching falls back to ``default``.  The test must fail if the
    implementation and the documented table ever disagree, so nothing here is
    derived from ``review_rubric.yaml`` at runtime.
    """
    if not target_structure_present or accuracy < 65 or prosody < 60 or speech_onset_s > 6.0:
        return "again"
    if (
        65 <= accuracy <= 79
        or long_midclause_pause
        or fillers >= 2
        or 3.5 <= speech_onset_s <= 6.0
    ):
        return "hard"
    if (
        accuracy >= 90
        and prosody >= 85
        and fillers == 0
        and not anomalous_pauses
        and speech_onset_s < 1.5
    ) or spontaneous_live_correct:
        return "easy"
    if (
        target_structure_present
        and accuracy >= 80
        and prosody >= 75
        and not critical_pb_interference
        and 1.5 <= speech_onset_s <= 3.5
    ):
        return "good"
    return "default"


def expected_rating(key: str) -> int:
    """FSRS rating of a transcribed key (``default`` is the YAML's ``hard`` = 2)."""
    return 2 if key == "default" else rubric.RATING_BY_KEY[key]


def patch_rubric_loader(
    monkeypatch: pytest.MonkeyPatch, broken: dict[str, Any]
) -> None:
    """Point ``ext_config.review_rubric`` at a broken YAML for one test.

    The suite teardown calls ``ext_config.clear_config_cache()``, which expects
    every loader to be an ``lru_cache``; the replacement carries a no-op
    ``cache_clear`` so the shared fixture keeps working after the test.
    """

    def broken_loader() -> dict[str, Any]:
        return broken

    broken_loader.cache_clear = lambda: None  # type: ignore[attr-defined]
    monkeypatch.setattr(ext_config, "review_rubric", broken_loader)
    rubric.clear_caches()


# --------------------------------------------------------------------------- #
# The canonical table is the single source of truth
# --------------------------------------------------------------------------- #
def test_the_capt_table_is_the_canonical_generated_yaml() -> None:
    data = rubric.load_rubric()

    assert data == ext_config.review_rubric()
    assert rubric.RUBRIC_PATH == semantic.RUBRIC_PATH
    assert rubric.CAPT_TABLE == "capt"
    assert rubric.FALLBACK_TABLE == "fallback_without_capt"
    assert data["precedence"] == ["again", "hard", "easy", "good"]
    assert data["default"] == "hard"


def test_the_transcribed_table_matches_the_canonical_yaml() -> None:
    """The hand-transcribed expectations of this file and the YAML are the same."""
    data = rubric.load_rubric()

    assert data["again"]["any_of"] == {
        "target_structure_present": False,
        "accuracy_lt": 65,
        "prosody_lt": 60,
        "speech_onset_gt_s": 6.0,
    }
    assert data["hard"]["any_of"] == {
        "accuracy_between": [65, 79],
        "long_midclause_pause": True,
        "fillers_gte": 2,
        "speech_onset_between_s": [3.5, 6.0],
    }
    assert data["easy"]["any_of"] == [
        {
            "all_of": {
                "accuracy_gte": 90,
                "prosody_gte": 85,
                "fillers_eq": 0,
                "anomalous_pauses": False,
                "speech_onset_lt_s": 1.5,
            }
        },
        {"spontaneous_live_correct": True},
    ]
    assert data["good"]["all_of"] == {
        "target_structure_present": True,
        "accuracy_gte": 80,
        "prosody_gte": 75,
        "critical_pb_interference": False,
        "speech_onset_between_s": [1.5, 3.5],
    }


def test_the_rating_scale_is_the_fsrs_one() -> None:
    assert rubric.RATING_BY_KEY == semantic.RATING_BY_KEY == {
        "again": 1,
        "hard": 2,
        "good": 3,
        "easy": 4,
    }
    for key, rating in rubric.RATING_BY_KEY.items():
        facts = capt_facts(
            accuracy=95.0 if key == "easy" else 85.0,
            prosody=90.0 if key == "easy" else 80.0,
            speech_onset_s=1.0 if key == "easy" else 2.0,
        )
        if key == "again":
            facts = capt_facts(accuracy=64.0)
        elif key == "hard":
            facts = capt_facts(fillers=2)
        elif key == "good":
            facts = capt_facts(accuracy=85.0, prosody=80.0)
        decision = rubric.evaluate_capt(facts)
        assert (decision.key, decision.rating) == (key, rating)


# --------------------------------------------------------------------------- #
# The full CAPT table: every threshold and every border
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("accuracy", "expected"),
    [
        (0.0, "again"),
        (59.9, "again"),
        (64.0, "again"),
        (64.9, "again"),
        (65.0, "hard"),
        (70.0, "hard"),
        (79.0, "hard"),
        (79.9, "default"),
        (80.0, "good"),
        (85.0, "good"),
        (89.0, "good"),
        (90.0, "good"),
        (100.0, "good"),
    ],
)
def test_the_accuracy_borders_decide_again_hard_and_good(accuracy: float, expected: str) -> None:
    facts = capt_facts(accuracy=accuracy, prosody=90.0, speech_onset_s=2.0, fillers=0)

    decision = rubric.evaluate_capt(facts)

    assert (decision.key, decision.rating) == (expected, expected_rating(expected))


@pytest.mark.parametrize(
    ("accuracy", "expected"),
    [(80.0, "default"), (89.0, "default"), (89.9, "default"), (90.0, "easy"), (95.0, "easy")],
)
def test_the_easy_accuracy_border_is_ninety(accuracy: float, expected: str) -> None:
    facts = capt_facts(
        accuracy=accuracy,
        prosody=90.0,
        fillers=0,
        speech_onset_s=1.0,
        anomalous_pauses=False,
    )

    decision = rubric.evaluate_capt(facts)

    assert decision.key == expected


@pytest.mark.parametrize(
    ("prosody", "expected"),
    [
        (0.0, "again"),
        (59.0, "again"),
        (59.9, "again"),
        (60.0, "default"),
        (70.0, "default"),
        (74.9, "default"),
        (75.0, "good"),
        (80.0, "good"),
        (85.0, "good"),
        (100.0, "good"),
    ],
)
def test_the_prosody_borders_decide_again_and_good(prosody: float, expected: str) -> None:
    facts = capt_facts(accuracy=95.0, prosody=prosody, speech_onset_s=2.0, fillers=0)

    decision = rubric.evaluate_capt(facts)

    assert decision.key == expected
    assert decision.rating == expected_rating(expected)


@pytest.mark.parametrize(
    ("prosody", "expected"), [(80.0, "default"), (84.0, "default"), (84.9, "default"), (85.0, "easy")]
)
def test_the_easy_prosody_border_is_eighty_five(prosody: float, expected: str) -> None:
    facts = capt_facts(
        accuracy=92.0, prosody=prosody, fillers=0, speech_onset_s=1.0, anomalous_pauses=False
    )

    decision = rubric.evaluate_capt(facts)

    assert decision.key == expected


@pytest.mark.parametrize(
    ("speech_onset_s", "expected"),
    [
        (0.0, "easy"),
        (0.5, "easy"),
        (1.0, "easy"),
        (1.499, "easy"),
        (1.5, "good"),
        (2.0, "good"),
        (3.0, "good"),
        (3.499, "good"),
        (3.5, "hard"),
        (4.0, "hard"),
        (5.999, "hard"),
        (6.0, "hard"),
        (6.001, "again"),
        (7.5, "again"),
    ],
)
def test_the_speech_onset_borders(speech_onset_s: float, expected: str) -> None:
    facts = capt_facts(
        accuracy=95.0, prosody=95.0, fillers=0, speech_onset_s=speech_onset_s, anomalous_pauses=False
    )

    decision = rubric.evaluate_capt(facts)

    assert decision.key == expected, f"onset={speech_onset_s}s"
    assert decision.rating == expected_rating(expected)


@pytest.mark.parametrize(
    ("fillers", "expected"), [(0, "good"), (1, "good"), (2, "hard"), (3, "hard"), (5, "hard")]
)
def test_the_fillers_border_is_two(fillers: int, expected: str) -> None:
    facts = capt_facts(accuracy=85.0, prosody=85.0, fillers=fillers, speech_onset_s=2.0)

    decision = rubric.evaluate_capt(facts)

    assert decision.key == expected


@pytest.mark.parametrize(
    ("long_midclause_pause", "expected"), [(False, "good"), (True, "hard")]
)
def test_a_long_midclause_pause_forces_hard(
    long_midclause_pause: bool, expected: str
) -> None:
    facts = capt_facts(
        accuracy=85.0, prosody=80.0, speech_onset_s=2.0, long_midclause_pause=long_midclause_pause
    )

    decision = rubric.evaluate_capt(facts)

    assert decision.key == expected


@pytest.mark.parametrize(
    ("critical_pb_interference", "expected"), [(False, "good"), (True, "default")]
)
def test_critical_pb_interference_blocks_good(
    critical_pb_interference: bool, expected: str
) -> None:
    facts = capt_facts(
        accuracy=85.0,
        prosody=80.0,
        speech_onset_s=2.0,
        critical_pb_interference=critical_pb_interference,
    )

    decision = rubric.evaluate_capt(facts)

    assert decision.key == expected


@pytest.mark.parametrize(("anomalous_pauses", "expected"), [(False, "easy"), (True, "default")])
def test_an_anomalous_pause_blocks_easy(anomalous_pauses: bool, expected: str) -> None:
    facts = capt_facts(
        accuracy=92.0,
        prosody=90.0,
        fillers=0,
        speech_onset_s=1.0,
        anomalous_pauses=anomalous_pauses,
    )

    decision = rubric.evaluate_capt(facts)

    assert decision.key == expected


@pytest.mark.parametrize(
    ("target_structure_present", "expected"), [(False, "again"), (True, "easy")]
)
def test_the_target_structure_gates_again_and_easy(
    target_structure_present: bool, expected: str
) -> None:
    facts = capt_facts(
        target_structure_present=target_structure_present,
        accuracy=95.0,
        prosody=95.0,
        fillers=0,
        speech_onset_s=1.0,
        anomalous_pauses=False,
    )

    decision = rubric.evaluate_capt(facts)

    assert decision.key == expected


@pytest.mark.parametrize(
    ("spontaneous_live_correct", "expected"), [(True, "easy"), (False, "good")]
)
def test_spontaneous_live_correct_earns_easy(
    spontaneous_live_correct: bool, expected: str
) -> None:
    """The second ``any_of`` branch of ``easy`` (reinjection, T4.5)."""
    facts = capt_facts(
        accuracy=85.0,
        prosody=80.0,
        speech_onset_s=2.0,
        spontaneous_live_correct=spontaneous_live_correct,
    )

    decision = rubric.evaluate_capt(facts)

    assert decision.key == expected


def test_no_rule_matching_uses_the_yaml_default() -> None:
    facts = capt_facts(accuracy=82.0, prosody=74.0, speech_onset_s=2.0)

    decision = rubric.evaluate_capt(facts)

    assert (decision.key, decision.rating) == ("default", 2)
    assert decision.is_default
    assert "Difícil" in decision.reason_pt
    assert decision.table == rubric.CAPT_TABLE


def test_the_precedence_list_decides_between_overlapping_rules() -> None:
    """Hard beats Easy when both branches hold, because the YAML orders them."""
    facts = capt_facts(
        accuracy=95.0,
        prosody=95.0,
        fillers=0,
        speech_onset_s=1.0,
        long_midclause_pause=True,
        spontaneous_live_correct=True,
    )
    assert rubric.evaluate_capt(facts).key == "hard"

    swapped = copy.deepcopy(rubric.load_rubric())
    swapped["precedence"] = ["easy", "hard", "again", "good"]
    decision = rubric.evaluate_capt(facts, rubric=swapped)

    assert decision.key == "easy"


def test_the_table_is_evaluated_across_a_grid_of_acoustic_facts() -> None:
    """Cross-product of the axes against the table transcribed by hand."""
    accuracies = [0.0, 64.0, 65.0, 70.0, 79.0, 80.0, 89.0, 90.0, 100.0]
    prosodies = [0.0, 59.0, 60.0, 70.0, 75.0, 80.0, 85.0, 90.0, 100.0]
    onsets = [0.0, 1.0, 1.499, 1.5, 2.0, 3.499, 3.5, 5.0, 6.0, 6.001]
    fillers = [0, 1, 2]

    for accuracy in accuracies:
        for prosody in prosodies:
            for onset in onsets:
                for filler in fillers:
                    facts = capt_facts(
                        accuracy=accuracy,
                        prosody=prosody,
                        speech_onset_s=onset,
                        fillers=filler,
                    )
                    decision = rubric.evaluate_capt(facts)
                    expected = expected_capt_key(
                        accuracy=accuracy,
                        prosody=prosody,
                        speech_onset_s=onset,
                        fillers=filler,
                    )
                    case = (
                        f"accuracy={accuracy} prosody={prosody} "
                        f"onset={onset}s fillers={filler}"
                    )
                    assert decision.key == expected, case
                    assert decision.rating == expected_rating(expected), case


def test_the_boolean_facts_are_covered_by_the_transcribed_table() -> None:
    for structure in (False, True):
        for long_pause in (False, True):
            for anomalous in (False, True):
                for critical in (False, True):
                    for spontaneous in (False, True):
                        facts = capt_facts(
                            target_structure_present=structure,
                            long_midclause_pause=long_pause,
                            anomalous_pauses=anomalous,
                            critical_pb_interference=critical,
                            spontaneous_live_correct=spontaneous,
                        )
                        expected = expected_capt_key(
                            target_structure_present=structure,
                            long_midclause_pause=long_pause,
                            anomalous_pauses=anomalous,
                            critical_pb_interference=critical,
                            spontaneous_live_correct=spontaneous,
                        )
                        decision = rubric.evaluate_capt(facts)
                        case = (
                            f"structure={structure} pause={long_pause} "
                            f"anomalous={anomalous} critical={critical} "
                            f"spontaneous={spontaneous}"
                        )
                        assert decision.key == expected, case


def test_unmeasured_facts_never_satisfy_a_rule() -> None:
    """A fact that was not measured cannot grant a rating (``None`` is not False)."""
    good_baseline = capt_facts(accuracy=85.0, prosody=80.0, speech_onset_s=2.0)
    assert rubric.evaluate_capt(good_baseline).key == "good"

    unknown_critical = capt_facts(
        accuracy=85.0, prosody=80.0, speech_onset_s=2.0, critical_pb_interference=None
    )
    decision = rubric.evaluate_capt(unknown_critical)

    assert decision.key == "default"
    assert "critical_pb_interference" in decision.unmeasured

    easy_baseline = capt_facts(
        accuracy=92.0, prosody=90.0, fillers=0, speech_onset_s=1.0
    )
    assert rubric.evaluate_capt(easy_baseline).key == "easy"
    unknown_anomalous = capt_facts(
        accuracy=92.0,
        prosody=90.0,
        fillers=0,
        speech_onset_s=1.0,
        anomalous_pauses=None,
    )
    assert rubric.evaluate_capt(unknown_anomalous).key == "default"


def test_the_full_table_needs_both_acoustic_axes() -> None:
    with pytest.raises(rubric.RubricInputError, match="accuracy and prosody"):
        rubric.evaluate_capt(capt_facts(prosody=None))
    with pytest.raises(rubric.RubricInputError, match="accuracy and prosody"):
        rubric.evaluate_capt(capt_facts(accuracy=None))


# --------------------------------------------------------------------------- #
# The Portuguese justification
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("facts", "fragments"),
    [
        (capt_facts(accuracy=85.0, prosody=80.0), ["acurácia 85", "prosódia 80"]),
        (capt_facts(fillers=2), ["2 hesitações"]),
        (capt_facts(long_midclause_pause=True), ["pausa longa"]),
        (capt_facts(speech_onset_s=7.0), ["início da fala em 7,0 s", ">6,0 s"]),
        (capt_facts(target_structure_present=False), ["estrutura-alvo ausente"]),
        (capt_facts(critical_pb_interference=False), ["sem interferência PB crítica"]),
        (capt_facts(spontaneous_live_correct=True), ["uso espontâneo correto"]),
    ],
)
def test_the_reason_is_factual_portuguese(
    facts: rubric.ReviewFacts, fragments: list[str]
) -> None:
    reason = rubric.evaluate_capt(facts).reason_pt

    assert reason.endswith(".")
    assert len(reason) <= rubric.MAX_REASON_CHARS
    for fragment in fragments:
        assert fragment.lower() in reason.lower(), reason
    for praise in ("Muito bem", "Parabéns", "Excelente", "Ótimo trabalho", "Incrível"):
        assert praise not in reason


def test_the_reason_quotes_the_typed_deviations_of_the_answer() -> None:
    result = review_result(
        deviations=[
            {"type": "wrong_preposition", "quote": "push back in", "expected": "push back on"}
        ]
    )
    grading = rubric.evaluate_review(
        review_result=result,
        transcript="I would push back in that deadline.",
        onset_latency_ms=2000,
        evidence=acoustic_evidence(),
    )

    assert grading.decision.reason_pt.endswith(".")
    assert "preposição: 'push back in' → 'push back on'" in grading.decision.reason_pt
    assert len(grading.decision.reason_pt) <= rubric.MAX_REASON_CHARS


# --------------------------------------------------------------------------- #
# The fallback without CAPT
# --------------------------------------------------------------------------- #
def test_without_evidence_and_without_a_failure_the_t4_3_table_applies() -> None:
    grading = rubric.evaluate_review(
        review_result=review_result(),
        transcript="I would push back on that deadline.",
        onset_latency_ms=2000,
    )

    assert grading.table == rubric.FALLBACK_TABLE
    assert (grading.matched, grading.rating) == ("good", 3)
    assert grading.decision.fallback_reason is None
    assert grading.evidence is None
    assert grading.capt_failure is None
    assert grading.scores == rubric.ReviewScores()
    payload = grading.as_semantic_json()
    assert "acoustic_evidence" not in payload
    assert "capt_error" not in payload


def test_the_fallback_matches_the_t4_3_evaluator_bit_for_bit() -> None:
    """The v1 table/reason of ``semantic.evaluate_fallback`` is not re-implemented."""
    result = review_result(
        meaning=True,
        deviations=[
            {"type": "missing_subject", "quote": "would push back", "expected": "I would"}
        ],
    )
    base = semantic.evaluate_fallback(
        semantic.AnswerFacts(True, True, 1, 1.2), rubric=rubric.load_rubric()
    )

    grading = rubric.evaluate_review(
        review_result=result,
        transcript="Um, I would push back on that deadline.",
        onset_latency_ms=1200,
    )

    assert grading.decision.key == base.key == "good"
    assert grading.rating == base.rating
    assert grading.decision.reason_pt.startswith(base.reason_pt.rstrip("."))
    assert semantic.deviation_note(result) in grading.decision.reason_pt


def test_a_missing_prosody_pass_degrades_to_the_fallback_with_the_reason() -> None:
    """ADR-019: the en-GB take has accuracy but no prosody — never a guessed 0/100."""
    grading = rubric.evaluate_review(
        review_result=review_result(),
        transcript="I would push back on that deadline.",
        onset_latency_ms=2000,
        evidence=acoustic_evidence(accuracy=88.0, prosody=None, pron=88.0, fluency=80.0),
    )

    assert grading.table == rubric.FALLBACK_TABLE
    assert grading.capt_failure is not None
    assert grading.capt_failure.code == "capt_missing_prosody"
    assert "prosódia indisponível no CAPT" in grading.decision.reason_pt
    assert grading.decision.fallback_reason == "capt_missing_prosody"
    payload = grading.as_semantic_json()
    assert payload["capt_error"]["code"] == "capt_missing_prosody"
    assert payload["acoustic_evidence"]["overall"]["accuracy_score"] == 88.0
    assert payload["scores"] == {
        "pron_score": 88.0,
        "prosody_score": None,
        "fluency_score": 80.0,
        "heard_ipa": None,
    }


@pytest.mark.parametrize(
    ("code", "label"),
    [
        ("capt_configuration_error", "CAPT não configurado"),
        ("capt_auth_error", "credencial do CAPT recusada"),
        ("capt_rate_limit_error", "limite de requisições do CAPT"),
        ("capt_timeout_error", "timeout do CAPT"),
        ("capt_audio_error", "áudio não avaliável pelo CAPT"),
        ("capt_no_speech", "fala não detectada pelo CAPT"),
        ("capt_budget_error", "orçamento de CAPT esgotado"),
        ("capt_normalization_error", "resposta do CAPT fora do contrato"),
        ("capt_provider_error", "falha do Azure"),
        ("capt_invalid_evidence", "evidência acústica inválida"),
        ("capt_error", "falha do CAPT"),
    ],
)
def test_every_typed_failure_falls_back_with_its_recorded_reason(code: str, label: str) -> None:
    grading = rubric.evaluate_review(
        review_result=review_result(),
        transcript="I would push back on that deadline.",
        onset_latency_ms=2000,
        capt_failure=rubric.CaptFailure(code=code, detail="boom"),
    )

    assert grading.table == rubric.FALLBACK_TABLE
    assert grading.decision.fallback_reason == code
    assert label in grading.decision.reason_pt
    assert grading.as_semantic_json()["capt_error"] == {"code": code, "detail": "boom"}
    assert grading.scores == rubric.ReviewScores()


def test_the_typed_failure_codes_cover_the_t5_1_errors() -> None:
    assert set(rubric.CAPT_ERROR_CODES) == {
        "CaptConfigurationError",
        "CaptAuthError",
        "CaptRateLimitError",
        "CaptTimeoutError",
        "CaptAudioError",
        "CaptNoSpeechError",
        "CaptBudgetError",
        "CaptNormalizationError",
        "CaptProviderError",
    }
    assert set(rubric.CAPT_ERROR_CODES.values()) <= set(rubric.CAPT_FALLBACK_PT)


def test_the_failure_detail_is_technical_and_bounded() -> None:
    failure = rubric.capt_failure(capt_azure.CaptProviderError("x" * 2000, status_code=503))

    assert failure.code == "capt_provider_error"
    assert len(failure.detail) <= rubric.MAX_CAPT_ERROR_CHARS
    assert failure.as_dict() == {"code": "capt_provider_error", "detail": failure.detail}


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (capt_azure.CaptConfigurationError("no key"), "capt_configuration_error"),
        (capt_azure.CaptAuthError("401", status_code=401), "capt_auth_error"),
        (capt_azure.CaptRateLimitError("429", status_code=429), "capt_rate_limit_error"),
        (capt_azure.CaptTimeoutError("slow"), "capt_timeout_error"),
        (capt_azure.CaptAudioError("bad wav"), "capt_audio_error"),
        (capt_azure.CaptNoSpeechError("silence"), "capt_no_speech"),
        (capt_azure.CaptBudgetError("over budget"), "capt_budget_error"),
        (capt_azure.CaptNormalizationError("shape"), "capt_normalization_error"),
        (capt_azure.CaptProviderError("500", status_code=500), "capt_provider_error"),
        (RuntimeError("something else"), "capt_error"),
    ],
)
def test_a_raised_error_maps_to_its_recorded_failure_code(
    error: BaseException, expected: str
) -> None:
    assert rubric.capt_failure(error).code == expected


def test_an_unknown_failure_code_has_the_generic_reason() -> None:
    failure = rubric.CaptFailure(code="capt_from_the_future")

    assert failure.reason_pt == "falha do CAPT"
    assert "falha do CAPT" in failure.reason_pt


@pytest.mark.parametrize(
    "evidence",
    [
        {"overall": {}},
        {"overall": {"accuracy_score": None}},
        {"overall": {"accuracy_score": 101}},
        {"overall": {"accuracy_score": -1}},
        {"overall": {"accuracy_score": True}},
        {"overall": {"accuracy_score": "high"}},
        {"overall": {"accuracy_score": 90}, "deviations": "none"},
        {"overall": {"accuracy_score": 90}, "words": "none"},
        {"overall": {"accuracy_score": 90}, "words": ["word"]},
        {"overall": {"accuracy_score": 90}, "prosody": {"unexpected_break": "yes"}},
    ],
)
def test_an_evidence_outside_the_contract_degrades_to_the_fallback(
    evidence: dict[str, Any],
) -> None:
    grading = rubric.evaluate_review(
        review_result=review_result(),
        transcript="I would push back on that deadline.",
        onset_latency_ms=2000,
        evidence=evidence,
    )

    assert grading.table == rubric.FALLBACK_TABLE
    assert grading.capt_failure is not None
    assert grading.capt_failure.code == "capt_invalid_evidence"
    assert "evidência acústica inválida" in grading.decision.reason_pt
    assert "acoustic_evidence" not in grading.as_semantic_json()


# --------------------------------------------------------------------------- #
# Reading the acoustic evidence (T5.1)
# --------------------------------------------------------------------------- #
def test_the_evidence_scores_and_ipa_are_read_for_the_log() -> None:
    evidence = acoustic_evidence(
        accuracy=84.0,
        prosody=76.0,
        pron=84.0,
        fluency=71.5,
        words=[
            word("ship", phonemes=[phoneme("ʃ", heard=None), phoneme("ɪ", heard="i")]),
            word("sheep", phonemes=[phoneme("ʃ", heard="ʃ"), phoneme("iː", heard=None)]),
        ],
    )

    capt = rubric.parse_evidence(evidence)
    scores = rubric.ReviewScores.from_capt(capt)

    assert capt.accuracy == 84.0
    assert capt.prosody == 76.0
    assert capt.pron_score == 84.0
    assert capt.fluency_score == 71.5
    assert capt.heard_ipa == "ʃi ʃiː"
    assert scores.as_dict() == {
        "pron_score": 84.0,
        "prosody_score": 76.0,
        "fluency_score": 71.5,
        "heard_ipa": "ʃi ʃiː",
    }


def test_heard_ipa_is_null_when_there_are_no_words() -> None:
    capt = rubric.parse_evidence(acoustic_evidence(words=[]))

    assert capt.heard_ipa is None
    assert rubric.ReviewScores.from_capt(capt).heard_ipa is None


def test_heard_ipa_is_bounded() -> None:
    words = [word("x", phonemes=[phoneme("a" * 40, heard="b" * 40)]) for _ in range(40)]

    capt = rubric.parse_evidence(acoustic_evidence(words=words))

    assert capt.heard_ipa is not None
    assert len(capt.heard_ipa) <= rubric.MAX_HEARD_IPA_CHARS


def test_a_long_midclause_pause_uses_the_t4_2_definition() -> None:
    assert rubric.long_pause_threshold_ms() == LONG_PAUSE_MS == 1000.0

    paused = rubric.parse_evidence(
        acoustic_evidence(
            words=[word("I", offset_ms=0, duration_ms=200), word("would", offset_ms=1400)]
        )
    )
    borderline = rubric.parse_evidence(
        acoustic_evidence(
            words=[word("I", offset_ms=0, duration_ms=200), word("would", offset_ms=1200)]
        )
    )
    continuous = rubric.parse_evidence(
        acoustic_evidence(
            words=[word("I", offset_ms=0, duration_ms=200), word("would", offset_ms=400)]
        )
    )
    untimed = rubric.parse_evidence(
        acoustic_evidence(
            words=[
                word("I", offset_ms=None, duration_ms=None),
                word("would", offset_ms=None, duration_ms=None),
            ]
        )
    )
    single = rubric.parse_evidence(acoustic_evidence(words=[word("I")]))

    assert paused.long_midclause_pause is True
    assert borderline.long_midclause_pause is False, "the pause is strictly longer than 1 s"
    assert continuous.long_midclause_pause is False
    assert untimed.long_midclause_pause is None
    assert single.long_midclause_pause is None


def test_an_anomalous_pause_comes_from_the_prosody_feedback() -> None:
    broken = rubric.parse_evidence(acoustic_evidence(unexpected_break=True))
    clean = rubric.parse_evidence(acoustic_evidence(unexpected_break=False))
    absent = rubric.parse_evidence(acoustic_evidence(prosody=None))

    assert broken.anomalous_pauses is True
    assert clean.anomalous_pauses is False
    assert absent.anomalous_pauses is None


def test_critical_pb_interference_is_any_recorded_deviation() -> None:
    assert rubric.parse_evidence(acoustic_evidence(deviations=[])).critical_pb_interference is False
    assert (
        rubric.parse_evidence(acoustic_evidence(deviations=[deviation()])).critical_pb_interference
        is True
    )


def test_the_evidence_travels_in_the_semantic_json_of_the_log() -> None:
    evidence = acoustic_evidence(
        words=[word("I", phonemes=[phoneme("aɪ", heard="a")])],
        deviations=[deviation()],
    )
    grading = rubric.evaluate_review(
        review_result=review_result(),
        transcript="I would push back on that deadline.",
        onset_latency_ms=2000,
        evidence=evidence,
    )
    payload = grading.as_semantic_json()

    assert payload["acoustic_evidence"] == evidence
    assert payload["rubric"]["table"] == rubric.CAPT_TABLE
    assert payload["rubric"]["matched"] == "default"
    assert payload["rubric"]["rating"] == 2
    assert payload["rubric"]["facts"]["critical_pb_interference"] is True
    assert payload["scores"]["pron_score"] == 95.0
    json.dumps(payload)  # the column is JSON, so the record must be serialisable


# --------------------------------------------------------------------------- #
# Policies of the rubric blocks (§3.6)
# --------------------------------------------------------------------------- #
def test_the_take_studio_trigger_comes_from_the_yaml() -> None:
    block = rubric.load_rubric()[rubric.STUDIO_BLOCK]
    opened = rubric.studio_plan(1)
    opened_hard = rubric.studio_plan(2)
    closed_good = rubric.studio_plan(3)
    closed_easy = rubric.studio_plan(4)

    assert opened["open_studio"] is True
    assert opened_hard["open_studio"] is True
    assert closed_good["open_studio"] is False
    assert closed_easy["open_studio"] is False
    assert opened["guide_speeds"] == block["guide_speeds"] == [0.75, 1.0]
    assert opened["target_score"] == block["target_score"] == 80
    assert opened["max_reps_per_passage"] == block["max_reps_per_passage"] == 8


def test_the_fsrs_hints_come_from_the_yaml() -> None:
    data = rubric.load_rubric()

    assert rubric.fsrs_policy(3) == data["fsrs_on_good"]
    assert rubric.fsrs_policy(4) == data["fsrs_on_easy"]
    assert rubric.fsrs_policy(1) == {}
    assert rubric.fsrs_policy(2) == {}


def test_the_take_studio_opens_for_an_again_rating() -> None:
    grading = rubric.evaluate_review(
        review_result=review_result(),
        transcript="I would push back on that deadline.",
        onset_latency_ms=2000,
        evidence=acoustic_evidence(accuracy=60.0, prosody=70.0),
    )

    assert grading.rating == 1
    assert grading.open_studio is True
    assert grading.as_semantic_json()["studio"]["open_studio"] is True


def test_the_closed_studio_does_not_open_for_good_or_easy() -> None:
    for accuracy, prosody, onset in (
        (85.0, 80.0, 2.0),  # good
        (95.0, 95.0, 1.0),  # easy
    ):
        grading = rubric.evaluate_review(
            review_result=review_result(),
            transcript="I would push back on that deadline.",
            onset_latency_ms=int(onset * 1000),
            evidence=acoustic_evidence(accuracy=accuracy, prosody=prosody),
        )
        assert grading.rating >= 3
        assert grading.open_studio is False


# --------------------------------------------------------------------------- #
# The YAML is the only source of the thresholds
# --------------------------------------------------------------------------- #
def test_the_capt_thresholds_come_from_the_yaml_not_from_python() -> None:
    custom = copy.deepcopy(rubric.load_rubric())
    custom["again"]["any_of"]["accuracy_lt"] = 70
    custom["easy"]["any_of"][0]["all_of"]["accuracy_gte"] = 95
    custom["hard"]["any_of"]["fillers_gte"] = 1

    assert rubric.evaluate_capt(capt_facts(accuracy=69.0)).key == "hard"  # canonical
    assert rubric.evaluate_capt(capt_facts(accuracy=69.0), rubric=custom).key == "again"
    assert rubric.evaluate_capt(capt_facts(accuracy=94.0, prosody=90.0), rubric=custom).key == (
        "good"
    )
    assert rubric.evaluate_capt(capt_facts(fillers=1), rubric=custom).key == "hard"


def test_the_fallback_thresholds_come_from_the_yaml_not_from_python() -> None:
    custom = copy.deepcopy(rubric.load_rubric())
    custom["fallback_without_capt"]["again"]["any_of"]["speech_onset_gt_s"] = 2.0

    grading = rubric.evaluate_review(
        review_result=review_result(),
        transcript="I would push back on that deadline.",
        onset_latency_ms=2500,
        rubric=custom,
    )
    canonical = rubric.evaluate_review(
        review_result=review_result(),
        transcript="I would push back on that deadline.",
        onset_latency_ms=2500,
    )

    assert grading.matched == "again"
    assert canonical.matched != "again"


def test_the_studio_and_fsrs_blocks_come_from_the_yaml_not_from_python() -> None:
    custom = copy.deepcopy(rubric.load_rubric())
    custom[rubric.STUDIO_BLOCK]["guide_speeds"] = [0.5, 0.75, 1.0]
    custom[rubric.STUDIO_BLOCK]["target_score"] = 90
    custom["fsrs_on_easy"]["boost_stability"] = False

    assert rubric.studio_plan(1, rubric=custom)["guide_speeds"] == [0.5, 0.75, 1.0]
    assert rubric.studio_plan(1, rubric=custom)["target_score"] == 90
    assert rubric.fsrs_policy(4, rubric=custom)["boost_stability"] is False


def test_an_injected_rubric_drives_the_whole_review_decision() -> None:
    custom = copy.deepcopy(rubric.load_rubric())
    custom[rubric.STUDIO_BLOCK]["open_studio"] = False

    grading = rubric.evaluate_review(
        review_result=review_result(),
        transcript="I would push back on that deadline.",
        onset_latency_ms=2000,
        evidence=acoustic_evidence(accuracy=60.0, prosody=70.0),
        rubric=custom,
    )

    assert grading.rating == 1
    assert grading.open_studio is False


def test_the_loader_refuses_a_yaml_that_lost_a_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    broken = copy.deepcopy(rubric.load_rubric())
    del broken["good"]
    patch_rubric_loader(monkeypatch, broken)

    with pytest.raises(rubric.RubricConfigError, match="good"):
        rubric.load_rubric()


def test_the_loader_refuses_a_yaml_with_an_invalid_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broken = copy.deepcopy(rubric.load_rubric())
    broken["default"] = "legendary"
    patch_rubric_loader(monkeypatch, broken)

    with pytest.raises(rubric.RubricConfigError, match="default"):
        rubric.load_rubric()


def test_the_loader_refuses_a_yaml_that_lost_a_fallback_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broken = copy.deepcopy(rubric.load_rubric())
    del broken["fallback_without_capt"]["hard"]
    patch_rubric_loader(monkeypatch, broken)

    with pytest.raises(rubric.RubricConfigError, match="fallback_without_capt"):
        rubric.load_rubric()


def test_unknown_facts_and_missing_tables_are_loud() -> None:
    unknown = copy.deepcopy(rubric.load_rubric())
    unknown["again"]["any_of"] = {"accuracy_bogus": 1}
    with pytest.raises(rubric.RubricConfigError, match="unknown fact"):
        rubric.evaluate_capt(capt_facts(), rubric=unknown)

    missing_default = {"precedence": ["again"], "default": "legendary", "again": {"any_of": {}}}
    with pytest.raises(rubric.RubricConfigError, match="default"):
        rubric.evaluate_capt(capt_facts(), rubric=missing_default)

    no_table = {"precedence": ["again"], "default": "hard"}
    with pytest.raises(rubric.RubricConfigError, match="again"):
        rubric.evaluate_capt(capt_facts(), rubric=no_table)
    with pytest.raises(rubric.RubricConfigError, match="fallback_without_capt"):
        rubric.fallback_decision(capt_facts(), rubric={})
    with pytest.raises(rubric.RubricConfigError, match="on_again_or_hard"):
        rubric.studio_plan(1, rubric={})


def test_a_malformed_between_rule_is_loud() -> None:
    one_bound = copy.deepcopy(rubric.load_rubric())
    one_bound["hard"]["any_of"]["accuracy_between"] = [65]
    with pytest.raises(rubric.RubricConfigError, match="two bounds"):
        rubric.evaluate_capt(capt_facts(accuracy=70.0), rubric=one_bound)

    bad_bound = copy.deepcopy(rubric.load_rubric())
    bad_bound["hard"]["any_of"]["accuracy_between"] = ["low", "high"]
    with pytest.raises(rubric.RubricConfigError, match="must be a number"):
        rubric.evaluate_capt(capt_facts(accuracy=70.0), rubric=bad_bound)


def test_a_malformed_studio_block_is_loud() -> None:
    blockless = copy.deepcopy(rubric.load_rubric())
    blockless.pop(rubric.STUDIO_BLOCK)
    with pytest.raises(rubric.RubricConfigError, match=rubric.STUDIO_BLOCK):
        rubric.studio_plan(1, rubric=blockless)

    broken = copy.deepcopy(rubric.load_rubric())
    broken[rubric.STUDIO_BLOCK]["guide_speeds"] = 0.75
    with pytest.raises(rubric.RubricConfigError, match="guide_speeds"):
        rubric.studio_plan(1, rubric=broken)


# --------------------------------------------------------------------------- #
# The review entry point validates its inputs
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("onset_latency_ms", [-1, 1.5, True, "1200"])
def test_a_bad_latency_is_refused(onset_latency_ms: Any) -> None:
    with pytest.raises(rubric.RubricInputError, match="onset_latency_ms"):
        rubric.evaluate_review(
            review_result=review_result(),
            transcript="I would push back.",
            onset_latency_ms=onset_latency_ms,
        )


@pytest.mark.parametrize("transcript", ["", "   ", "\n\t"])
def test_an_empty_transcript_is_refused(transcript: str) -> None:
    with pytest.raises(rubric.RubricInputError, match="transcript"):
        rubric.evaluate_review(
            review_result=review_result(),
            transcript=transcript,
            onset_latency_ms=1000,
        )


@pytest.mark.parametrize(
    "result",
    [
        None,
        [],
        "answer",
        {"target_structure_present": True},
        {"target_structure_present": "yes", "meaning_ok": True},
        {"target_structure_present": True, "meaning_ok": 1},
    ],
)
def test_a_review_result_outside_the_contract_is_refused(result: Any) -> None:
    with pytest.raises(rubric.RubricInputError):
        rubric.evaluate_review(
            review_result=result,
            transcript="I would push back.",
            onset_latency_ms=1000,
        )


# --------------------------------------------------------------------------- #
# The T5.1 seam of the route
# --------------------------------------------------------------------------- #
async def test_the_assessor_seam_wraps_the_t5_1_evaluate_take(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    async def fake_evaluate_take(audio: bytes, **kwargs: Any) -> Any:
        calls.append({"audio": audio, **kwargs})
        return SimpleNamespace(evidence={"engine": "azure", "words": []})

    monkeypatch.setattr(sync_takes, "evaluate_take", fake_evaluate_take)
    assessor = rubric.sync_takes_assessor(record=False, mode="scripted")

    evidence = await assessor(b"RIFF", "audio/wav", TARGET)

    assert evidence == {"engine": "azure", "words": []}
    assert calls == [
        {
            "audio": b"RIFF",
            "reference_text": TARGET,
            "mode": "scripted",
            "record": False,
        }
    ]


async def test_the_assessor_seam_defaults_to_a_recorded_scripted_take(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    async def fake_evaluate_take(audio: bytes, **kwargs: Any) -> Any:
        calls.append({"audio": audio, **kwargs})
        return SimpleNamespace(evidence={})

    monkeypatch.setattr(sync_takes, "evaluate_take", fake_evaluate_take)
    assessor = rubric.sync_takes_assessor()

    await assessor(b"wav", "audio/wav", TARGET)

    assert calls[0]["mode"] == "scripted"
    assert calls[0]["record"] is True


def test_the_capt_table_and_the_fallback_table_are_the_canonical_names() -> None:
    data = rubric.load_rubric()

    assert rubric.CAPT_TABLE not in data
    assert rubric.FALLBACK_TABLE in data
    assert rubric.STUDIO_BLOCK in data
    assert set(rubric.FSRS_BLOCK_BY_RATING.values()) <= set(data)


def test_the_seam_and_the_error_maps_are_exposed() -> None:
    assert "sync_takes_assessor" in rubric.__all__
    assert "evaluate_review" in rubric.__all__
    assert "CAPT_ERROR_CODES" in rubric.__all__
    assert rubric.AGAIN_OR_HARD == frozenset({1, 2})
    assert rubric.FSRS_BLOCK_BY_RATING == {3: "fsrs_on_good", 4: "fsrs_on_easy"}

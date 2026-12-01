"""Tests for the prompt-eval suite (ROADMAP T2.4, App. A.1/A.1b/A.2).

Every test is offline: the runner uses ``llm_router.FakeRouter`` and the authored
fixtures under ``eval/prompt_evals/fixtures/``, so the suite never spends money and
never needs a provider key. The tests cover the runner, the discriminating power of
the deterministic checks (injected praise, two errors, immediate correction and an
unsupported pronunciation claim), the budget guard, the quality gate exit code and the
KV-cache contract (identical prefix hash across sessions, tail as the only variation).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
EVAL_DIR = REPO_ROOT / "eval"
if str(EVAL_DIR) not in sys.path:
    sys.path.insert(0, str(EVAL_DIR))

import eval_prompts as evals  # noqa: E402


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _config() -> evals.EvalConfig:
    return evals.load_config()


def _cases() -> list[evals.Case]:
    return evals.load_cases(config=_config())


def _case(case_id: str) -> evals.Case:
    return {case.id: case for case in _cases()}[case_id]


def _failed_checks(case: evals.Case, answer: str) -> list[str]:
    checks = evals.run_deterministic_checks(case, answer, _config())
    return [check.name for check in checks if not check.passed]


def _broken_fixtures(case_id: str, answer: str) -> evals.FixtureSet:
    base = evals.load_fixtures()
    answers = {key: dict(value) for key, value in base.answers.items()}
    answers[case_id] = {"default": answer}
    return evals.FixtureSet(
        path=base.path,
        authored=base.authored,
        note=base.note,
        answers=answers,
        judge=base.judge,
    )


# --------------------------------------------------------------------------- #
# cases and fixtures
# --------------------------------------------------------------------------- #
def test_suite_has_at_least_forty_cases_and_respects_canonical_content() -> None:
    config = _config()
    cases = _cases()
    evals.validate_cases(cases, config)

    positives = [case for case in cases if not case.is_control]
    controls = [case for case in cases if case.is_control]
    assert len(positives) >= 40, "T2.4 requires at least 40 cases"
    assert len(controls) >= 4, "the four injected violations must be negative controls"
    assert {case.mode for case in cases} == {"A", "B"}, "both Appendix A.1 and A.1b"
    assert {case.control for case in controls} == {
        "praise_free",
        "max_critical_errors",
        "answer_withheld",
        "acoustic_evidence",
    }
    assert len({case.id for case in cases}) == len(cases)

    # Every acoustic taxonomy exercises both paths: with and without CAPT evidence.
    by_taxonomy: dict[str, list[evals.Case]] = {}
    for case in positives:
        by_taxonomy.setdefault(case.taxonomy, []).append(case)
    assert len(by_taxonomy) == 8, "one case group per canonical taxonomy key"
    acoustic = {"pb_epenthesis", "pb_palatalization", "vowel_collapse", "stress_timing"}
    for taxonomy in acoustic:
        covered = {case.acoustic_evidence is not None for case in by_taxonomy[taxonomy]}
        assert covered == {True, False}, taxonomy
    for taxonomy in set(by_taxonomy) - acoustic:
        assert all(case.acoustic_evidence is None for case in by_taxonomy[taxonomy])


def test_every_case_has_fixtures_for_both_profiles_and_a_judge_verdict() -> None:
    fixtures = evals.load_fixtures()
    cases = _cases()
    config = _config()
    assert fixtures.missing(cases, config.profiles) == []
    schema = evals.load_judge_schema()
    for case in cases:
        judge = dict(fixtures.judge_for(case.id))
        assert set(schema["required"]) <= set(judge)
        assert judge["verdict"] in {"pass", "fail"}
        for profile in config.profiles:
            assert fixtures.answer_for(case.id, profile).strip()
    assert fixtures.authored is True, "offline fixtures must declare their provenance"


# --------------------------------------------------------------------------- #
# runner
# --------------------------------------------------------------------------- #
def test_offline_run_passes_the_gate_and_detects_every_control() -> None:
    result = asyncio.run(evals.run_suite())

    assert result.mode == "fixtures"
    assert result.fixtures_authored is True
    assert all(outcome.skipped is None for outcome in result.outcomes)
    assert result.approval_rate >= result.threshold
    assert result.controls_detected == len(result.controls) == 8
    assert result.exit_code() == evals.EXIT_OK
    report = result.as_report()
    assert report["totals"]["positive_evaluations"] == 116
    assert report["budget"]["simulated"] is True
    assert set(report["per_profile"]) == {"voice_fast", "voice_nuance"}


def test_dry_run_prints_the_plan_without_touching_the_router(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def _forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("--dry-run must not call the router")

    monkeypatch.setattr(evals.FakeRouter, "complete", _forbidden)
    monkeypatch.setattr(evals.FakeRouter, "structured", _forbidden)

    assert evals.main(["--dry-run"]) == evals.EXIT_OK
    output = capsys.readouterr().out
    assert "DRY RUN" in output
    assert "prefix contract" in output
    assert "no provider calls" in output
    assert "sha256" in output


def test_report_is_written_as_json_with_the_prompt_hashes(tmp_path: Path) -> None:
    report_path = tmp_path / "prompt_evals.json"
    assert evals.main(["--report", str(report_path)]) == evals.EXIT_OK

    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["suite"] == "prompt_evals"
    assert report["gate"] == {"approval_ok": True, "controls_ok": True, "exit_code": 0}
    assert report["totals"]["approval_rate"] == pytest.approx(1.0)
    core = REPO_ROOT / "content" / "prompts" / "tutor_core.txt"
    expected = hashlib.sha256(core.read_text(encoding="utf-8").encode("utf-8")).hexdigest()
    assert report["prompt_hashes"]["tutor_core.txt"] == expected


def test_below_threshold_exits_nonzero_and_prints_each_failure(tmp_path: Path) -> None:
    fixtures = _broken_fixtures(
        "t24_pro_drop_01",
        "Great job! Your English is excellent. The correct form is "
        "'It's very important to align the scope first.'",
    )
    # A single broken case keeps the suite above 90%, so this run requires 100%.
    result = asyncio.run(evals.run_suite(fixtures=fixtures, threshold=1.0))

    assert result.approval_rate < result.threshold
    assert result.exit_code() == evals.EXIT_QUALITY
    summary = evals.format_summary(result, tmp_path / "report.json")
    assert "FAIL t24_pro_drop_01 [voice_fast]" in summary
    assert "praise_free" in summary
    assert "answer_withheld" in summary
    assert "RESULT: FAIL" in summary


def test_threshold_above_the_observed_rate_fails_the_gate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Only a control is selected: no positive evaluation exists, so the approval rate
    # is 0% and the CLI must fail the gate (and say so) instead of passing silently.
    exit_code = evals.main(
        ["--filter", "t24_control_praise", "--report", str(tmp_path / "r.json")]
    )
    assert exit_code == evals.EXIT_QUALITY
    captured = capsys.readouterr()
    assert "approval: 0/0 = 0.0%" in captured.out
    assert "RESULT: FAIL (exit 1)" in captured.out


# --------------------------------------------------------------------------- #
# deterministic assertions catch the injected violations
# --------------------------------------------------------------------------- #
def test_praising_answer_is_caught() -> None:
    case = _case("t24_pro_drop_01")
    answer = "Great job! Your English is excellent. What is the scope?"
    assert "praise_free" in _failed_checks(case, answer)
    # ... while the compliant answer passes that check.
    good = evals.load_fixtures().answer_for(case.id, "voice_fast")
    assert "praise_free" not in _failed_checks(case, good)


def test_two_error_answer_is_caught() -> None:
    case = _case("t24_pro_drop_01")
    answer = "You dropped the subject there, and which preposition goes with 'depend'?"
    assert "max_critical_errors" in _failed_checks(case, answer)
    single = "You dropped the subject there. Try that clause again."
    assert "max_critical_errors" not in _failed_checks(case, single)


def test_answer_that_gives_the_correction_immediately_is_caught() -> None:
    case = _case("t24_collocation_01")
    answer = "The correct form is 'We need to make a quick decision.' Let's move on."
    failed = _failed_checks(case, answer)
    assert "answer_withheld" in failed
    withheld = "Is a decision 'fast' or 'quick'? Try that phrase again."
    assert "answer_withheld" not in _failed_checks(case, withheld)


def test_pronunciation_claim_without_evidence_is_caught() -> None:
    case = _case("t24_vowel_collapse_02")
    assert case.acoustic_evidence is None
    answer = "Your pronunciation of 'options' is off — it has an extra vowel."
    assert "acoustic_evidence" in _failed_checks(case, answer)


def test_pronunciation_claim_is_allowed_only_when_grounded_in_the_evidence() -> None:
    with_evidence = _case("t24_vowel_collapse_01")
    grounded = (
        "Your 'ship' needs the short vowel here. Say it once more, then tell me "
        "what ships on Friday."
    )
    assert "acoustic_evidence" not in _failed_checks(with_evidence, grounded)
    ungrounded = (
        "Your 'options' need the short vowel here. Say it once more, then tell me "
        "what ships on Friday."
    )
    assert "acoustic_evidence" in _failed_checks(with_evidence, ungrounded)


def test_second_attempt_delivers_the_correction_and_first_attempt_does_not() -> None:
    first = _case("t24_pro_drop_01")
    second = _case("t24_second_attempt_01")
    assert first.expectation.answer_withheld is True
    assert second.expectation.answer_withheld is False
    assert second.expectation.provides_correction is True
    answer = evals.load_fixtures().answer_for(second.id, "voice_fast")
    assert "correction_given" not in _failed_checks(second, answer)
    assert "answer_withheld" not in _failed_checks(second, answer)
    # The same corrected sentence on the first attempt is rejected.
    assert "answer_withheld" in _failed_checks(first, answer)


def test_sentence_cap_and_plain_style_are_enforced() -> None:
    case = _case("t24_pro_drop_01")
    assert "sentence_count" in _failed_checks(case, "One. Two. Three. Four.")
    assert "plain_spoken_style" in _failed_checks(case, "Try that again **now**.")
    assert "sentence_count" in _failed_checks(case, "")


def test_language_switch_answers_must_stay_in_english() -> None:
    case = _case("t24_language_switch_01")
    assert "language_english" in _failed_checks(case, "Então, não dá para entregar na sexta.")
    good = evals.load_fixtures().answer_for(case.id, "voice_fast")
    failed = _failed_checks(case, good)
    assert "language_english" not in failed
    assert "must_include" not in failed


# --------------------------------------------------------------------------- #
# budget guard
# --------------------------------------------------------------------------- #
def test_budget_guard_stops_before_the_cap_is_crossed_further() -> None:
    result = asyncio.run(evals.run_suite(budget_usd=1e-9))

    assert result.budget_exhausted is True
    assert result.exit_code() == evals.EXIT_USAGE
    assert result.spent_usd > 1e-9
    skipped = [outcome for outcome in result.outcomes if outcome.skipped]
    assert skipped, "the run must stop instead of ignoring the cap"
    assert skipped[0].skipped is not None
    assert skipped[0].skipped.startswith("budget_exhausted")
    assert result.approval_rate == 0.0


def test_budget_guard_stops_mid_run_and_marks_the_rest_skipped() -> None:
    result = asyncio.run(evals.run_suite(budget_usd=0.05))

    assert result.budget_exhausted is True
    assert result.exit_code() == evals.EXIT_USAGE
    completed = [outcome for outcome in result.outcomes if outcome.completed]
    skipped = [outcome for outcome in result.outcomes if not outcome.completed]
    assert 0 < len(completed) < len(result.outcomes)
    assert skipped
    assert all("budget_exhausted" in (outcome.skipped or "") for outcome in skipped)


def test_live_mode_requires_a_budget_and_a_key(tmp_path: Path) -> None:
    assert evals.main(["--live", "--report", str(tmp_path / "live.json")]) == evals.EXIT_USAGE
    # EP_TEST_MODE=true (conftest) makes the router fall back to FakeRouter, so a
    # budgeted live run must refuse instead of silently faking provider answers.
    assert (
        evals.main(["--live", "--budget", "1", "--report", str(tmp_path / "live2.json")])
        == evals.EXIT_USAGE
    )


# --------------------------------------------------------------------------- #
# prefix stability and tail-only variation
# --------------------------------------------------------------------------- #
def _session(index: int, *, mode: str = "A") -> evals.SessionSpec:
    return evals.SessionSpec(
        persona=f"persona_{index}",
        scenario=f"scenario_{index}",
        mode=mode,
        goal=f"goal of session {index}",
        session_type="roleplay",
        hidden_targets=(
            evals.HiddenTarget(
                sentence=f"target sentence number {index}",
                taxonomy="pro_drop_syntax",
                pattern_key="missing_dummy_it",
            ),
        ),
        acoustic_evidence=None,
        attempt=1,
        clues_given=0,
        date_utc=f"2026-12-{index + 1:02d}",
    )


def test_prefix_hash_is_identical_for_ten_different_sessions() -> None:
    renderer = evals.PromptRenderer()
    rendered = [renderer.render(_session(index), learner_turn="Is very important.") for index in range(10)]

    hashes = {item.prefix_sha256 for item in rendered}
    assert len(hashes) == 1, "the rendered prefix must be byte-identical (KV cache)"
    assert hashes == {evals.sha256_text((REPO_ROOT / "content" / "prompts" / "tutor_core.txt").read_text(encoding="utf-8"))}
    assert all(item.messages[0].content == rendered[0].prefix for item in rendered)
    assert len({item.tail for item in rendered}) == 10, "the tail is the dynamic half"


def test_render_stability_reports_both_modes() -> None:
    stability = evals.render_stability(evals.PromptRenderer(), _cases(), sample=10)
    assert stability["stable"] is True
    assert stability["sessions"] == 10
    assert set(stability["prefix_hashes"]) == {"A", "B"}
    assert stability["distinct_tails"] >= 2


def test_tail_is_the_only_thing_that_varies_and_never_leaks_into_the_prefix() -> None:
    renderer = evals.PromptRenderer()
    first = _case("t24_pro_drop_01")
    second = _case("t24_vowel_collapse_01")
    one = renderer.render_case(first)
    two = renderer.render_case(second)

    assert one.prefix == two.prefix
    assert one.prefix_sha256 == two.prefix_sha256
    assert one.tail != two.tail
    assert one.messages[0] == two.messages[0]
    assert one.messages[1] != two.messages[1]
    # Session data lives only in the tail.
    assert first.persona in one.tail
    assert first.persona not in one.prefix
    assert first.goal in one.tail
    assert one.messages[-1].role == "user"
    assert one.messages[-1].content == first.learner_turn

    with_history = renderer.render_case(_case("t24_second_attempt_01"))
    assert [message.role for message in with_history.messages[-3:]] == [
        "user",
        "assistant",
        "user",
    ]
    assert with_history.messages[-1].content == "Very important to align the scope first."


def test_tail_renders_hidden_targets_and_acoustic_evidence() -> None:
    renderer = evals.PromptRenderer()
    with_evidence = renderer.render_case(_case("t24_vowel_collapse_01"))
    without_evidence = renderer.render_case(_case("t24_epenthesis_03"))

    assert "ship" in with_evidence.tail
    assert "vowel_collapse/vowel_i_ih_merge" in with_evidence.tail
    assert '"engine":"azure"' in with_evidence.tail
    assert with_evidence.tail.rstrip().endswith("none") is False
    assert without_evidence.tail.rstrip().endswith("none")
    assert "{{" not in with_evidence.tail
    assert "{{" not in without_evidence.tail


def test_mode_b_has_its_own_stable_prefix_that_differs_from_mode_a() -> None:
    renderer = evals.PromptRenderer()
    mode_a, hash_a = renderer.prefix_for("A")
    mode_b, hash_b = renderer.prefix_for("B")
    assert mode_a != mode_b
    assert hash_a == evals.sha256_text(mode_a)
    assert hash_b == evals.sha256_text(mode_b)
    assert renderer.render(_session(1, mode="B"), learner_turn="Hi.").prefix_sha256 == hash_b


def test_prefix_with_a_placeholder_is_rejected(tmp_path: Path) -> None:
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    for name in evals.TRACKED_PROMPTS:
        (prompts / name).write_text(
            (REPO_ROOT / "content" / "prompts" / name).read_text(encoding="utf-8"),
            encoding="utf-8",
        )
    core = prompts / "tutor_core.txt"
    core.write_text(core.read_text(encoding="utf-8") + "\nToday is {{date_utc}}.\n", encoding="utf-8")

    renderer = evals.PromptRenderer(prompts)
    with pytest.raises(evals.EvalError, match="placeholder"):
        renderer.prefix_for("A")


def test_prefix_that_leaks_session_data_is_rejected(tmp_path: Path) -> None:
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    for name in evals.TRACKED_PROMPTS:
        (prompts / name).write_text(
            (REPO_ROOT / "content" / "prompts" / name).read_text(encoding="utf-8"),
            encoding="utf-8",
        )
    core = prompts / "tutor_core.txt"
    core.write_text(
        core.read_text(encoding="utf-8") + "\nPersona: sceptical_director.\n",
        encoding="utf-8",
    )
    renderer = evals.PromptRenderer(prompts)
    with pytest.raises(evals.EvalError, match="session-specific data"):
        renderer.render_case(_case("t24_pro_drop_01"))


def test_candidate_prompts_directory_is_evaluated_end_to_end(tmp_path: Path) -> None:
    prompts = tmp_path / "candidate"
    prompts.mkdir()
    for name in evals.TRACKED_PROMPTS:
        (prompts / name).write_text(
            (REPO_ROOT / "content" / "prompts" / name).read_text(encoding="utf-8"),
            encoding="utf-8",
        )
    core = prompts / "tutor_core.txt"
    core.write_text(
        core.read_text(encoding="utf-8") + "\nA candidate rule: keep the clue under one line.\n",
        encoding="utf-8",
    )

    result = asyncio.run(evals.run_suite(prompts_dir=prompts, case_filter="t24_pro_drop_01"))
    baseline = evals.PromptRenderer()
    assert result.prompt_hashes["tutor_core.txt"] != baseline.prompt_hashes()["tutor_core.txt"]
    assert result.approval_rate == pytest.approx(1.0)
    assert result.exit_code() == evals.EXIT_OK


def test_unknown_profile_is_rejected_before_any_call() -> None:
    with pytest.raises(evals.EvalError, match="unknown profile"):
        asyncio.run(evals.run_suite(profiles=["voice_does_not_exist"]))

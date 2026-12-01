"""Golden-set contract tests (ROADMAP T1.2, §R4.3)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from eval.common import check_manifest, load_manifest  # noqa: E402
from eval.eval_capt import percentiles, score  # noqa: E402
from eval.eval_verbatim import error_preserved, filler_counts, filler_f1  # noqa: E402


def test_manifest_is_complete_and_covers_every_taxonomy() -> None:
    manifest = load_manifest()
    assert len(manifest.samples) == 30
    assert len(manifest.by_kind["baseline"]) == 10
    assert len(manifest.by_kind["deliberate_error"]) == 15
    assert len(manifest.by_kind["native_control"]) == 5
    assert manifest.taxonomy_coverage() == {
        "pb_epenthesis",
        "pb_palatalization",
        "vowel_collapse",
        "stress_timing",
        "pro_drop_syntax",
        "passive_overlap",
        "collocation_gap",
        "pragmatic_hedging",
    }
    assert check_manifest(manifest) == []


def test_every_sample_has_an_audio_file_and_a_unique_id() -> None:
    manifest = load_manifest()
    ids = [sample.id for sample in manifest.samples]
    assert len(ids) == len(set(ids))
    assert all(sample.audio.endswith(".wav") for sample in manifest.samples)
    assert all(sample.intended_text for sample in manifest.samples)


def test_syntactic_error_detection_is_honest() -> None:
    manifest = load_manifest()
    sample = next(item for item in manifest.samples if item.id == "d10")
    assert error_preserved(sample, "Is very important to align the timeline.") == [True]


def test_filler_f1_math() -> None:
    assert filler_f1({}, {}) == 0.0
    assert filler_f1({"um": 2}, {"um": 2}) == pytest.approx(1.0)
    # 1 hit, 1 false positive, 1 missed -> P=0.5, R=0.5, F1=0.5
    assert filler_f1({"um": 1, "like": 1}, {"um": 2}) == pytest.approx(0.5)
    assert filler_counts("Um, I was like, uh…") == {"um": 1, "like": 1, "uh": 1}


def test_capt_scoring_and_percentiles() -> None:
    manifest = load_manifest()
    findings = [{"sample_id": "d01", "taxonomy": "vowel_collapse", "word": "ship"}]
    result = score(findings, manifest)
    assert result["hits"] == 1
    assert result["detection_rate"] == pytest.approx(round(1 / result["annotated"], 4))
    assert percentiles([100, 200, 300, 400])["p50"] in {200.0, 300.0}
    assert percentiles([]) == {"p50": 0.0, "p95": 0.0}


@pytest.mark.parametrize(
    "script",
    ["eval/eval_verbatim.py", "eval/eval_capt.py", "eval/eval_latency.py"],
)
def test_evaluators_run_offline(script: str) -> None:
    result = subprocess.run(
        [sys.executable, script, "--dry-run"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "DRY RUN" in result.stdout or "preservation" in result.stdout

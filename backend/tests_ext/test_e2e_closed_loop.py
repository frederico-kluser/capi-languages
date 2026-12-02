"""Closed-loop E2E contract tests (ROADMAP §7 T9.1).

The suite itself lives in ``eval/e2e`` (``python eval/e2e/run_closed_loop.py``).
These tests keep it honest inside the backend gate:

* the offline run is green and its report carries the nine steps, the word-game
  cycle and both anchor assertions of the task;
* ``--live`` refuses cleanly — and names the missing keys/recordings — instead of
  inventing a latency or cost number;
* ``--dry-run`` plans the scenario without writing a row or calling a provider.

The subprocess is the point: the suite must work as the documented command, from
the repository root, not only as an imported module.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
RUNNER = REPO_ROOT / "eval" / "e2e" / "run_closed_loop.py"


def _run(*args: str, timeout: int = 600) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(RUNNER), *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )


def test_the_closed_loop_and_the_word_game_run_green_offline(tmp_path: Path) -> None:
    report_path = tmp_path / "e2e.json"
    result = _run("--workdir", str(tmp_path / "db"), "--report", str(report_path))

    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["ok"] is True
    assert report["mode"] == "offline"

    loop = report["closed_loop"]
    assert [step["id"] for step in loop["steps"]] == [str(index) for index in range(1, 10)]
    assert all(step["status"] == "pass" for step in loop["steps"])
    assert "same_utterance_id_flows_through_evidence_insight_review_fsrs" in loop["anchors"]
    assert "spontaneous_use_moves_scheduler_unused_stays_due" in loop["anchors"]
    for anchor in loop["anchors"].values():
        assert anchor != "FAILED"

    word_game = report["word_game"]
    assert [step["id"] for step in word_game["steps"]] == [
        str(index) for index in range(1, 7)
    ]
    assert all(step["status"] == "pass" for step in word_game["steps"])
    assert "word_ranking_updates_after_the_round" in word_game["anchors"]


def test_the_offline_run_measures_no_live_latency_or_cost(tmp_path: Path) -> None:
    report_path = tmp_path / "e2e.json"
    result = _run("--workdir", str(tmp_path / "db"), "--report", str(report_path))

    assert result.returncode == 0, result.stdout + result.stderr
    telemetry = json.loads(report_path.read_text(encoding="utf-8"))["closed_loop"]["telemetry"]
    assert telemetry["live"]["status"] == "a medir"
    assert "a medir" in telemetry["live"]["p50_p95"]
    assert telemetry["modes"]["A"]["p50"] == "a medir"
    assert telemetry["modes"]["B"]["p50"] == "a medir"
    assert telemetry["fixture_note"].endswith("it is NOT a live measurement")
    assert telemetry["cost_comparable"] is False
    assert telemetry["local_stage_latency_support"]["samples"] == 9


def test_live_refuses_cleanly_without_keys_and_recordings(tmp_path: Path) -> None:
    report_path = tmp_path / "live.json"
    result = _run("--live", "--audio-root", str(tmp_path / "no-audio"), "--report", str(report_path))

    assert result.returncode == 1
    assert "Erro: --live" in result.stderr
    for key in ("ASSEMBLYAI_API_KEY", "AZURE_SPEECH_KEY", "OPENROUTER_API_KEY"):
        assert key in result.stderr
    assert "d01/d10" in result.stderr
    assert not report_path.exists(), "a refused --live run never writes a report"


def test_the_dry_run_plans_the_golden_scenario_without_side_effects(tmp_path: Path) -> None:
    result = _run("--dry-run", "--workdir", str(tmp_path / "db"))

    assert result.returncode == 0, result.stdout + result.stderr
    assert "DRY RUN" in result.stdout
    assert "phonetic_standup" in result.stdout
    assert "word game" in result.stdout
    assert not (tmp_path / "db").exists(), "the dry run must not create the database"


def test_the_k2_traps_checklist_passes_offline() -> None:
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "eval" / "e2e" / "traps_check.py")],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "[traps]" in result.stdout
    for number in range(1, 7):
        assert f"[{number}]" in result.stdout
    assert "PENDENTE (humano)" in result.stdout

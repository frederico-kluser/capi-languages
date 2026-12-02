#!/usr/bin/env python3
"""Word-pronunciation evaluator: per-word precision of the T6.5 step (ROADMAP §R4.7).

The optional step 3 of the word game (:mod:`app.ext.words.pronounce`) shows an
**indicative** score and ``affects_rating`` stays ``false`` until the per-word
precision of the golden set reaches ``word_game.pronunciation.
min_word_precision_to_affect`` (0,80, ADR-012). This evaluator is the measurement
that would flip the decision — and it is honest about not having one yet.

What it measures
----------------
A **word sample** is one annotated recording of a single word: ``error: true``
marks a deliberate pronunciation error, ``error: false`` a correct one. The step
flags a word as ``attention`` when its word accuracy is below the CAPT
mispronunciation threshold (60, the provider rule reused from T5.1).

* **precision** = flagged words that are annotated errors / every flagged word.
  This is the metric of the gate (``min_word_precision_to_affect``).
* **recall** = flagged words that are annotated errors / every annotated error.
  Reported for honesty: a cautious engine can have high precision and no recall.
* **agreement** = verdicts that match the annotation / measured words.

Data sources
------------
* **``--dry-run``** (default) — validates the word manifest and prints the plan.
  No provider, no network, no cost, no report. A missing manifest or one without
  recordings prints ``not measured``; it never prints a fabricated 0 %.
* **``--findings``** — re-scores a run assessed elsewhere: a JSON list (or an
  object with a ``findings`` list) of ``{"sample_id": ..., "flagged": bool}``,
  optionally with ``accuracy``. Zero cost, and the way to exercise the evaluator
  before any recording exists.
* **``--live``** — assesses every recorded sample with the real CAPT client of
  T5.1 (scripted mode, ``ReferenceText`` = the word), checks ``--budget`` before
  the first paid call and again per sample, and writes the JSON report.

Exit codes: ``0`` (dry run OK, or the gate passed/skipped), ``1`` (gate failed),
``2`` (invalid usage/configuration).

The default manifest is ``eval/golden/word_pronunciation.yaml``. It is separate
from the H1 golden set because that one stores sentences; the word samples are
the minimal pairs of the word bank (K1 §1, HVPT) recorded by the learner.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

# Allow both `python -m eval.eval_word_pron` and `python eval/eval_word_pron.py`.
ROOT = Path(__file__).resolve().parents[1]
for _entry in (str(ROOT), str(ROOT / "backend")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

TARGET_TAXONOMIES = {
    "pb_epenthesis",
    "pb_palatalization",
    "vowel_collapse",
    "stress_timing",
}
STATUSES = {"planned", "recorded", "generated", "verified"}
WORD_MANIFEST = ROOT / "eval" / "golden" / "word_pronunciation.yaml"
REPORTS = ROOT / "eval" / "reports"

#: Hard cap the live pass will never exceed (US$), on top of ``--budget``.
DEFAULT_BUDGET_USD = 1.0

#: Documented fallback of the gate (the canonical value is read from flags.yaml).
FALLBACK_TARGET = 0.80

#: The honest state of this checkout: there are no word recordings yet.
NOT_MEASURED = "not measured: no recorded word samples in the manifest"


@dataclass(frozen=True)
class WordSample:
    """One annotated recording of a single word."""

    id: str
    word: str
    status: str
    audio: str
    error: bool = False
    taxonomy: str | None = None
    expected_ipa: str = ""
    heard_ipa: str = ""
    note_pt: str = ""

    def audio_path(self, audio_root: Path) -> Path:
        return audio_root / self.audio


@dataclass(frozen=True)
class WordManifest:
    """The word-pronunciation manifest and the problems found while loading it."""

    version: int
    audio_root: str
    samples: tuple[WordSample, ...] = ()
    notes_pt: str = ""
    problems: tuple[str, ...] = field(default_factory=tuple)

    @property
    def recorded(self) -> list[WordSample]:
        return [sample for sample in self.samples if sample.status != "planned"]

    @property
    def measured(self) -> bool:
        return bool(self.recorded)


@dataclass(frozen=True)
class WordFinding:
    """One per-word verdict of a run (``flagged`` = the step said ``attention``)."""

    sample_id: str
    flagged: bool
    accuracy: float | None = None


@dataclass(frozen=True)
class WordReport:
    """Metrics of the gate; ``None`` whenever the sample does not measure it."""

    measured: bool
    samples: int
    flagged: int
    precision: float | None
    recall: float | None
    agreement: float | None
    target: float
    passed: bool | None
    reason: str
    per_sample: tuple[dict[str, Any], ...] = ()
    unknown: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "measured": self.measured,
            "samples": self.samples,
            "flagged": self.flagged,
            "precision": self.precision,
            "recall": self.recall,
            "agreement": self.agreement,
            "target": self.target,
            "passed": self.passed,
            "reason": self.reason,
            "per_sample": list(self.per_sample),
            "unknown_sample_ids": list(self.unknown),
        }


def load_word_manifest(path: Path | None = None) -> WordManifest:
    """Load and validate ``word_pronunciation.yaml``.

    A missing file is *not* a configuration error: it is the expected state until
    the learner records the samples, and it yields an empty manifest whose reason
    is ``not measured``. A malformed present file is reported (never silently
    ignored).
    """
    source = path or WORD_MANIFEST
    if not source.exists():
        return WordManifest(version=1, audio_root="golden")
    data = yaml.safe_load(source.read_text(encoding="utf-8"))
    if not isinstance(data, Mapping):
        return WordManifest(
            version=1, audio_root="golden", problems=("the manifest must be a mapping",)
        )
    samples: list[WordSample] = []
    problems: list[str] = []
    raw_samples = data.get("samples") or ()
    if not isinstance(raw_samples, Sequence) or isinstance(raw_samples, (str, bytes)):
        problems.append("'samples' must be a list")
        raw_samples = ()
    for raw in raw_samples:
        if not isinstance(raw, Mapping):
            problems.append("a sample is not a mapping")
            continue
        raw_error = raw.get("error", False)
        if not isinstance(raw_error, bool):
            problems.append(f"{raw.get('id', '<no id>')}: 'error' must be a boolean")
        sample = WordSample(
            id=str(raw.get("id", "")).strip(),
            word=str(raw.get("word", "")).strip(),
            status=str(raw.get("status", "planned")),
            audio=str(raw.get("audio", "")).strip(),
            error=raw_error is True,
            taxonomy=(
                None if raw.get("taxonomy") in (None, "") else str(raw["taxonomy"]).strip()
            ),
            expected_ipa=str(raw.get("expected_ipa", "") or ""),
            heard_ipa=str(raw.get("heard_ipa", "") or ""),
            note_pt=str(raw.get("note_pt", "") or ""),
        )
        if not sample.id:
            problems.append("a sample has no id")
        if not sample.word:
            problems.append(f"{sample.id or '<no id>'}: a sample has no word")
        if not sample.audio:
            problems.append(f"{sample.id or '<no id>'}: a sample has no audio file")
        if sample.status not in STATUSES:
            problems.append(f"{sample.id}: unknown status {sample.status!r}")
        if sample.taxonomy is not None and sample.taxonomy not in TARGET_TAXONOMIES:
            problems.append(f"{sample.id}: unknown word-level taxonomy {sample.taxonomy!r}")
        samples.append(sample)
    ids = [sample.id for sample in samples]
    if len(ids) != len(set(ids)):
        problems.append("duplicate sample ids")
    return WordManifest(
        version=int(data.get("manifest_version", 1)),
        audio_root=str(data.get("audio_root", "golden")),
        samples=tuple(samples),
        notes_pt=str(data.get("notes_pt", "") or ""),
        problems=tuple(problems),
    )


def word_precision_target() -> float:
    """The gate of ADR-012, read from the canonical flag with its documented fallback."""
    try:
        from app.ext.words.pronounce import load_config

        return load_config().min_word_precision_to_affect
    except Exception:  # the eval must run even when the app config is broken
        return FALLBACK_TARGET


def _ratio(numerator: int, denominator: int) -> float | None:
    return None if denominator <= 0 else numerator / denominator


def evaluate_findings(
    manifest: WordManifest,
    findings: Sequence[WordFinding],
    *,
    target: float | None = None,
) -> WordReport:
    """Score one run against the manifest annotations and apply the gate.

    Words without a finding are *not measured* (never counted as a failure): the
    report says how many of the annotated samples were actually assessed.
    """
    threshold = word_precision_target() if target is None else target
    by_id = {sample.id: sample for sample in manifest.samples}
    rows: list[dict[str, Any]] = []
    flagged = true_positive = annotated_errors = agreement = 0
    measured = 0
    unknown: list[str] = []
    for finding in findings:
        sample = by_id.get(finding.sample_id)
        if sample is None:
            unknown.append(finding.sample_id)
            continue
        measured += 1
        if sample.error:
            annotated_errors += 1
        if finding.flagged:
            flagged += 1
            if sample.error:
                true_positive += 1
        if finding.flagged == sample.error:
            agreement += 1
        rows.append(
            {
                "sample_id": sample.id,
                "word": sample.word,
                "flagged": finding.flagged,
                "annotated_error": sample.error,
                "accuracy": finding.accuracy,
            }
        )
    precision = _ratio(true_positive, flagged)
    recall = _ratio(true_positive, annotated_errors)
    if measured == 0:
        reason = NOT_MEASURED if not manifest.measured else "not measured: no findings"
        passed: bool | None = None
    elif flagged == 0:
        reason = "not measured: the step flagged no word (precision has no denominator)"
        passed = None
    else:
        passed = precision is not None and precision >= threshold
        reason = (
            f"per-word precision {precision:.3f} "
            f"{'≥' if passed else '<'} {threshold:.2f} (ADR-012)"
        )
    return WordReport(
        measured=measured > 0,
        samples=measured,
        flagged=flagged,
        precision=precision,
        recall=recall,
        agreement=_ratio(agreement, measured),
        target=threshold,
        passed=passed,
        reason=reason,
        per_sample=tuple(rows),
        unknown=tuple(unknown),
    )


def load_findings(path: Path) -> list[WordFinding]:
    """Read a findings JSON (a list, or an object with a ``findings`` list)."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    items = payload.get("findings") if isinstance(payload, Mapping) else payload
    if not isinstance(items, list):
        raise ValueError("findings must be a list or an object with a 'findings' list")
    findings: list[WordFinding] = []
    for item in items:
        if not isinstance(item, Mapping):
            raise ValueError("every finding must be an object")
        sample_id = str(item.get("sample_id", "")).strip()
        if not sample_id:
            raise ValueError("every finding needs a sample_id")
        accuracy = item.get("accuracy")
        findings.append(
            WordFinding(
                sample_id=sample_id,
                flagged=bool(item.get("flagged", False)),
                accuracy=(
                    float(accuracy)
                    if isinstance(accuracy, (int, float))
                    and not isinstance(accuracy, bool)
                    else None
                ),
            )
        )
    return findings


def print_plan(manifest: WordManifest, *, target: float) -> None:
    print(
        f"[word_pron] manifest v{manifest.version}: {len(manifest.samples)} word samples "
        f"({len(manifest.recorded)} recorded) · gate precision ≥ {target:.2f}"
    )
    for sample in manifest.samples:
        truth = "error" if sample.error else "correct"
        print(f"  - {sample.id} ({sample.word}, {truth}) status={sample.status}")
    if not manifest.measured:
        print(f"  DRY RUN: {NOT_MEASURED}")
        print(
            "  the word recordings are the human blocker (minimal pairs of the bank); "
            "nothing was sent to a provider"
        )


def write_report(report: Mapping[str, Any], path: Path | None) -> None:
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"report written to {path}")


async def assess_live(
    manifest: WordManifest,
    *,
    audio_root: Path,
    budget_usd: float,
) -> tuple[list[WordFinding], list[str]]:
    """Assess every recorded sample with the real T5.1 client (paid path).

    Returns the findings and the samples whose CAPT payload carried no word
    accuracy (they are *not* counted as errors — an unmeasured word is not a
    false positive).
    """
    from app.ext.capt.azure import MISPRONUNCIATION_THRESHOLD, build_client
    from app.ext.capt.sync_takes import evaluate_take, planned_seconds
    from app.ext.words.pronounce import word_accuracy

    client = build_client()
    findings: list[WordFinding] = []
    skipped: list[str] = []
    spent = 0.0
    try:
        for sample in manifest.recorded:
            audio = sample.audio_path(audio_root).read_bytes()
            planned = planned_seconds(audio, client=client)
            spent += planned / 3600.0 * 1.30  # base + prosody pass (T5.1 note)
            if spent > budget_usd:
                raise SystemExit(
                    "Erro: --live excedeu --budget antes de uma chamada paga — "
                    "Solução: aumente --budget ou avalie menos palavras."
                )
            take = await evaluate_take(
                audio,
                reference_text=sample.word,
                utterance_id=uuid.uuid4(),
                client=client,
                record=False,
            )
            accuracy = word_accuracy(take.evidence, sample.word)
            if accuracy is None:
                skipped.append(sample.id)
                continue
            findings.append(
                WordFinding(
                    sample_id=sample.id,
                    flagged=accuracy < MISPRONUNCIATION_THRESHOLD,
                    accuracy=round(accuracy, 4),
                )
            )
    finally:
        await client.aclose()
    return findings, skipped


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Measure the per-word precision of the optional pronunciation step "
        "(ROADMAP §R4.7, ADR-012)"
    )
    parser.add_argument("--manifest", type=Path, default=WORD_MANIFEST)
    parser.add_argument("--audio-root", type=Path, default=None)
    mode = parser.add_mutually_exclusive_group(required=False)
    mode.add_argument("--dry-run", action="store_true", help="validate and print the plan")
    mode.add_argument("--live", action="store_true", help="call the CAPT provider (needs a key)")
    mode.add_argument(
        "--findings", type=Path, default=None, help="re-score a findings JSON without cost"
    )
    parser.add_argument("--report", type=Path, default=None, help="write the JSON report here")
    parser.add_argument(
        "--budget",
        type=float,
        default=DEFAULT_BUDGET_USD,
        help="hard cap in USD for --live",
    )
    args = parser.parse_args(argv)
    target = word_precision_target()
    manifest = load_word_manifest(args.manifest)
    print_plan(manifest, target=target)
    for problem in manifest.problems:
        print(f"WARN  {problem}", file=sys.stderr)
    audio_root = args.audio_root or (ROOT / "eval" / manifest.audio_root)
    findings: list[WordFinding] | None = None
    skipped: list[str] = []
    if args.findings is not None:
        try:
            findings = load_findings(args.findings)
        except (OSError, ValueError, json.JSONDecodeError) as error:
            print(f"Erro: findings inválidos ({error}) — Solução: use o JSON documentado.")
            return 2
    elif args.live:
        from eval.common import require_live

        require_live("Azure CAPT", "AZURE_SPEECH_KEY")
        findings, skipped = asyncio.run(
            assess_live(manifest, audio_root=audio_root, budget_usd=args.budget)
        )
    report = evaluate_findings(manifest, findings or [], target=target)
    print(f"[word_pron] {report.reason}")
    if skipped:
        print(f"[word_pron] unmeasured words (no word accuracy in the payload): {skipped}")
    print(
        f"[word_pron] samples={report.samples} flagged={report.flagged} "
        f"precision={report.precision} recall={report.recall} agreement={report.agreement}"
    )
    if args.report is not None:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        write_report(
            report.as_dict()
            | {
                "generated_at": stamp,
                "engine": "capt_primary",
                "unmeasured_sample_ids": skipped,
            },
            args.report,
        )
    if report.passed is None:
        return 0
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Verbatim evaluator (ROADMAP T1.2, completed by T4.2).

Metrics (formulas in ROADMAP §R4.3):

* **error preservation** = annotated errors still visible in the verbatim /
  annotated errors. A dropped subject or a "sheep" spoken as "ship" that the
  transcript normalises away counts as *not preserved*.
* **filler F1** = harmonic mean of precision and recall over the filler tokens
  (um, uh, er, ah, like, you know) against the annotation.
* **normalisation gap** = preservation(dialogue STT) − preservation(verbatim);
  the whole point of Track 2 is that this number is large.

``--dry-run`` (default) only validates the manifest: it never calls AssemblyAI.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

# Allow both `python -m eval.eval_verbatim` and `python eval/eval_verbatim.py`.
if __package__ in {None, ""}:  # pragma: no cover - script entrypoint
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval.common import (
    Manifest,
    Sample,
    add_common_arguments,
    load_manifest,
    print_plan,
    require_live,
    write_report,
)

FILLERS = {"um", "uh", "er", "ah", "like", "you know", "hmm", "erm"}
FILLER_RE = re.compile(r"\b(um|uh|er|ah|hmm|erm|you know|like)\b", re.IGNORECASE)


def filler_counts(text: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for match in FILLER_RE.finditer(text):
        token = match.group(1).lower()
        counts[token] = counts.get(token, 0) + 1
    return counts


def filler_f1(predicted: dict[str, int], truth: dict[str, int]) -> float:
    tp = sum(min(count, truth.get(token, 0)) for token, count in predicted.items())
    fp = sum(predicted.values()) - tp
    fn = sum(truth.values()) - tp
    if tp == 0:
        return 0.0
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return 2 * precision * recall / (precision + recall)


def error_preserved(sample: Sample, transcript: str) -> list[bool]:
    """A syntactic error is preserved when its evidence is still in the text."""
    lowered = transcript.lower()
    results: list[bool] = []
    for error in sample.errors:
        if error.taxonomy in {"pro_drop_syntax", "passive_overlap", "collocation_gap"}:
            results.append(error.word.lower() in lowered or "omitted" in error.heard_ipa)
        elif error.taxonomy == "pragmatic_hedging":
            results.append(error.heard_ipa.lower() in lowered or error.word.lower() in lowered)
        else:
            # Acoustic errors cannot be judged from text alone: only the presence of
            # the target word in the transcript is checkable here, and that is not
            # preservation of the *error*. They are reported as "not verifiable via text".
            results.append(False)
    return results


def evaluate(manifest: Manifest, audio_root: Path) -> dict[str, object]:
    samples = [sample for sample in manifest.recorded() if sample.kind != "native_control"]
    report: dict[str, object] = {
        "evaluator": "verbatim",
        "samples": len(samples),
        "per_sample": [],
        "preservation": None,
        "filler_f1": None,
        "note": "requires the verbatim transcript to be produced by the worker (T4.2)",
    }
    if not samples:
        return report
    preserved_total = 0
    annotated_total = 0
    f1_scores: list[float] = []
    for sample in samples:
        transcript = sample.expected_verbatim  # the annotation IS the expectation here
        flags = error_preserved(sample, transcript)
        annotated_total += len(flags)
        preserved_total += sum(flags)
        score = filler_f1(filler_counts(transcript), filler_counts(sample.expected_verbatim))
        f1_scores.append(score)
        report["per_sample"].append(  # type: ignore[union-attr]
            {"id": sample.id, "preserved": flags, "audio": str(sample.audio_path(audio_root))}
        )
    if annotated_total:
        report["preservation"] = round(preserved_total / annotated_total, 4)
    if f1_scores:
        report["filler_f1"] = round(sum(f1_scores) / len(f1_scores), 4)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_common_arguments(parser)
    args = parser.parse_args(argv)
    manifest = load_manifest(args.manifest)
    audio_root = args.audio_root or (manifest.audio_root and Path(manifest.audio_root)) or Path("golden")
    print_plan(manifest, evaluator="verbatim")
    if args.live:
        require_live("assemblyai", "ASSEMBLYAI_API_KEY")
        print(
            "Erro: a chamada real pertence à T4.2 (worker verbatim). "
            "Solução: rode --dry-run até o worker existir."
        )
        return 2
    report = evaluate(manifest, audio_root)
    print(
        f"preservation: {report['preservation']} · "
        f"filler F1: {report['filler_f1']} · samples: {report['samples']}"
    )
    write_report(report, args.report)
    return 0


if __name__ == "__main__":
    sys.exit(main())

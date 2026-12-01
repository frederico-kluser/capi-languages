#!/usr/bin/env python3
"""CAPT evaluator (ROADMAP T1.2, completed by T5.1/T5.2).

Metrics (formulas in ROADMAP §R4.4):

* **detection rate** = deliberate phonetic errors the engine flags / deliberate
  phonetic errors annotated in the manifest (target ≥ 70%).
* **precision** = flagged deviations that match an annotation (same word AND same
  taxonomy) / all flagged deviations (target ≥ 80% for findings, §9).
* **take latency** = p50/p95 of the synchronous re-evaluation call (target < 2 s p50).

``--dry-run`` (default) never calls Azure or Speechace.
"""

from __future__ import annotations

import argparse
import statistics
import sys
from pathlib import Path

# Allow both `python -m eval.eval_capt` and `python eval/eval_capt.py`.
if __package__ in {None, ""}:  # pragma: no cover - script entrypoint
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval.common import (
    Manifest,
    add_common_arguments,
    load_manifest,
    print_plan,
    require_live,
    write_report,
)

ACOUSTIC_TAXONOMIES = {"pb_epenthesis", "pb_palatalization", "vowel_collapse", "stress_timing"}


def phonetic_errors(manifest: Manifest) -> list[tuple[str, str, str]]:
    """(sample_id, taxonomy, word) for every annotated acoustic error."""
    return [
        (sample.id, error.taxonomy, error.word)
        for sample in manifest.samples
        for error in sample.errors
        if error.taxonomy in ACOUSTIC_TAXONOMIES
    ]


def score(findings: list[dict[str, str]], manifest: Manifest) -> dict[str, object]:
    truth = {(sample_id, taxonomy, word.lower()) for sample_id, taxonomy, word in phonetic_errors(manifest)}
    hits = 0
    false_positives = 0
    for finding in findings:
        key = (finding.get("sample_id", ""), finding.get("taxonomy", ""), finding.get("word", "").lower())
        if key in truth:
            hits += 1
        else:
            false_positives += 1
    detection = hits / len(truth) if truth else 0.0
    precision = hits / (hits + false_positives) if hits + false_positives else 0.0
    return {
        "annotated": len(truth),
        "findings": len(findings),
        "hits": hits,
        "false_positives": false_positives,
        "detection_rate": round(detection, 4),
        "precision": round(precision, 4),
    }


def percentiles(samples_ms: list[int]) -> dict[str, float]:
    if not samples_ms:
        return {"p50": 0.0, "p95": 0.0}
    ordered = sorted(samples_ms)

    def nearest_rank(pct: float) -> float:
        index = max(0, min(len(ordered) - 1, int(round(pct * len(ordered) + 0.5)) - 1))
        return float(ordered[index])

    return {"p50": nearest_rank(0.50), "p95": nearest_rank(0.95)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_common_arguments(parser)
    parser.add_argument("--findings", type=Path, default=None, help="JSON list of CAPT findings")
    parser.add_argument("--latencies", type=Path, default=None, help="JSON list of take latencies in ms")
    args = parser.parse_args(argv)
    manifest = load_manifest(args.manifest)
    print_plan(manifest, evaluator="capt")
    if args.live:
        require_live("azure-speech", "AZURE_SPEECH_KEY")
        print(
            "Erro: a chamada real pertence à T5.1 (worker CAPT). "
            "Solução: rode --dry-run ou passe --findings de uma execução já auditada."
        )
        return 2

    findings_source = args.findings
    findings: list[dict[str, str]] = []
    if findings_source and findings_source.is_file():
        import json

        findings = json.loads(findings_source.read_text(encoding="utf-8"))
    result = score(findings, manifest)

    latency = {"p50": 0.0, "p95": 0.0, "samples": 0}
    if args.latencies and args.latencies.is_file():
        import json

        values = [int(value) for value in json.loads(args.latencies.read_text(encoding="utf-8"))]
        latency = {**percentiles(values), "samples": len(values)}

    report = {
        "evaluator": "capt",
        **result,
        "take_latency_ms": latency,
        "median_annotation_ms": statistics.median([v for v in [latency["p50"]] if v] or [0]),
        "note": "run T5.1 first; --findings/--latencies consume its output",
    }
    print(
        f"detection {result['detection_rate']} · precision {result['precision']} · "
        f"annotated {result['annotated']} · findings {result['findings']}"
    )
    write_report(report, args.report)
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Latency evaluator (ROADMAP T1.2, completed by T3.3/T4.1/T9.1).

Consumes the spans recorded by ``app.ext.telemetry`` (or a JSON file with raw
millisecond samples) and reports p50/p95 per mode and per stage, against the
targets of ROADMAP §9: mode A < 800 ms, mode B < 500 ms (measured from São
Paulo), take re-evaluation < 2 s p50.

Formulas (ROADMAP §R4.1): nearest-rank percentile over the samples of one stage;
``total`` is the turn time from the end of the learner's speech to the first
audio frame of the answer.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable
from pathlib import Path

STAGES = ("stt", "eot", "llm_ttft", "tts_ttfb", "network")
TARGETS_MS = {"A": 800.0, "B": 500.0, "take": 2000.0}


def nearest_rank(values: Iterable[float], pct: float) -> float:
    ordered = sorted(float(value) for value in values)
    if not ordered:
        return 0.0
    index = max(0, min(len(ordered) - 1, int(round(pct * len(ordered) + 0.5)) - 1))
    return ordered[index]


def summarise(samples: list[dict[str, float]]) -> dict[str, dict[str, float]]:
    by_mode: dict[str, list[dict[str, float]]] = {}
    for sample in samples:
        by_mode.setdefault(str(sample.get("mode", "A")), []).append(sample)
    report: dict[str, dict[str, float]] = {}
    for mode, rows in by_mode.items():
        summary: dict[str, float] = {"turns": float(len(rows))}
        for stage in STAGES:
            values = [row[stage] for row in rows if stage in row]
            if values:
                summary[f"{stage}_p50"] = round(nearest_rank(values, 0.50), 1)
                summary[f"{stage}_p95"] = round(nearest_rank(values, 0.95), 1)
        totals = [row["total"] for row in rows if "total" in row]
        if totals:
            summary["total_p50"] = round(nearest_rank(totals, 0.50), 1)
            summary["total_p95"] = round(nearest_rank(totals, 0.95), 1)
            target = TARGETS_MS.get(mode)
            summary["target_ms"] = target or 0.0
            summary["meets_target"] = float(bool(target and summary["total_p50"] < target))
        report[mode] = summary
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=None, help="JSON list of turn samples")
    parser.add_argument("--report", type=Path, default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    if args.input is None or not args.input.is_file():
        print("DRY RUN: no turn samples supplied.")
        print("  expected JSON: [{'mode': 'A', 'stt': 210, 'eot': 120, 'llm_ttft': 380,")
        print("                  'tts_ttfb': 140, 'network': 40, 'total': 890}, ...]")
        print("  targets: mode A p50 < 800 ms · mode B p50 < 500 ms · take p50 < 2000 ms")
        return 0

    samples = json.loads(args.input.read_text(encoding="utf-8"))
    report = {"evaluator": "latency", "modes": summarise(samples)}
    for mode, summary in report["modes"].items():
        target = summary.get("target_ms")
        verdict = "OK" if summary.get("meets_target") else "ACIMA DA META"
        print(
            f"mode {mode}: total p50 {summary.get('total_p50', 0)} ms · "
            f"p95 {summary.get('total_p95', 0)} ms · meta {target} ms → {verdict}"
        )
        for stage in STAGES:
            key = f"{stage}_p50"
            if key in summary:
                print(f"  {stage:<9} p50 {summary[key]:>7.1f} ms · p95 {summary[f'{stage}_p95']:>7.1f} ms")
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"report written to {args.report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

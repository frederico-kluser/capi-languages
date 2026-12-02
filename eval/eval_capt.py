#!/usr/bin/env python3
"""CAPT evaluator: Azure pronunciation assessment on the golden set (T1.2, T5.1).

Metrics (formulas in ROADMAP §R4.3/§R4.4):

* **detection rate** = deliberate phonetic errors the engine flags / deliberate
  phonetic errors annotated in the manifest (target **≥ 70%**, T5.1).
* **precision** = flagged deviations that match an annotation (same *word* AND
  same *taxonomy*) / all flagged deviations (target ≥ 80% for findings, §9; it is
  reported but does not gate T5.1).
* **take latency** = p50/p95 of the synchronous re-evaluation call
  (:mod:`app.ext.capt.sync_takes`; target **< 2 s p50**).

Data sources
------------
The audio is not versioned (``eval/golden/manifest.yaml`` only).  Three modes:

* **``--dry-run``** (default) — validates the manifest and prints the plan.  No
  provider, no network, no cost.
* **``--findings`` / ``--latencies``** — score a CAPT run made earlier: a JSON
  list of findings (``{"sample_id", "taxonomy", "word"}``, also accepted wrapped in
  a report under ``findings``) and a JSON list of take latencies in ms.  Zero cost.
* **``--live``** — assesses every recorded, assessable sample with the real Azure
  client, checks the ``--budget`` **before** the first call and again before every
  sample, writes the JSON report to ``eval/reports/`` and returns the gate.

The live pass is *scripted* (``ReferenceText`` = the sample's ``intended_text``)
and uses the client of T5.1: the plan locale (``en-GB``) plus the en-US prosody
pass of ADR-019, so the cost estimate counts both passes.

Exit codes: ``0`` (dry run OK, or the gate passed/skipped), ``1`` gate failed,
``2`` invalid usage/configuration.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

# Allow both `python -m eval.eval_capt` and `python eval/eval_capt.py`.
ROOT = Path(__file__).resolve().parents[1]
for _entry in (str(ROOT), str(ROOT / "backend")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

from eval.common import (  # noqa: E402
    Manifest,
    Sample,
    add_common_arguments,
    load_manifest,
    print_plan,
    require_live,
    write_report,
)

#: The four taxonomy keys whose evidence is acoustic (§4.2).
ACOUSTIC_TAXONOMIES = {"pb_epenthesis", "pb_palatalization", "vowel_collapse", "stress_timing"}

#: Gate of ROADMAP T5.1: ≥ 70% of the deliberate phonetic errors detected.
DETECTION_TARGET = 0.70

#: Target precision of the findings (§9); reported, not gating for T5.1.
PRECISION_TARGET = 0.80

#: Gate of ROADMAP T5.1: take re-evaluation < 2 s p50.
TAKE_LATENCY_P50_TARGET_MS = 2_000

#: Below this many latency samples the p50 comparison is not a gate.
MIN_LATENCY_SAMPLES = 3

REPORT_DIR = ROOT / "eval" / "reports"


# --------------------------------------------------------------------------- #
# Scoring
# --------------------------------------------------------------------------- #
def phonetic_errors(manifest: Manifest) -> list[tuple[str, str, str]]:
    """(sample_id, taxonomy, word) for every annotated acoustic error."""
    return [
        (sample.id, error.taxonomy, error.word)
        for sample in manifest.samples
        for error in sample.errors
        if error.taxonomy in ACOUSTIC_TAXONOMIES
    ]


def _unique_findings(findings: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """De-duplicate findings: one (sample, taxonomy, word) is one finding."""
    unique: dict[tuple[str, str, str], dict[str, str]] = {}
    for finding in findings:
        sample_id = str(finding.get("sample_id", "")).strip()
        taxonomy = str(finding.get("taxonomy", "")).strip()
        word = str(finding.get("word", "")).strip().lower()
        if not sample_id or not taxonomy or not word:
            continue
        unique.setdefault((sample_id, taxonomy, word), {
            "sample_id": sample_id,
            "taxonomy": taxonomy,
            "word": word,
        })
    return list(unique.values())


def score(findings: Sequence[Mapping[str, Any]], manifest: Manifest) -> dict[str, object]:
    """Detection rate and precision of a CAPT run against the golden annotations."""
    truth = {
        (sample_id, taxonomy, word.lower())
        for sample_id, taxonomy, word in phonetic_errors(manifest)
    }
    unique = _unique_findings(findings)
    hits = 0
    false_positives = 0
    for finding in unique:
        key = (finding["sample_id"], finding["taxonomy"], finding["word"])
        if key in truth:
            hits += 1
        else:
            false_positives += 1
    detection = hits / len(truth) if truth else 0.0
    precision = hits / (hits + false_positives) if hits + false_positives else 0.0
    return {
        "annotated": len(truth),
        "findings": len(unique),
        "hits": hits,
        "false_positives": false_positives,
        "detection_rate": round(detection, 4),
        "precision": round(precision, 4),
    }


def percentiles(samples_ms: Sequence[int]) -> dict[str, float]:
    """Nearest-rank p50/p95 of the measured take latencies."""
    if not samples_ms:
        return {"p50": 0.0, "p95": 0.0}
    ordered = sorted(int(value) for value in samples_ms)

    def nearest_rank(pct: float) -> float:
        index = max(0, min(len(ordered) - 1, int(round(pct * len(ordered) + 0.5)) - 1))
        return float(ordered[index])

    return {"p50": nearest_rank(0.50), "p95": nearest_rank(0.95)}


def findings_from_evidence(sample_id: str, evidence: Mapping[str, Any]) -> list[dict[str, str]]:
    """The findings a normalised ``acoustic_evidence`` payload supports."""
    deviations = evidence.get("deviations") or []
    findings: list[dict[str, str]] = []
    for deviation in deviations:
        if not isinstance(deviation, Mapping):
            continue
        findings.append(
            {
                "sample_id": sample_id,
                "taxonomy": str(deviation.get("taxonomy", "")),
                "word": str(deviation.get("word", "")),
            }
        )
    return findings


def load_findings(path: Path | None) -> list[dict[str, str]]:
    """Read a findings JSON (a list, or a report with a ``findings`` list)."""
    if path is None or not path.is_file():
        return []
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, Mapping):
        payload = payload.get("findings") or []
    if not isinstance(payload, Sequence) or isinstance(payload, (str, bytes)):
        raise SystemExit(
            "Erro: --findings deve ser uma lista de achados (ou um relatório com "
            "'findings') — Solução: passe o JSON produzido por --live."
        )
    findings: list[dict[str, str]] = []
    for item in payload:
        if not isinstance(item, Mapping):
            continue
        finding = {
            "sample_id": str(item.get("sample_id", "")),
            "taxonomy": str(item.get("taxonomy", "")),
            "word": str(item.get("word", "")),
        }
        if finding["sample_id"] and finding["taxonomy"] and finding["word"]:
            findings.append(finding)
    return findings


def load_latencies(path: Path | None) -> list[int]:
    """Read the take latencies (JSON list of ms values)."""
    if path is None or not path.is_file():
        return []
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, Sequence) or isinstance(payload, (str, bytes)):
        raise SystemExit(
            "Erro: --latencies deve ser uma lista de latências em ms — "
            "Solução: passe o JSON produzido por --live."
        )
    latencies: list[int] = []
    for value in payload:
        try:
            latencies.append(int(value))
        except (TypeError, ValueError):
            continue
    return latencies


# --------------------------------------------------------------------------- #
# Live mode
# --------------------------------------------------------------------------- #
def assessable(sample: Sample) -> bool:
    """True when the sample has a scripted reference text (not free speech)."""
    intended = str(sample.intended_text or "").strip()
    return bool(intended) and not intended.startswith("(")


def audio_duration_ms(path: Path) -> float:
    """Duration of a WAV file (the budget check must not decode audio)."""
    import wave

    with wave.open(str(path), "rb") as reader:
        if reader.getframerate() <= 0:
            return 0.0
        return reader.getnframes() * 1000.0 / reader.getframerate()


def live_population(manifest: Manifest, audio_root: Path) -> list[Sample]:
    """The recorded, assessable samples whose WAV exists under ``audio_root``."""
    return [
        sample
        for sample in manifest.recorded()
        if assessable(sample) and sample.audio_path(audio_root).is_file()
    ]


def _pass_count(*, prosody: bool, language: str, prosody_locale: str) -> int:
    """Number of locale passes of one assessment (ADR-019)."""
    if not prosody:
        return 1
    return 1 if language.casefold() == prosody_locale.casefold() else 2


def estimate_live_cost(
    manifest: Manifest, audio_root: Path
) -> tuple[float, list[Sample], dict[str, Any]]:
    """USD of assessing every recorded sample, and the files that exist."""
    from app.ext.capt.azure import CaptConfig

    config = CaptConfig.from_settings()
    passes = _pass_count(
        prosody=config.prosody,
        language=config.language,
        prosody_locale=config.prosody_locale,
    )
    population = live_population(manifest, audio_root)
    total_s = sum(audio_duration_ms(sample.audio_path(audio_root)) / 1000.0 for sample in population)
    price = float(config.cost_usd_per_hour)
    estimate = round(total_s * passes * price / 3600.0, 6)
    return estimate, population, {
        "language": config.language,
        "prosody_locale": config.prosody_locale,
        "passes": passes,
        "usd_per_hour": price,
        "free_hours_per_month": config.free_hours_per_month,
    }


def run_live(
    manifest: Manifest,
    audio_root: Path,
    *,
    budget_usd: float,
) -> tuple[list[dict[str, str]], list[int], list[dict[str, Any]], dict[str, Any]]:
    """Assess every recorded sample with the real client (cost-bounded)."""
    from app.ext.capt.azure import MODE_SCRIPTED, AzureSpeechClient
    from app.ext.capt.sync_takes import TakeAssessor

    estimated, population, details = estimate_live_cost(manifest, audio_root)
    if not population:
        raise SystemExit(
            "Erro: --live não tem gravações para avaliar — Solução: grave a H1 (§8) "
            "ou aponte --audio-root para os WAVs."
        )
    if estimated > budget_usd:
        raise SystemExit(
            f"Erro: custo estimado US$ {estimated:.4f} excede --budget US$ "
            f"{budget_usd:.4f} — Solução: aumente o orçamento ou reduza as amostras."
        )
    client = AzureSpeechClient.from_settings()
    findings: list[dict[str, str]] = []
    latencies: list[int] = []
    per_sample: list[dict[str, Any]] = []
    spent = 0.0

    async def assess_all() -> None:
        nonlocal spent
        try:
            for sample in population:
                path = sample.audio_path(audio_root)
                audio = path.read_bytes()
                seconds = audio_duration_ms(path) / 1000.0
                spent += seconds * float(details["passes"]) * float(details["usd_per_hour"]) / 3600.0
                if spent > budget_usd:
                    raise SystemExit(
                        f"Erro: orçamento esgotado em {sample.id} (US$ {spent:.4f}) — "
                        "Solução: aumente --budget."
                    )
                take = await TakeAssessor(client).assess(
                    audio,
                    reference_text=sample.intended_text,
                    mode=MODE_SCRIPTED,
                    utterance_id=uuid.uuid4(),
                    language=None,
                )
                sample_findings = findings_from_evidence(sample.id, take.evidence)
                findings.extend(sample_findings)
                latencies.append(int(take.latency_ms))
                per_sample.append(
                    {
                        "id": sample.id,
                        "reference_text": sample.intended_text,
                        "mode": MODE_SCRIPTED,
                        "latency_ms": int(take.latency_ms),
                        "requests": take.requests,
                        "overall": take.evidence.get("overall"),
                        "prosody": take.evidence.get("prosody"),
                        "findings": sample_findings,
                        "deviations": take.evidence.get("deviations"),
                    }
                )
                print(
                    f"  {sample.id}: {len(take.evidence.get('deviations') or [])} "
                    f"deviation(s), {take.latency_ms} ms"
                )
        finally:
            await client.aclose()

    asyncio.run(assess_all())
    cost = {
        **details,
        "estimated_usd": estimated,
        "spent_usd": round(spent, 6),
        "samples": len(per_sample),
    }
    return findings, latencies, per_sample, cost


# --------------------------------------------------------------------------- #
# Report and gate
# --------------------------------------------------------------------------- #
def default_report_path() -> Path:
    from app.ext.core.clock import utcnow

    stamp = utcnow().strftime("%Y%m%dT%H%M%SZ")
    return REPORT_DIR / f"capt_{stamp}.json"


def build_report(
    manifest: Manifest,
    findings: Sequence[Mapping[str, Any]],
    latencies: Sequence[int],
    *,
    evaluated: int,
    mode: str,
    cost: Mapping[str, Any] | None = None,
    per_sample: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Score the run and shape the JSON report written to ``eval/reports/``."""
    result = score(findings, manifest)
    latency = percentiles(latencies)
    report: dict[str, Any] = {
        "evaluator": "capt",
        "mode": mode,
        "manifest_version": manifest.version,
        "samples": len(manifest.samples),
        "recorded": len(manifest.recorded()),
        "evaluated": evaluated,
        **result,
        "take_latency_ms": {
            **latency,
            "samples": len(latencies),
            "mean": round(sum(latencies) / len(latencies), 1) if latencies else 0.0,
        },
        "thresholds": {
            "detection_rate": DETECTION_TARGET,
            "precision": PRECISION_TARGET,
            "take_latency_p50_ms": TAKE_LATENCY_P50_TARGET_MS,
        },
    }
    if cost is not None:
        report["cost"] = dict(cost)
    if per_sample:
        report["per_sample"] = [dict(sample) for sample in per_sample]
    report["gate"] = gate(report)
    return report


def gate(report: Mapping[str, Any]) -> dict[str, Any]:
    """Apply the T5.1 thresholds; never fails a run with too little evidence."""
    evaluated = int(report.get("evaluated") or 0)
    if evaluated <= 0:
        return {
            "passed": None,
            "reason": (
                "no assessed sample yet: the H1 recordings (ROADMAP §8) are the human "
                "blocker — run --live when they exist"
            ),
        }
    failures: list[str] = []
    detection = report.get("detection_rate")
    if not isinstance(detection, (int, float)) or float(detection) < DETECTION_TARGET:
        failures.append(f"detection_rate {detection} < {DETECTION_TARGET}")
    latency = report.get("take_latency_ms") or {}
    samples = int(latency.get("samples") or 0)
    p50 = float(latency.get("p50") or 0.0)
    if samples >= MIN_LATENCY_SAMPLES and p50 >= TAKE_LATENCY_P50_TARGET_MS:
        failures.append(f"take latency p50 {p50:.0f} ms >= {TAKE_LATENCY_P50_TARGET_MS} ms")
    return {
        "passed": not failures,
        "failures": failures,
        "detection_target": DETECTION_TARGET,
        "take_latency_p50_target_ms": TAKE_LATENCY_P50_TARGET_MS,
    }


def print_summary(report: Mapping[str, Any]) -> None:
    latency = report.get("take_latency_ms") or {}
    print(
        f"detection {report.get('detection_rate')} · precision {report.get('precision')} · "
        f"annotated {report.get('annotated')} · findings {report.get('findings')} · "
        f"take p50 {latency.get('p50', 0.0):.0f} ms "
        f"(n={latency.get('samples', 0)})"
    )
    gate_result = report.get("gate") or {}
    if gate_result.get("passed") is False:
        print("FAIL " + " · ".join(str(item) for item in gate_result.get("failures", [])))
    elif gate_result.get("passed") is True:
        print(
            f"PASS (detection >= {DETECTION_TARGET}, "
            f"take p50 < {TAKE_LATENCY_P50_TARGET_MS} ms)"
        )
    else:
        print(f"SKIP gate: {gate_result.get('reason', 'no evidence')}")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_common_arguments(parser)
    parser.add_argument(
        "--findings",
        type=Path,
        default=None,
        help="JSON list of CAPT findings (or a report with a 'findings' list)",
    )
    parser.add_argument(
        "--latencies",
        type=Path,
        default=None,
        help="JSON list of take latencies in ms (from a --live run)",
    )
    args = parser.parse_args(argv)

    manifest = load_manifest(args.manifest)
    print_plan(manifest, evaluator="capt")

    if args.live:
        require_live("azure-speech", "AZURE_SPEECH_KEY")
        audio_root = args.audio_root or (manifest.audio_root and Path(manifest.audio_root))
        findings, latencies, per_sample, cost = run_live(
            manifest,
            Path(audio_root or "golden"),
            budget_usd=float(args.budget),
        )
        report = build_report(
            manifest,
            findings,
            latencies,
            evaluated=int(cost.get("samples", 0)),
            mode="live",
            cost=cost,
            per_sample=per_sample,
        )
        print_summary(report)
        write_report(report, args.report or default_report_path())
        return 0 if report["gate"].get("passed") is not False else 1

    findings = load_findings(args.findings)
    latencies = load_latencies(args.latencies)
    evaluated = len({finding["sample_id"] for finding in findings})
    report = build_report(
        manifest,
        findings,
        latencies,
        evaluated=evaluated,
        mode="offline" if findings else "dry-run",
    )
    print_summary(report)
    if args.findings is not None:
        write_report(report, args.report or default_report_path())
    if not findings:
        print(
            "DRY RUN: no CAPT findings yet.  The H1 recordings (ROADMAP §8) are the "
            "human blocker; when they exist run `--live`, or pass "
            "`--findings <report>.json --latencies <list>.json` from an earlier run."
        )
    return 0 if report["gate"].get("passed") is not False else 1


if __name__ == "__main__":
    sys.exit(main())

"""Shared helpers for the golden-set evaluators (ROADMAP T1.2, §R4.3).

The manifest is versioned; the audio is not. Every evaluator:
  * loads and validates ``eval/golden/manifest.yaml``;
  * resolves audio paths under ``--audio-root``;
  * runs with ``--dry-run`` (no provider, no network) or ``--live`` (needs a key);
  * prints the metrics with the formulas documented in ROADMAP §R4.3.

Run ``python -m eval.common --check`` to validate the manifest alone.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "eval" / "golden" / "manifest.yaml"

Kind = Literal["baseline", "deliberate_error", "native_control"]
Status = Literal["planned", "recorded", "generated", "verified"]

TAXONOMY = {
    "pb_epenthesis",
    "pb_palatalization",
    "vowel_collapse",
    "stress_timing",
    "pro_drop_syntax",
    "passive_overlap",
    "collocation_gap",
    "pragmatic_hedging",
}

MIN_SAMPLES = 30
MIN_BASELINE = 10
MIN_DELIBERATE = 15
MIN_CONTROLS = 5


@dataclass(frozen=True)
class AnnotatedError:
    taxonomy: str
    word: str
    expected_ipa: str = ""
    heard_ipa: str = ""
    note: str = ""


@dataclass(frozen=True)
class Sample:
    id: str
    kind: str
    status: str
    audio: str
    intended_text: str
    expected_verbatim: str
    errors: tuple[AnnotatedError, ...] = ()
    prompt_pt: str = ""

    def audio_path(self, audio_root: Path) -> Path:
        return audio_root / self.audio


@dataclass(frozen=True)
class Manifest:
    version: int
    audio_root: str
    samples: tuple[Sample, ...]
    notes_pt: str = ""
    problems: tuple[str, ...] = field(default_factory=tuple)

    @property
    def by_kind(self) -> dict[str, list[Sample]]:
        grouped: dict[str, list[Sample]] = {}
        for sample in self.samples:
            grouped.setdefault(sample.kind, []).append(sample)
        return grouped

    def recorded(self) -> list[Sample]:
        return [sample for sample in self.samples if sample.status != "planned"]

    def taxonomy_coverage(self) -> set[str]:
        return {error.taxonomy for sample in self.samples for error in sample.errors}


def load_manifest(path: Path | None = None) -> Manifest:
    source = path or MANIFEST
    data = yaml.safe_load(source.read_text(encoding="utf-8"))
    samples: list[Sample] = []
    problems: list[str] = []
    for raw in data.get("samples", []):
        sample = Sample(
            id=str(raw["id"]),
            kind=str(raw["kind"]),
            status=str(raw.get("status", "planned")),
            audio=str(raw["audio"]),
            intended_text=str(raw.get("intended_text", "")),
            expected_verbatim=str(raw.get("expected_verbatim", "")),
            prompt_pt=str(raw.get("prompt_pt", "")),
            errors=tuple(
                AnnotatedError(
                    taxonomy=str(error["taxonomy"]),
                    word=str(error.get("word", "")),
                    expected_ipa=str(error.get("expected_ipa", "")),
                    heard_ipa=str(error.get("heard_ipa", "")),
                    note=str(error.get("note", "")),
                )
                for error in raw.get("errors", [])
            ),
        )
        if sample.kind not in {"baseline", "deliberate_error", "native_control"}:
            problems.append(f"{sample.id}: unknown kind {sample.kind!r}")
        if sample.status not in {"planned", "recorded", "generated", "verified"}:
            problems.append(f"{sample.id}: unknown status {sample.status!r}")
        for error in sample.errors:
            if error.taxonomy not in TAXONOMY:
                problems.append(f"{sample.id}: unknown taxonomy {error.taxonomy!r}")
        samples.append(sample)
    manifest = Manifest(
        version=int(data.get("manifest_version", 1)),
        audio_root=str(data.get("audio_root", "golden")),
        samples=tuple(samples),
        notes_pt=str(data.get("notes_pt", "")),
        problems=tuple(problems),
    )
    return manifest


def check_manifest(manifest: Manifest) -> list[str]:
    """Return every problem that keeps the golden set from being complete."""
    problems = list(manifest.problems)
    by_kind = manifest.by_kind
    if len(manifest.samples) < MIN_SAMPLES:
        problems.append(f"only {len(manifest.samples)} samples, need >= {MIN_SAMPLES}")
    if len(by_kind.get("baseline", [])) < MIN_BASELINE:
        problems.append("fewer than 10 baseline samples (H1 recordings)")
    if len(by_kind.get("deliberate_error", [])) < MIN_DELIBERATE:
        problems.append("fewer than 15 deliberate-error samples")
    if len(by_kind.get("native_control", [])) < MIN_CONTROLS:
        problems.append("fewer than 5 native controls")
    missing = TAXONOMY - manifest.taxonomy_coverage()
    if missing:
        problems.append(f"taxonomies without an annotated sample: {sorted(missing)}")
    ids = [sample.id for sample in manifest.samples]
    if len(ids) != len(set(ids)):
        problems.append("duplicate sample ids")
    return problems


def print_plan(manifest: Manifest, *, evaluator: str) -> None:
    recorded = manifest.recorded()
    print(f"[{evaluator}] manifest v{manifest.version}: {len(manifest.samples)} samples")
    for kind, samples in sorted(manifest.by_kind.items()):
        done = sum(1 for sample in samples if sample.status != "planned")
        print(f"  {kind:<17} {len(samples):>3} samples · {done} with audio")
    print(f"  taxonomies covered: {len(manifest.taxonomy_coverage())}/8")
    if not recorded:
        print(
            "  DRY RUN: no audio recorded yet (H1 is the human blocker); "
            "nothing was sent to a provider"
        )
    for sample in recorded:
        print(f"  - {sample.id} ({sample.kind}) → {sample.audio}")


def add_common_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--manifest", type=Path, default=MANIFEST)
    parser.add_argument("--audio-root", type=Path, default=None)
    mode = parser.add_mutually_exclusive_group(required=False)
    mode.add_argument("--dry-run", action="store_true", help="validate and print the plan")
    mode.add_argument("--live", action="store_true", help="call the real provider (needs a key)")
    parser.add_argument("--report", type=Path, default=None, help="write the JSON report here")
    parser.add_argument("--budget", type=float, default=1.0, help="hard cap in USD for --live")


def write_report(report: dict[str, Any], path: Path | None) -> None:
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"report written to {path}")


def require_live(provider: str, key_name: str) -> None:
    """Fail loudly (never silently) when --live is requested without a key."""
    from app.ext.core.settings import get_settings

    settings = get_settings()
    if not getattr(settings, key_name, ""):
        raise SystemExit(
            f"Erro: --live requer {key_name} — Solução: exporte a chave ou rode com --dry-run."
        )
    print(f"[live] {provider} via {key_name}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate the golden-set manifest (T1.2)")
    parser.add_argument("--check", action="store_true", help="fail on any incompleteness")
    parser.add_argument("--manifest", type=Path, default=MANIFEST)
    args = parser.parse_args(argv)
    manifest = load_manifest(args.manifest)
    print_plan(manifest, evaluator="golden")
    problems = check_manifest(manifest) if args.check else list(manifest.problems)
    for problem in problems:
        print(f"FAIL  {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())

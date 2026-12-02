#!/usr/bin/env python3
"""Evaluate the insights synthesizer against the golden set (ROADMAP §7 T3.5).

What it measures
----------------
For every golden session it runs the **real** pipeline — evidence bundle → the
``diagnostic_frontier`` ``structured()`` call → :func:`validate_insights` — and
compares the surviving ``error_patterns`` with the annotated ones, per taxonomy:

* **recall** = matched gold patterns / gold patterns;
* **precision** = matched predictions / predictions (an over-diagnosis costs
  precision, an invented one is already dropped by the validator);
* the gate is ``thresholds`` in ``eval/golden/manifest.yaml`` (default 0.70/0.80),
  over the *text-detectable* taxonomies of §4.2 — v1 has no acoustic evidence, so
  pronunciation patterns are out of scope by design.

Multimodal v2 (T6.3)
--------------------
The same harness replays the **v2** fixtures (``v2_sessions`` in the manifest) and
checks the gates of ROADMAP §7 T6.3:

* **syntactic recall** ≥ 0.75 over the text-detectable taxonomies of §4.2;
* **phonetic precision** ≥ 0.80: among the ``pronunciation_findings`` that survived
  the evidence validator, the share whose ``(utterance_id, word, taxonomy)`` is an
  annotated measured deviation (the validator already guarantees that every
  surviving finding is anchored to a measured field, so this measures the
  *choice*, not the anchoring);
* **native control**: a session without errors must yield **zero** invented findings
  (and no acoustic pattern) after validation;
* every v2 gate is reported as ``"not measured"`` (``null``) when the manifest has no
  fixture that supports it — a missing fixture is never scored as 0% or as a pass.

Modes
-----
* **offline (default)** — a deterministic ``FakeRouter`` replays the
  ``model_output`` recorded in each fixture. It exercises the prompt assembly, the
  validator, the scorer and the report end to end with **zero cost** and no network.
  The fixtures in ``eval/golden/synthesizer/sessions/`` are hand-authored
  placeholders for T1.2's recorded answers: the offline score measures the harness,
  not the model.
* **``--live``** — calls the configured provider through ``build_router()``. It
  refuses to run without API keys and without an explicit ``--budget``; the budget is
  checked *before* each call against a worst-case estimate derived from
  ``config/providers.yaml``, and the real spend is accumulated after each call.

``--dry-run`` validates the manifest, the fixtures and the recorded answers against
``content/schemas/session_insights.json`` and prints the plan + estimated live cost
without calling any model and without writing a report.

Exit codes: ``0`` gate passed (or dry run OK), ``1`` gate failed, ``2`` invalid
usage/configuration.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for _entry in (str(ROOT), str(ROOT / "backend"), str(ROOT / "packages" / "llm_router")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import jsonschema  # noqa: E402
import yaml  # noqa: E402

from app.ext.core.clock import utcnow_iso  # noqa: E402
from app.ext.core.settings import get_settings  # noqa: E402
from app.ext.insights.contracts import insights_schema  # noqa: E402
from app.ext.insights.evidence import EvidenceBundle, normalise_text, tokens  # noqa: E402
from app.ext.insights.synthesizer import (  # noqa: E402
    DIAGNOSTIC_PROFILE,
    default_prompt,
    synthesize,
    v2_prompt,
)
from app.ext.insights.validate import TEXT_TAXONOMIES, validate_insights  # noqa: E402
from app.ext.telemetry.usage import estimate_cost_usd  # noqa: E402

#: T3.5 keeps its session-level dataset next to T1.2's audio golden set; the audio
#: manifest (``eval/golden/manifest.yaml``) belongs to T1.2 and is never rewritten.
DEFAULT_MANIFEST = ROOT / "eval" / "golden" / "synthesizer" / "manifest.yaml"
DEFAULT_REPORT = ROOT / "eval" / "reports" / "synthesizer.json"

#: Jaccard overlap of the ``pattern_key`` tokens that still counts as the same key.
KEY_SIMILARITY = 0.5

#: Output ceiling of one synthesis (used for the budget estimate, not a product limit).
DEFAULT_MAX_TOKENS = 4_000

#: Rough characters-per-token ratio for the input estimate (documented heuristic).
CHARS_PER_TOKEN = 4


class EvalError(RuntimeError):
    """The golden set or the runtime configuration cannot be used."""


@dataclass(frozen=True, slots=True)
class GoldPattern:
    """One annotated error pattern of a golden session."""

    taxonomy: str
    pattern_key: str
    quote: str = ""
    utterance_id: str = ""


@dataclass(frozen=True, slots=True)
class PhoneticGold:
    """One annotated measured deviation the synthesizer must report (v2)."""

    utterance_id: str
    word: str
    taxonomy: str


@dataclass(frozen=True, slots=True)
class Prediction:
    """One error pattern that survived the evidence validator."""

    taxonomy: str
    pattern_key: str
    quotes: tuple[str, ...] = ()
    utterance_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PronunciationPrediction:
    """One ``pronunciation_finding`` that survived the evidence validator."""

    word: str
    taxonomy: str
    utterance_id: str
    score: float = 0.0


@dataclass(frozen=True, slots=True)
class Fixture:
    """One golden session: evidence, recorded answer and annotations."""

    name: str
    path: Path
    bundle: EvidenceBundle
    model_output: Mapping[str, Any]
    gold: tuple[GoldPattern, ...]
    gold_pronunciation: tuple[PhoneticGold, ...] = ()
    native_control: bool = False


@dataclass(frozen=True, slots=True)
class SessionResult:
    """Outcome of one session: what the validator kept and how it scored."""

    fixture: Fixture
    predictions: tuple[Prediction, ...]
    dropped: tuple[dict[str, str], ...]
    cost_usd: float
    score: dict[str, Any]
    findings: tuple[PronunciationPrediction, ...] = ()


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #
def load_manifest(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise EvalError(f"manifest not found at {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict) or not data.get("sessions"):
        raise EvalError(f"{path} has no 'sessions' list")
    return data


def resolve_fixture_path(value: str) -> Path:
    candidate = Path(value)
    return candidate if candidate.is_absolute() else ROOT / candidate


def load_fixture(name: str, path: Path, *, native_control: bool = False) -> Fixture:
    if not path.is_file():
        raise EvalError(f"fixture {name!r} not found at {path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise EvalError(f"fixture {name!r} must be a JSON object")
    bundle = EvidenceBundle.from_mapping(payload)
    model_output = payload.get("model_output")
    if not isinstance(model_output, dict):
        raise EvalError(f"fixture {name!r} has no 'model_output' object")
    gold = tuple(
        GoldPattern(
            taxonomy=str(item.get("taxonomy") or ""),
            pattern_key=str(item.get("pattern_key") or ""),
            quote=str(item.get("quote") or ""),
            utterance_id=str(item.get("utterance_id") or ""),
        )
        for item in (payload.get("gold") or [])
        if isinstance(item, Mapping)
    )
    gold_pronunciation = tuple(
        PhoneticGold(
            utterance_id=str(item.get("utterance_id") or ""),
            word=str(item.get("word") or ""),
            taxonomy=str(item.get("taxonomy") or ""),
        )
        for item in (payload.get("gold_pronunciation") or [])
        if isinstance(item, Mapping)
    )
    is_control = native_control or bool(payload.get("native_control"))
    if not gold and not gold_pronunciation and not is_control:
        raise EvalError(f"fixture {name!r} has no 'gold' annotations")
    return Fixture(
        name=name,
        path=path,
        bundle=bundle,
        model_output=model_output,
        gold=gold,
        gold_pronunciation=gold_pronunciation,
        native_control=is_control,
    )


def load_fixtures(manifest: Mapping[str, Any], *, limit: int | None = None) -> list[Fixture]:
    fixtures: list[Fixture] = []
    sessions = list(manifest.get("sessions") or [])
    if limit is not None:
        sessions = sessions[:limit]
    for entry in sessions:
        if not isinstance(entry, Mapping) or not entry.get("fixture"):
            raise EvalError(f"manifest session {entry!r} needs a 'fixture' path")
        name = str(entry.get("id") or Path(str(entry["fixture"])).stem)
        fixtures.append(load_fixture(name, resolve_fixture_path(str(entry["fixture"]))))
    if not fixtures:
        raise EvalError("the manifest selected no sessions")
    return fixtures


def load_v2_fixtures(manifest: Mapping[str, Any]) -> list[Fixture]:
    """The multimodal fixtures of the manifest (``v2_sessions``), possibly empty."""
    fixtures: list[Fixture] = []
    for entry in list(manifest.get("v2_sessions") or []):
        if not isinstance(entry, Mapping) or not entry.get("fixture"):
            raise EvalError(f"manifest v2 session {entry!r} needs a 'fixture' path")
        name = str(entry.get("id") or Path(str(entry["fixture"])).stem)
        fixtures.append(
            load_fixture(
                name,
                resolve_fixture_path(str(entry["fixture"])),
                native_control=bool(entry.get("native_control")),
            )
        )
    return fixtures


def validate_fixture_documents(fixtures: Iterable[Fixture]) -> None:
    """The recorded answers must be valid ``session_insights`` documents."""
    schema = insights_schema()
    validator = jsonschema.Draft202012Validator(schema)
    problems: list[str] = []
    for fixture in fixtures:
        errors = sorted(validator.iter_errors(fixture.model_output), key=lambda e: list(e.path))
        for error in errors:
            location = ".".join(str(part) for part in error.path) or "<root>"
            problems.append(f"{fixture.name} at {location}: {error.message}")
    if problems:
        raise EvalError("invalid model_output:\n  " + "\n  ".join(problems))


# --------------------------------------------------------------------------- #
# Scoring
# --------------------------------------------------------------------------- #
def predictions_from(insights: Any) -> tuple[Prediction, ...]:
    data = insights.model_dump(mode="json")
    return tuple(
        Prediction(
            taxonomy=str(pattern.get("taxonomy") or ""),
            pattern_key=str(pattern.get("pattern_key") or ""),
            quotes=tuple(str(item.get("quote") or "") for item in pattern.get("evidence") or []),
            utterance_ids=tuple(
                str(item.get("utterance_id") or "") for item in pattern.get("evidence") or []
            ),
        )
        for pattern in data.get("error_patterns") or []
    )


def _key_overlap(left: str, right: str) -> float:
    left_tokens = tokens(left)
    right_tokens = tokens(right)
    if not left_tokens or not right_tokens:
        return 0.0
    return len(left_tokens & right_tokens) / len(left_tokens | right_tokens)


def _quote_overlap(left: str, right: str) -> bool:
    first = normalise_text(left)
    second = normalise_text(right)
    return bool(first and second and (first in second or second in first))


def matches(prediction: Prediction, gold: GoldPattern) -> bool:
    """Same taxonomy and (same key, near-enough key, or the annotated quote)."""
    if prediction.taxonomy != gold.taxonomy:
        return False
    if normalise_text(prediction.pattern_key) == normalise_text(gold.pattern_key):
        return True
    if _key_overlap(prediction.pattern_key, gold.pattern_key) >= KEY_SIMILARITY:
        return True
    if gold.utterance_id and gold.utterance_id in prediction.utterance_ids:
        return any(_quote_overlap(gold.quote, quote) for quote in prediction.quotes)
    return False


def _ratio(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 4) if denominator else 0.0


def score_predictions(
    predictions: Sequence[Prediction],
    gold: Sequence[GoldPattern],
    *,
    taxonomies: Iterable[str] = TEXT_TAXONOMIES,
) -> dict[str, Any]:
    """Recall/precision overall and per taxonomy over the scored taxonomies."""
    scope = {str(name) for name in taxonomies}
    scored_predictions = [item for item in predictions if item.taxonomy in scope]
    scored_gold = [item for item in gold if item.taxonomy in scope]
    matched_gold: set[int] = set()
    matched_predictions: set[int] = set()
    for gold_index, expected in enumerate(scored_gold):
        for prediction_index, actual in enumerate(scored_predictions):
            if prediction_index in matched_predictions:
                continue
            if matches(actual, expected):
                matched_gold.add(gold_index)
                matched_predictions.add(prediction_index)
                break
    by_taxonomy: dict[str, Any] = {}
    for taxonomy in sorted({item.taxonomy for item in scored_gold} | {
        item.taxonomy for item in scored_predictions
    }):
        expected = sum(1 for item in scored_gold if item.taxonomy == taxonomy)
        predicted = sum(1 for item in scored_predictions if item.taxonomy == taxonomy)
        found = sum(
            1 for index in matched_gold if scored_gold[index].taxonomy == taxonomy
        )
        by_taxonomy[taxonomy] = {
            "gold": expected,
            "predicted": predicted,
            "matched": found,
            "recall": _ratio(found, expected),
            "precision": _ratio(found, predicted),
        }
    missed = [
        {"taxonomy": item.taxonomy, "pattern_key": item.pattern_key}
        for index, item in enumerate(scored_gold)
        if index not in matched_gold
    ]
    false_positives = [
        {"taxonomy": item.taxonomy, "pattern_key": item.pattern_key}
        for index, item in enumerate(scored_predictions)
        if index not in matched_predictions
    ]
    return {
        "gold": len(scored_gold),
        "predicted": len(scored_predictions),
        "matched": len(matched_gold),
        "recall": _ratio(len(matched_gold), len(scored_gold)),
        "precision": _ratio(len(matched_gold), len(scored_predictions)),
        "by_taxonomy": by_taxonomy,
        "missed": missed,
        "false_positives": false_positives,
    }


def gate(passed_recall: float, passed_precision: float, thresholds: Mapping[str, Any]) -> bool:
    recall = float(thresholds.get("recall", 0.70))
    precision = float(thresholds.get("precision", 0.80))
    return passed_recall >= recall and passed_precision >= precision


# --------------------------------------------------------------------------- #
# Multimodal v2 scoring (ROADMAP §7 T6.3)
# --------------------------------------------------------------------------- #
def findings_from(insights: Any) -> tuple[PronunciationPrediction, ...]:
    data = insights.model_dump(mode="json")
    return tuple(
        PronunciationPrediction(
            word=str(finding.get("word") or ""),
            taxonomy=str(finding.get("taxonomy") or ""),
            utterance_id=str(finding.get("utterance_id") or ""),
            score=float(finding.get("score") or 0.0),
        )
        for finding in data.get("pronunciation_findings") or []
    )


def matches_finding(prediction: PronunciationPrediction, gold: PhoneticGold) -> bool:
    """Same measured deviation: same taxonomy, same word and same utterance."""
    if prediction.taxonomy != gold.taxonomy:
        return False
    if normalise_text(prediction.word) != normalise_text(gold.word):
        return False
    return not gold.utterance_id or prediction.utterance_id == gold.utterance_id


def score_findings(
    predictions: Sequence[PronunciationPrediction],
    gold: Sequence[PhoneticGold],
) -> dict[str, Any]:
    """Precision/recall of the validated pronunciation findings against the gold."""
    matched_gold: set[int] = set()
    matched_predictions: set[int] = set()
    for gold_index, expected in enumerate(gold):
        for prediction_index, actual in enumerate(predictions):
            if prediction_index in matched_predictions:
                continue
            if matches_finding(actual, expected):
                matched_gold.add(gold_index)
                matched_predictions.add(prediction_index)
                break
    return {
        "gold": len(gold),
        "predicted": len(predictions),
        "matched": len(matched_gold),
        "precision": _ratio(len(matched_gold), len(predictions)),
        "recall": _ratio(len(matched_gold), len(gold)),
        "missed": [
            {
                "utterance_id": item.utterance_id,
                "word": item.word,
                "taxonomy": item.taxonomy,
            }
            for index, item in enumerate(gold)
            if index not in matched_gold
        ],
        "false_positives": [
            {
                "utterance_id": item.utterance_id,
                "word": item.word,
                "taxonomy": item.taxonomy,
            }
            for index, item in enumerate(predictions)
            if index not in matched_predictions
        ],
    }


def v2_thresholds(manifest: Mapping[str, Any]) -> dict[str, float]:
    """The v2 gate thresholds, with the values of ROADMAP §7 T6.3 as defaults."""
    configured = dict(manifest.get("v2_thresholds") or {})
    return {
        "syntactic_recall": float(configured.get("syntactic_recall", 0.75)),
        "phonetic_precision": float(configured.get("phonetic_precision", 0.80)),
        "native_control_findings": float(configured.get("native_control_findings", 0)),
    }


def build_v2_report(
    results: Sequence[SessionResult],
    *,
    thresholds: Mapping[str, Any],
    mode: str = "offline-fixture",
) -> dict[str, Any]:
    """The v2 gate report of ROADMAP §7 T6.3, honest about what is measured.

    Every gate is ``None`` ("not measured") when the loaded fixtures cannot support
    it: the report never invents a number for a missing dataset. ``passed`` is
    ``False`` as soon as one *measured* gate fails, ``True`` when at least one gate
    is measured and all measured gates pass, and ``None`` when nothing is measured
    (the CLI treats that as ``SKIP``, exit 0 — never as pass or fail).
    """
    standards = {
        "syntactic_recall": float(thresholds.get("syntactic_recall", 0.75)),
        "phonetic_precision": float(thresholds.get("phonetic_precision", 0.80)),
        "native_control_findings": float(thresholds.get("native_control_findings", 0)),
    }
    controls = [result for result in results if result.fixture.native_control]
    scored = [result for result in results if not result.fixture.native_control]
    syntactic = score_predictions(
        [item for result in scored for item in result.predictions],
        [item for result in scored for item in result.fixture.gold],
    )
    phonetic = score_findings(
        [item for result in scored for item in result.findings],
        [item for result in scored for item in result.fixture.gold_pronunciation],
    )
    control_findings = sum(len(result.findings) for result in controls)
    control_patterns = sum(len(result.predictions) for result in controls)
    measured = {
        "syntactic_recall": syntactic["gold"] > 0,
        "phonetic_precision": phonetic["gold"] > 0,
        "native_control": bool(controls),
    }
    gates: dict[str, Any] = {
        "syntactic_recall": {
            "measured": measured["syntactic_recall"],
            "threshold": standards["syntactic_recall"],
            "value": syntactic["recall"] if measured["syntactic_recall"] else None,
            "passed": (
                syntactic["recall"] >= standards["syntactic_recall"]
                if measured["syntactic_recall"]
                else None
            ),
        },
        "phonetic_precision": {
            "measured": measured["phonetic_precision"],
            "threshold": standards["phonetic_precision"],
            "value": phonetic["precision"] if measured["phonetic_precision"] else None,
            "passed": (
                phonetic["precision"] >= standards["phonetic_precision"]
                if measured["phonetic_precision"]
                else None
            ),
        },
        "native_control": {
            "measured": measured["native_control"],
            "threshold": standards["native_control_findings"],
            "findings": control_findings if measured["native_control"] else None,
            "patterns": control_patterns if measured["native_control"] else None,
            "passed": (
                control_findings <= standards["native_control_findings"]
                and control_patterns == 0
                if measured["native_control"]
                else None
            ),
        },
    }
    measured_gates = [item for item in gates.values() if item["measured"]]
    if not measured_gates:
        passed: bool | None = None
        reason = "no v2 fixture in the manifest"
    else:
        passed = all(bool(item["passed"]) for item in measured_gates)
        reason = ""
    return {
        "mode": mode,
        "reason": reason,
        "thresholds": standards,
        "measured": bool(measured_gates),
        "gates": gates,
        "syntactic": syntactic,
        "phonetic": phonetic,
        "native_control": {
            "sessions": len(controls),
            "findings": control_findings,
            "patterns": control_patterns,
        },
        "sessions": [
            {
                "id": result.fixture.name,
                "native_control": result.fixture.native_control,
                "gold": len(result.fixture.gold),
                "gold_pronunciation": len(result.fixture.gold_pronunciation),
                "predicted": len(result.predictions),
                "findings": len(result.findings),
                "dropped": list(result.dropped),
            }
            for result in results
        ],
        "passed": passed,
    }


def v2_failed(report: Mapping[str, Any] | None) -> bool:
    """True only when a *measured* v2 gate failed (``SKIP`` is not a failure)."""
    return bool(report and report.get("passed") is False)


# --------------------------------------------------------------------------- #
# Running
# --------------------------------------------------------------------------- #
def estimate_session_cost(bundle: EvidenceBundle, *, max_tokens: int) -> float:
    """Worst-case provider cost of one synthesis, priced by ``providers.yaml``."""
    system = v2_prompt() if bundle.version >= 2 else default_prompt()
    characters = len(system) + len(bundle.prompt_json())
    tokens_in = max(1, characters // CHARS_PER_TOKEN)
    try:
        input_cost = estimate_cost_usd(DIAGNOSTIC_PROFILE, "tokens_in", tokens_in)
        output_cost = estimate_cost_usd(DIAGNOSTIC_PROFILE, "tokens_out", max_tokens)
    except Exception:  # noqa: BLE001 - an unpriced profile is reported as 0
        return 0.0
    return round(float(input_cost) + float(output_cost), 6)


async def run_offline(
    fixtures: Sequence[Fixture], *, prompt: str | None, max_tokens: int
) -> list[SessionResult]:
    """Replay the recorded answers through the real prompt + validator + scorer."""
    from llm_router import FakeRouter

    router = FakeRouter()
    for fixture in fixtures:
        router.queue_structured(DIAGNOSTIC_PROFILE, dict(fixture.model_output))
    results: list[SessionResult] = []
    for fixture in fixtures:
        outcome = await synthesize(fixture.bundle, router=router, prompt=prompt, max_tokens=max_tokens)
        report = validate_insights(outcome.insights, fixture.bundle)
        predictions = predictions_from(report.insights)
        findings = findings_from(report.insights)
        results.append(
            SessionResult(
                fixture=fixture,
                predictions=predictions,
                dropped=tuple(item.as_dict() for item in report.dropped),
                cost_usd=float(getattr(outcome.usage, "cost_usd", 0.0) or 0.0),
                score=score_predictions(predictions, fixture.gold),
                findings=findings,
            )
        )
    return results


async def run_live(
    fixtures: Sequence[Fixture],
    *,
    prompt: str | None,
    max_tokens: int,
    budget: float,
) -> tuple[list[SessionResult], bool]:
    """Call the configured provider, stopping when the next call could exceed budget."""
    from llm_router.router import build_router

    router = build_router()
    results: list[SessionResult] = []
    spent = 0.0
    exhausted = False
    for fixture in fixtures:
        estimate = estimate_session_cost(fixture.bundle, max_tokens=max_tokens)
        if spent + estimate > budget:
            exhausted = True
            print(
                f"  budget stop before {fixture.name}: spent ${spent:.4f} + "
                f"estimate ${estimate:.4f} > ${budget:.4f}"
            )
            break
        outcome = await synthesize(fixture.bundle, router=router, prompt=prompt, max_tokens=max_tokens)
        spent += float(getattr(outcome.usage, "cost_usd", 0.0) or 0.0)
        report = validate_insights(outcome.insights, fixture.bundle)
        predictions = predictions_from(report.insights)
        findings = findings_from(report.insights)
        results.append(
            SessionResult(
                fixture=fixture,
                predictions=predictions,
                dropped=tuple(item.as_dict() for item in report.dropped),
                cost_usd=float(getattr(outcome.usage, "cost_usd", 0.0) or 0.0),
                score=score_predictions(predictions, fixture.gold),
                findings=findings,
            )
        )
    return results, exhausted


# --------------------------------------------------------------------------- #
# Reporting
# --------------------------------------------------------------------------- #
def build_report(
    results: Sequence[SessionResult],
    *,
    manifest: Path,
    thresholds: Mapping[str, Any],
    mode: str,
    budget: Mapping[str, Any] | None = None,
    v2: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    all_predictions = [item for result in results for item in result.predictions]
    all_gold = [item for result in results for item in result.fixture.gold]
    overall = score_predictions(all_predictions, all_gold)
    return {
        "generated_at": utcnow_iso(),
        "mode": mode,
        "manifest": str(manifest),
        "prompt_sha256": _prompt_fingerprint(),
        "prompt_sha256_v2": _prompt_fingerprint_v2(),
        "thresholds": dict(thresholds),
        "budget": dict(budget or {}),
        "v2": dict(v2 or {}),
        "sessions": [
            {
                "id": result.fixture.name,
                "gold": result.score["gold"],
                "predicted": result.score["predicted"],
                "matched": result.score["matched"],
                "recall": result.score["recall"],
                "precision": result.score["precision"],
                "dropped": list(result.dropped),
                "cost_usd": round(result.cost_usd, 6),
            }
            for result in results
        ],
        "by_taxonomy": overall["by_taxonomy"],
        "overall": {
            "gold": overall["gold"],
            "predicted": overall["predicted"],
            "matched": overall["matched"],
            "recall": overall["recall"],
            "precision": overall["precision"],
            "missed": overall["missed"],
            "false_positives": overall["false_positives"],
        },
        "passed": gate(overall["recall"], overall["precision"], thresholds),
    }


def _prompt_fingerprint() -> str:
    import hashlib

    return hashlib.sha256(default_prompt().encode("utf-8")).hexdigest()


def _prompt_fingerprint_v2() -> str:
    import hashlib

    return hashlib.sha256(v2_prompt().encode("utf-8")).hexdigest()


def print_report(report: Mapping[str, Any]) -> None:
    print(f"mode: {report['mode']}   manifest: {report['manifest']}")
    print(f"prompt sha256: {report['prompt_sha256']}")
    print("")
    print(f"{'session':28} {'gold':>4} {'pred':>4} {'match':>5} {'recall':>7} {'precis':>7}")
    for session in report["sessions"]:
        print(
            f"{session['id']:28} {session['gold']:>4} {session['predicted']:>4} "
            f"{session['matched']:>5} {session['recall']:>7.2f} {session['precision']:>7.2f}"
        )
    print("")
    print(f"{'taxonomy':24} {'gold':>4} {'pred':>4} {'match':>5} {'recall':>7} {'precis':>7}")
    for taxonomy, values in sorted(report["by_taxonomy"].items()):
        print(
            f"{taxonomy:24} {values['gold']:>4} {values['predicted']:>4} "
            f"{values['matched']:>5} {values['recall']:>7.2f} {values['precision']:>7.2f}"
        )
    overall = report["overall"]
    print("")
    print(
        f"overall (text taxonomies): recall {overall['recall']:.2f} "
        f"({overall['matched']}/{overall['gold']}) · precision {overall['precision']:.2f} "
        f"({overall['matched']}/{overall['predicted']})"
    )
    thresholds = report["thresholds"]
    print(
        f"thresholds: recall >= {thresholds.get('recall')} · "
        f"precision >= {thresholds.get('precision')} → "
        f"{'PASS' if report['passed'] else 'FAIL'}"
    )
    for item in overall["missed"]:
        print(f"  missed: {item['taxonomy']}/{item['pattern_key']}")
    for item in overall["false_positives"]:
        print(f"  false positive: {item['taxonomy']}/{item['pattern_key']}")
    budget = report.get("budget") or {}
    if budget:
        limit = budget.get("limit_usd")
        limit_text = f"${float(limit):.4f}" if limit is not None else "not set (offline)"
        print(
            f"budget: limit {limit_text} · spent "
            f"${float(budget.get('spent_usd') or 0):.4f} · estimated_total "
            f"${float(budget.get('estimated_usd') or 0):.4f}"
            + (" · EXHAUSTED" if budget.get("exhausted") else "")
        )
    v2 = report.get("v2") or {}
    if v2:
        print("")
        print(
            f"v2 (multimodal, {v2.get('mode')}): "
            + ("NOT MEASURED — " + str(v2.get("reason")) if not v2.get("measured") else "measured")
        )
        gates = v2.get("gates") or {}
        syntactic = gates.get("syntactic_recall") or {}
        phonetic = gates.get("phonetic_precision") or {}
        control = gates.get("native_control") or {}
        print(
            "  syntactic recall: "
            + _gate_text(syntactic, "recall")
            + f" (threshold {syntactic.get('threshold')})"
        )
        print(
            "  phonetic precision: "
            + _gate_text(phonetic, "precision")
            + f" (threshold {phonetic.get('threshold')})"
        )
        print(
            "  native control: "
            + (
                "not measured"
                if not control.get("measured")
                else f"{control.get('findings')} finding(s), {control.get('patterns')} pattern(s)"
            )
            + f" (threshold {control.get('threshold')} findings)"
        )
        print(
            "  v2 gate: "
            + (
                "NOT MEASURED"
                if v2.get("passed") is None
                else ("PASS" if v2.get("passed") else "FAIL")
            )
        )


def _gate_text(gate: Mapping[str, Any], metric: str) -> str:
    if not gate.get("measured"):
        return "not measured"
    value = gate.get("value")
    assert value is not None
    return f"{float(value):.2f} ({metric})"


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--manifest", default=str(DEFAULT_MANIFEST), help="golden manifest (YAML)")
    parser.add_argument("--dry-run", action="store_true", help="validate fixtures and print the plan; no call")
    parser.add_argument("--budget", type=float, default=None, help="maximum USD to spend (required by --live)")
    parser.add_argument("--limit", type=int, default=None, help="evaluate only the first N sessions")
    parser.add_argument("--prompt", default=None, help="prompt file to test instead of the canonical one")
    parser.add_argument("--live", action="store_true", help="call the configured provider instead of the fake router")
    parser.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS, help="output ceiling per call")
    parser.add_argument("--out", default=str(DEFAULT_REPORT), help="JSON report path")
    return parser.parse_args(argv)


def _load_prompt(path: str | None) -> str | None:
    if path is None:
        return None
    candidate = Path(path)
    if not candidate.is_absolute() and not candidate.is_file():
        candidate = ROOT / candidate
    if not candidate.is_file():
        raise EvalError(f"prompt not found at {path}")
    return candidate.read_text(encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    manifest_path = Path(args.manifest)
    try:
        manifest = load_manifest(manifest_path)
        fixtures = load_fixtures(manifest, limit=args.limit)
        v2_fixtures = load_v2_fixtures(manifest)
        validate_fixture_documents([*fixtures, *v2_fixtures])
        prompt = _load_prompt(args.prompt)
    except EvalError as error:
        print(f"Erro: {error} — Solução: corrija o manifesto/fixtures.", file=sys.stderr)
        return 2
    thresholds = dict(manifest.get("thresholds") or {})
    standards_v2 = v2_thresholds(manifest)
    estimates = [estimate_session_cost(fixture.bundle, max_tokens=args.max_tokens) for fixture in fixtures]
    total_estimate = round(sum(estimates), 6)
    if args.dry_run:
        print(f"dry run · manifest {manifest_path}")
        print(f"{'session':28} {'gold':>4} {'chars':>7} {'est. USD':>10}")
        for fixture, estimate in zip(fixtures, estimates, strict=True):
            characters = len(fixture.bundle.prompt_json())
            print(f"{fixture.name:28} {len(fixture.gold):>4} {characters:>7} {estimate:>10.4f}")
        print(f"total estimated live cost: ${total_estimate:.4f}")
        print(
            f"thresholds: recall >= {thresholds.get('recall')} · "
            f"precision >= {thresholds.get('precision')} · scoring taxonomies: "
            f"{', '.join(sorted(TEXT_TAXONOMIES))}"
        )
        print(
            f"v2 thresholds: syntactic recall >= {standards_v2['syntactic_recall']} · "
            f"phonetic precision >= {standards_v2['phonetic_precision']} · "
            f"native control <= {int(standards_v2['native_control_findings'])} finding(s)"
        )
        if v2_fixtures:
            print(f"{'v2 session':28} {'kind':16} {'gold':>4} {'gold-IPA':>9}")
            for fixture in v2_fixtures:
                kind = "native_control" if fixture.native_control else "phonetic"
                print(
                    f"{fixture.name:28} {kind:16} {len(fixture.gold):>4} "
                    f"{len(fixture.gold_pronunciation):>9}"
                )
        else:
            print("v2: no fixture in the manifest → gates NOT MEASURED")
        print("no model was called and no report was written")
        return 0
    if args.live:
        settings = get_settings()
        if not (settings.OPENROUTER_API_KEY or settings.OPENAI_API_KEY):
            print(
                "Erro: --live exige OPENROUTER_API_KEY ou OPENAI_API_KEY "
                "— Solução: configure a chave no .env (nunca no frontend).",
                file=sys.stderr,
            )
            return 2
        if args.budget is None or args.budget <= 0:
            print(
                "Erro: --live exige --budget > 0 — Solução: informe o teto em USD desta execução.",
                file=sys.stderr,
            )
            return 2
    if args.budget is not None and args.budget <= 0:
        print("Erro: --budget deve ser > 0 — Solução: informe um valor em USD.", file=sys.stderr)
        return 2
    if not args.live:
        print("offline mode: replaying the recorded model_output of each fixture")
        results = asyncio.run(run_offline(fixtures, prompt=prompt, max_tokens=args.max_tokens))
        exhausted = False
    else:
        print(f"live mode: budget ${args.budget:.4f}, estimated total ${total_estimate:.4f}")
        results, exhausted = asyncio.run(
            run_live(fixtures, prompt=prompt, max_tokens=args.max_tokens, budget=float(args.budget))
        )
    budget_report = {
        "limit_usd": args.budget,
        "spent_usd": round(sum(result.cost_usd for result in results), 6),
        "estimated_usd": total_estimate,
        "exhausted": exhausted,
    }
    v2_results = asyncio.run(run_offline(v2_fixtures, prompt=prompt, max_tokens=args.max_tokens))
    v2_report = build_v2_report(v2_results, thresholds=standards_v2)
    report = build_report(
        results,
        manifest=manifest_path,
        thresholds=thresholds,
        mode="live" if args.live else "offline-fixture",
        budget=budget_report,
        v2=v2_report,
    )
    print_report(report)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"report written to {out}")
    return 0 if report["passed"] and not v2_failed(v2_report) else 1


if __name__ == "__main__":
    raise SystemExit(main())

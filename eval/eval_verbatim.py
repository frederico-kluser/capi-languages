#!/usr/bin/env python3
"""Verbatim evaluator: literal transcript vs the annotated golden set (T4.2, §R4.3).

The point of Track 2 is that the *dialogue* STT normalises the learner away while
the verbatim pass keeps the evidence.  This evaluator proves it on
``eval/golden/manifest.yaml``:

* **error preservation** = annotated errors still visible in the transcript /
  annotated errors *that text can check at all*.  A dropped subject ("Is very
  important…") or a vowel swap spelled differently ("bed decision") is checkable
  in the transcript; a purely acoustic error whose annotation expects the correct
  spelling is **not** checkable from text and is reported separately as
  ``not_verifiable`` instead of being counted as a failure (that half belongs to
  the CAPT track, ``eval/eval_capt.py``, T5.1).
* **filler F1** = harmonic mean of precision and recall over the filler multiset
  (``um/uh/er/ah/like/you know`` plus the Portuguese fillers of a code-switching
  learner), against the annotation.  Target ≥ 0.7.
* **normalisation gap** = preservation(verbatim) − preservation(dialogue STT);
  the larger this number, the more the dialogue STT was hiding.  The target of
  T4.2 ("erros preservados ≥ 90% **melhor** que pelo STT do diálogo") is a large
  positive gap.

No second implementation of the metrics lives here: the filler lexicon, the
tokeniser and the per-turn metrics are imported from
``app.ext.verbatim.metrics`` — the module the worker uses — so the golden-set
numbers and the numbers persisted in ``ep.utterances`` cannot drift (T4.2,
deliverable 5).

Data sources
------------
The audio is not versioned.  Recordings exist (``H1``, human track) *and* a
transcript of each sample exists in one of two forms under ``--transcripts``:

* ``<id>.verbatim.json`` — a full provider payload (``text`` + timed ``words``),
  what ``--live`` writes: the metrics are computed from it, not just the text;
* ``<id>.verbatim.txt`` — the plain literal transcript, enough for preservation
  and filler F1.

The dialogue baseline comes from ``--dialogue-root/<id>.dialogue.txt`` (the
dialogue STT hypothesis for the same WAV).  Without it the normalisation gap is
``None`` — never a fabricated number.

Modes
-----
* **``--dry-run``** (default) — validates the manifest and prints the plan.  No
  provider, no network, no cost.  ``--self-check`` additionally scores the
  annotation against itself (a manifest consistency check, not a result).
* **``--transcripts DIR``** — scores transcripts produced earlier; zero cost.
* **``--live``** — transcribes every recorded WAV with the real AssemblyAI client
  (``stt_verbatim`` profile: ``disfluencies: true``, ``format_text: false``),
  checks the ``--budget`` *before* each call and writes the JSON report.

Exit codes: ``0`` (dry run OK, or the gate passed), ``1`` gate failed, ``2``
invalid usage/configuration.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

# Allow both `python -m eval.eval_verbatim` and `python eval/eval_verbatim.py`.
ROOT = Path(__file__).resolve().parents[1]
for _entry in (str(ROOT), str(ROOT / "backend")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

from app.ext.verbatim.metrics import (  # noqa: E402
    FluencyMetrics,
    Word,
    compute_metrics,
    filler_counts,
    filler_f1,
    tokenize,
    words_payload,
)
from eval.common import (  # noqa: E402
    AnnotatedError,
    Manifest,
    Sample,
    add_common_arguments,
    load_manifest,
    print_plan,
    require_live,
    write_report,
)

#: Gate of ROADMAP T4.2: errors preserved ≥ 90%, filler F1 ≥ 0.7.
PRESERVATION_TARGET = 0.90
FILLER_F1_TARGET = 0.70

#: Minimum checked annotations before the gate is allowed to fail a run.
MIN_GATE_SAMPLES = 5

#: Taxonomies whose evidence is a word that a normalising STT would rewrite.
SYNTACTIC_TAXONOMIES = {
    "pro_drop_syntax",
    "passive_overlap",
    "collocation_gap",
    "pragmatic_hedging",
}

#: The four acoustic taxonomies: only checkable from text when the annotation
#: spells the mispronunciation (T4.2, §R4.3).
ACOUSTIC_TAXONOMIES = {
    "pb_epenthesis",
    "pb_palatalization",
    "vowel_collapse",
    "stress_timing",
}

#: Seconds of audio per USD for ``stt_verbatim`` (0.21 USD/hour, §3.6).
USD_PER_SECOND = 0.21 / 3600.0

REPORT_DIR = ROOT / "eval" / "reports"


# --------------------------------------------------------------------------- #
# Preservation
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ErrorVerdict:
    """One annotated error, judged from a transcript."""

    taxonomy: str
    word: str
    preserved: bool
    #: False when text cannot decide (a purely acoustic error with no spelling cue).
    checkable: bool
    evidence: str = ""


@dataclass(frozen=True)
class PreservationResult:
    """Preservation of every annotated error of one sample, plus the gaps."""

    verdicts: tuple[ErrorVerdict, ...] = ()

    @property
    def checked(self) -> int:
        return sum(1 for verdict in self.verdicts if verdict.checkable)

    @property
    def preserved(self) -> int:
        return sum(1 for verdict in self.verdicts if verdict.checkable and verdict.preserved)

    @property
    def not_verifiable(self) -> int:
        return sum(1 for verdict in self.verdicts if not verdict.checkable)

    @property
    def preservation(self) -> float | None:
        return round(self.preserved / self.checked, 4) if self.checked else None

    @property
    def preservation_all(self) -> float | None:
        total = self.checked + self.not_verifiable
        return round(self.preserved / total, 4) if total else None

    def flags(self) -> list[bool]:
        """The T1.2 shape: ``False`` for a checkable miss *and* for "cannot tell"."""
        return [verdict.checkable and verdict.preserved for verdict in self.verdicts]

    def as_dict(self) -> dict[str, Any]:
        return {
            "checked": self.checked,
            "preserved": self.preserved,
            "not_verifiable": self.not_verifiable,
            "preservation": self.preservation,
            "errors": [
                {
                    "taxonomy": verdict.taxonomy,
                    "word": verdict.word,
                    "preserved": verdict.preserved,
                    "checkable": verdict.checkable,
                    "evidence": verdict.evidence,
                }
                for verdict in self.verdicts
            ],
        }


def _contains(tokens: list[str], needle: str) -> bool:
    wanted = tokenize(needle)
    if not wanted:
        return False
    size = len(wanted)
    return any(tokens[index : index + size] == wanted for index in range(len(tokens)))


def _substitutions(intended: str, expected: str) -> list[str]:
    """Tokens the annotation spells differently from the intended sentence."""
    source, target = tokenize(intended), tokenize(expected)
    replacements: list[str] = []
    for tag, _i1, _i2, j1, j2 in SequenceMatcher(a=source, b=target).get_opcodes():
        if tag == "replace":
            replacements.extend(target[j1:j2])
    return replacements


def judge_error(sample: Sample, error: AnnotatedError, tokens: list[str]) -> ErrorVerdict:
    """Decide whether ``error`` is still visible in the tokenised transcript."""
    word = error.word
    if error.taxonomy == "pro_drop_syntax":
        expected = tokenize(sample.expected_verbatim)
        if not expected or not tokens:
            return ErrorVerdict(error.taxonomy, word, False, False, "empty transcript")
        # A normalising model re-inserts the subject ("It is…", "I am…"): the
        # evidence is that the turn still *starts* with the verb of the annotation.
        kept = tokens[0] == expected[0]
        return ErrorVerdict(
            error.taxonomy, word, kept, True, f"first token {tokens[0]!r} vs {expected[0]!r}"
        )
    if error.taxonomy in SYNTACTIC_TAXONOMIES:
        found = _contains(tokens, word)
        return ErrorVerdict(error.taxonomy, word, found, True, "token present" if found else "gone")
    # Acoustic: checkable only when the annotation itself spells the substitution
    # (e.g. "bad" annotated as "bed"); otherwise it needs the CAPT track.
    replacements = _substitutions(sample.intended_text, sample.expected_verbatim)
    if not replacements:
        return ErrorVerdict(
            error.taxonomy,
            word,
            False,
            False,
            "acoustic error with no spelling cue (CAPT covers it)",
        )
    found = all(_contains(tokens, replacement) for replacement in replacements)
    return ErrorVerdict(
        error.taxonomy,
        word,
        found,
        True,
        f"expected spelling {' '.join(replacements)!r}",
    )


def preservation(sample: Sample, transcript: str) -> PreservationResult:
    """Judge every annotated error of ``sample`` against ``transcript``."""
    tokens = tokenize(transcript)
    return PreservationResult(
        tuple(judge_error(sample, error, tokens) for error in sample.errors)
    )


def error_preserved(sample: Sample, transcript: str) -> list[bool]:
    """T1.2-compatible wrapper: one boolean per annotated error.

    ``False`` means "not preserved **or** not checkable from text"; use
    :func:`preservation` when the difference matters.
    """
    return preservation(sample, transcript).flags()


# --------------------------------------------------------------------------- #
# Transcripts
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Transcript:
    """One sample's literal transcript, text-only or with timings."""

    text: str
    words: tuple[Word, ...] = ()
    duration_ms: float = 0.0
    source: str = ""


def load_transcript(path: Path) -> Transcript:
    """Read ``.json`` (provider payload) or ``.txt`` (plain literal text)."""
    if path.suffix.lower() == ".json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        return transcript_from_payload(payload, source=str(path))
    return Transcript(text=path.read_text(encoding="utf-8").strip(), source=str(path))


def transcript_from_payload(payload: dict[str, Any], *, source: str = "") -> Transcript:
    """Normalise a provider payload (or a saved ``words_json``) into a transcript."""
    if "words_json" in payload and isinstance(payload["words_json"], dict):
        payload = payload["words_json"]
    raw_words = payload.get("words") or []
    words: list[Word] = []
    for raw in raw_words:
        if not isinstance(raw, dict):
            continue
        start = raw.get("start", raw.get("start_ms"))
        end = raw.get("end", raw.get("end_ms"))
        text = str(raw.get("punctuated_word") or raw.get("text") or "").strip()
        if start is None or end is None or not text:
            continue
        words.append(Word(text, float(start), float(end)))
    duration = float(payload.get("audio_duration_ms") or 0.0)
    return Transcript(
        text=str(payload.get("text") or "").strip(),
        words=tuple(words),
        duration_ms=duration,
        source=source,
    )


def transcripts_for(manifest: Manifest, root: Path) -> dict[str, Transcript]:
    """Load ``<id>.verbatim.json``/``.txt`` for every sample of the manifest."""
    found: dict[str, Transcript] = {}
    if not root.is_dir():
        return found
    for sample in manifest.samples:
        for suffix in (".json", ".txt"):
            candidate = root / f"{sample.id}.verbatim{suffix}"
            if candidate.is_file():
                found[sample.id] = load_transcript(candidate)
                break
    return found


def dialogue_transcripts(manifest: Manifest, root: Path | None) -> dict[str, str]:
    """The dialogue STT hypothesis per sample (``<id>.dialogue.txt``), if any."""
    found: dict[str, str] = {}
    if root is None or not root.is_dir():
        return found
    for sample in manifest.samples:
        candidate = root / f"{sample.id}.dialogue.txt"
        if candidate.is_file():
            found[sample.id] = candidate.read_text(encoding="utf-8").strip()
    return found


# --------------------------------------------------------------------------- #
# Scoring
# --------------------------------------------------------------------------- #
def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 4) if values else None


def evaluate(
    manifest: Manifest,
    *,
    transcripts: dict[str, Transcript] | None = None,
    dialogue: dict[str, str] | None = None,
    samples: Sequence[Sample] | None = None,
) -> dict[str, Any]:
    """Score every sample that has a transcript; report what is missing.

    ``samples`` overrides the default population (the recorded ones) — the
    self-check scores the whole manifest, since the annotation needs no audio.
    """
    sources = transcripts or {}
    dialogue_texts = dialogue or {}
    population = list(samples if samples is not None else manifest.recorded())
    per_sample: list[dict[str, Any]] = []
    preserved = checked = not_verifiable = 0
    dialogue_preserved = dialogue_checked = 0
    predicted_fillers: dict[str, int] = {}
    truth_fillers: dict[str, int] = {}
    dialogue_fillers: dict[str, int] = {}
    verbatim_f1: list[float] = []
    dialogue_f1: list[float] = []
    metrics_by_sample: list[FluencyMetrics] = []
    missing: list[str] = []

    for sample in population:
        transcript = sources.get(sample.id)
        if transcript is None:
            missing.append(sample.id)
            continue
        result = preservation(sample, transcript.text)
        preserved += result.preserved
        checked += result.checked
        not_verifiable += result.not_verifiable
        predicted = filler_counts(transcript.text)
        annotated = filler_counts(sample.expected_verbatim)
        for surface, count in predicted.items():
            predicted_fillers[surface] = predicted_fillers.get(surface, 0) + count
        for surface, count in annotated.items():
            truth_fillers[surface] = truth_fillers.get(surface, 0) + count
        f1 = filler_f1(predicted, annotated)
        verbatim_f1.append(f1)

        baseline = dialogue_texts.get(sample.id)
        baseline_preservation = None
        baseline_f1 = None
        if baseline is not None:
            baseline_result = preservation(sample, baseline)
            dialogue_preserved += baseline_result.preserved
            dialogue_checked += baseline_result.checked
            baseline_preservation = baseline_result.preservation
            baseline_counts = filler_counts(baseline)
            for surface, count in baseline_counts.items():
                dialogue_fillers[surface] = dialogue_fillers.get(surface, 0) + count
            baseline_f1 = filler_f1(baseline_counts, annotated)
            dialogue_f1.append(baseline_f1)

        metrics = None
        if transcript.words:
            metrics = compute_metrics(transcript.words, duration_ms=transcript.duration_ms or None)
            metrics_by_sample.append(metrics)

        per_sample.append(
            {
                "id": sample.id,
                "kind": sample.kind,
                "source": transcript.source,
                "preservation": result.preservation,
                "checked": result.checked,
                "not_verifiable": result.not_verifiable,
                "preservation_all": result.preservation_all,
                "filler_f1": round(f1, 4),
                "dialogue_preservation": baseline_preservation,
                "dialogue_filler_f1": round(baseline_f1, 4) if baseline_f1 is not None else None,
                "errors": result.as_dict()["errors"],
                "metrics": metrics.as_dict() if metrics else None,
                "words_json": words_payload(
                    transcript.words, duration_ms=transcript.duration_ms or None, metrics=metrics
                )
                if metrics
                else None,
            }
        )

    verbatim_preservation = round(preserved / checked, 4) if checked else None
    dialogue_preservation = (
        round(dialogue_preserved / dialogue_checked, 4) if dialogue_checked else None
    )
    report: dict[str, Any] = {
        "evaluator": "verbatim",
        "manifest_version": manifest.version,
        "samples": len(manifest.samples),
        "recorded": len(manifest.recorded()),
        "population": len(population),
        "scored": len(per_sample),
        "missing_transcript": missing,
        "preservation": verbatim_preservation,
        "preservation_checked": checked,
        "preservation_not_verifiable": not_verifiable,
        "preservation_dialogue": dialogue_preservation,
        "normalisation_gap": (
            round(verbatim_preservation - dialogue_preservation, 4)
            if dialogue_preservation is not None and verbatim_preservation is not None
            else None
        ),
        # The gate is a corpus-level multiset F1: summing the counts of every
        # sample is the formula of §R4.3 and does not let a sample with no filler
        # opportunity dilute the score.
        "filler_f1": round(filler_f1(predicted_fillers, truth_fillers), 4)
        if truth_fillers or predicted_fillers
        else None,
        "filler_f1_macro": _mean(verbatim_f1),
        "filler_f1_dialogue": round(filler_f1(dialogue_fillers, truth_fillers), 4)
        if dialogue_fillers or truth_fillers
        else None,
        "annotated_fillers": sum(truth_fillers.values()),
        "metrics": {
            "wpm": _mean([m.wpm for m in metrics_by_sample if m.wpm is not None]),
            "articulation_rate": _mean(
                [m.articulation_rate for m in metrics_by_sample if m.articulation_rate is not None]
            ),
            "mean_length_run": _mean(
                [m.mean_length_run for m in metrics_by_sample if m.mean_length_run is not None]
            ),
            "fillers_per_100_words": _mean(
                [m.fillers_per_100_words for m in metrics_by_sample]
            ),
            "long_pause_count": _mean(
                [float(m.long_pause_count) for m in metrics_by_sample]
            ),
        },
        "thresholds": {
            "preservation": PRESERVATION_TARGET,
            "filler_f1": FILLER_F1_TARGET,
        },
        "per_sample": per_sample,
    }
    report["gate"] = gate(report)
    return report


def gate(report: dict[str, Any]) -> dict[str, Any]:
    """Apply the T4.2 thresholds; never fails a run with too little evidence."""
    preservation_value = report.get("preservation")
    f1_value = report.get("filler_f1")
    checked = int(report.get("preservation_checked") or 0)
    scored = int(report.get("scored") or 0)
    annotated_fillers = int(report.get("annotated_fillers") or 0)
    if checked < MIN_GATE_SAMPLES:
        return {
            "passed": None,
            "reason": f"only {checked} checkable annotations, need >= {MIN_GATE_SAMPLES}",
        }
    if annotated_fillers == 0:
        return {
            "passed": None,
            "reason": (
                "no filler is annotated in the golden set yet: the H1 free-speech "
                "samples have to be annotated before the F1 of §R4.3 can be measured"
            ),
        }
    failures: list[str] = []
    if preservation_value is None or preservation_value < PRESERVATION_TARGET:
        failures.append(f"preservation {preservation_value} < {PRESERVATION_TARGET}")
    if scored == 0 or f1_value is None or f1_value < FILLER_F1_TARGET:
        failures.append(f"filler F1 {f1_value} < {FILLER_F1_TARGET}")
    return {
        "passed": not failures,
        "failures": failures,
        "preservation_target": PRESERVATION_TARGET,
        "filler_f1_target": FILLER_F1_TARGET,
    }


def self_check(manifest: Manifest) -> dict[str, Any]:
    """Score the annotation against itself: validates the judge, not the model."""
    transcripts = {
        sample.id: Transcript(text=sample.expected_verbatim, source="annotation")
        for sample in manifest.samples
        if sample.expected_verbatim
    }
    report = evaluate(manifest, transcripts=transcripts, samples=manifest.samples)
    report["mode"] = "self-check"
    report["note"] = (
        "annotation vs annotation: every checkable error must be preserved; this "
        "proves the judge understands the manifest, not that AssemblyAI does"
    )
    return report


# --------------------------------------------------------------------------- #
# Live mode
# --------------------------------------------------------------------------- #
def audio_duration_ms(path: Path) -> float:
    """Duration of a WAV file (the budget check must not decode audio)."""
    import wave

    with wave.open(str(path), "rb") as reader:
        if reader.getframerate() <= 0:
            return 0.0
        return reader.getnframes() * 1000.0 / reader.getframerate()


def estimate_live_cost(manifest: Manifest, audio_root: Path) -> tuple[float, list[Sample]]:
    """USD of transcribing every recorded sample, and the files that exist."""
    present: list[Sample] = []
    total_s = 0.0
    for sample in manifest.recorded():
        path = sample.audio_path(audio_root)
        if not path.is_file():
            continue
        present.append(sample)
        total_s += audio_duration_ms(path) / 1000.0
    return round(total_s * USD_PER_SECOND, 6), present


def run_live(
    manifest: Manifest,
    audio_root: Path,
    *,
    budget_usd: float,
) -> tuple[dict[str, Transcript], dict[str, Any]]:
    """Transcribe every recorded sample with the real client (cost-bounded)."""
    from app.ext.verbatim.assemblyai import AssemblyAIClient

    estimated, present = estimate_live_cost(manifest, audio_root)
    if not present:
        raise SystemExit(
            "Erro: --live não tem gravações para transcrever — Solução: grave a H1 "
            "(§8) ou aponte --audio-root para os WAVs."
        )
    if estimated > budget_usd:
        raise SystemExit(
            f"Erro: custo estimado US$ {estimated:.4f} excede --budget US$ {budget_usd:.4f} — "
            "Solução: aumente o orçamento ou reduza as amostras."
        )
    client = AssemblyAIClient.from_settings()
    transcripts: dict[str, Transcript] = {}
    spent = 0.0
    usage: list[dict[str, Any]] = []

    async def transcribe_all() -> None:
        nonlocal spent
        try:
            for sample in present:
                data = sample.audio_path(audio_root).read_bytes()
                duration_s = audio_duration_ms(sample.audio_path(audio_root)) / 1000.0
                spent += duration_s * USD_PER_SECOND
                if spent > budget_usd:
                    raise SystemExit(
                        f"Erro: orçamento esgotado em {sample.id} (US$ {spent:.4f}) — "
                        "Solução: aumente --budget."
                    )
                result = await client.transcribe(data)
                transcripts[sample.id] = Transcript(
                    text=result.text,
                    words=result.words,
                    duration_ms=result.duration_ms(duration_s * 1000.0),
                    source="assemblyai",
                )
                usage.append(
                    {
                        "id": sample.id,
                        "duration_s": round(duration_s, 2),
                        "model": result.model,
                        "words": len(result.words),
                    }
                )
                print(f"  {sample.id}: {len(result.words)} words, {result.text[:60]!r}…")
        finally:
            await client.aclose()

    asyncio.run(transcribe_all())
    return transcripts, {"estimated_usd": estimated, "spent_usd": round(spent, 6), "calls": usage}


# --------------------------------------------------------------------------- #
# Report and CLI
# --------------------------------------------------------------------------- #
def default_report_path() -> Path:
    from app.ext.core.clock import utcnow

    stamp = utcnow().strftime("%Y%m%dT%H%M%SZ")
    return REPORT_DIR / f"verbatim_{stamp}.json"


def print_summary(report: dict[str, Any]) -> None:
    if report.get("mode") == "self-check":
        print(
            "self-check: the annotation scored against itself — proves the judge, "
            "not the provider"
        )
    print(
        f"preservation: {report['preservation']} "
        f"(checked {report['preservation_checked']}, "
        f"not verifiable {report['preservation_not_verifiable']}) · "
        f"filler F1: {report['filler_f1']} · "
        f"scored {report['scored']}/{report.get('population', report['recorded'])}"
    )
    if report.get("preservation_dialogue") is not None:
        print(
            f"dialogue STT: preservation {report['preservation_dialogue']} · "
            f"normalisation gap {report['normalisation_gap']} · "
            f"filler F1 {report['filler_f1_dialogue']}"
        )
    if report["missing_transcript"]:
        print(f"  missing transcript: {', '.join(report['missing_transcript'])}")
    gate_result = report["gate"]
    if gate_result.get("passed") is False:
        print("FAIL " + " · ".join(gate_result["failures"]))
    elif gate_result.get("passed") is True:
        print(
            f"PASS (preservation >= {PRESERVATION_TARGET}, filler F1 >= {FILLER_F1_TARGET})"
        )
    else:
        print(f"SKIP gate: {gate_result['reason']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_common_arguments(parser)
    parser.add_argument(
        "--transcripts",
        type=Path,
        default=None,
        help="directory with <id>.verbatim.json/.txt (default: eval/golden/transcripts)",
    )
    parser.add_argument(
        "--dialogue-root",
        type=Path,
        default=None,
        help="directory with <id>.dialogue.txt (the dialogue STT hypothesis)",
    )
    parser.add_argument(
        "--self-check",
        action="store_true",
        help="score the annotation against itself (manifest consistency only)",
    )
    args = parser.parse_args(argv)

    manifest = load_manifest(args.manifest)
    print_plan(manifest, evaluator="verbatim")

    if args.live:
        require_live("assemblyai", "ASSEMBLYAI_API_KEY")
        audio_root = args.audio_root or (manifest.audio_root and Path(manifest.audio_root))
        transcripts, cost = run_live(
            manifest, Path(audio_root or "golden"), budget_usd=float(args.budget)
        )
        dialogue = dialogue_transcripts(manifest, args.dialogue_root)
        report = evaluate(manifest, transcripts=transcripts, dialogue=dialogue)
        report["mode"] = "live"
        report["cost"] = cost
        print_summary(report)
        write_report(report, args.report or default_report_path())
        return 0 if report["gate"].get("passed") is not False else 1

    root = args.transcripts or (ROOT / "eval" / "golden" / "transcripts")
    transcripts = transcripts_for(manifest, root)
    if transcripts:
        report = evaluate(
            manifest,
            transcripts=transcripts,
            dialogue=dialogue_transcripts(manifest, args.dialogue_root),
        )
        report["mode"] = "offline"
        print_summary(report)
        write_report(report, args.report)
        return 0 if report["gate"].get("passed") is not False else 1

    if args.self_check:
        report = self_check(manifest)
        print_summary(report)
        write_report(report, args.report)
        return 0

    print(
        "DRY RUN: no transcripts yet.  The H1 recordings (ROADMAP §8) are the human "
        f"blocker; when they exist run `--live`, or drop <id>.verbatim.json in {root} "
        "and run with --transcripts."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

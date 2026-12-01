"""Azure payloads → canonical ``acoustic_evidence`` (ROADMAP T5.1, §4.1).

The canonical contract is ``content/schemas/acoustic_evidence.json``; the
Pydantic model in ``packages/contracts/models/acoustic_evidence.py`` is generated
from it (T1.1).  This module is the only producer of that evidence for the Azure
engine, and it validates every normalised payload with the generated model before
the worker persists it in ``ep.utterances.azure_capt_json`` — a payload that does
not satisfy §4.1 never reaches the database.

Two things are worth calling out:

* **Tolerant parsing.**  The short-audio REST endpoint flattens the scores onto
  the word (``Words[0].AccuracyScore``) while the SDK's JSON result nests them
  under ``PronunciationAssessment``; both shapes are read by the same helpers, so
  the REST and the SDK adapters produce identical evidence.
* **Merged segments.**  Audio longer than 30 s is assessed segment by segment
  (:func:`app.ext.capt.azure.segment_wav`); word offsets are shifted back onto the
  original timeline here, and the full-text scores are duration-weighted.  The
  en-US prosody pass of ADR-019 is merged onto the main pass by word index.

Nothing is invented: a field the provider does not return stays ``None`` (the
schema allows it), and a mismatch no taxonomy rule covers is left out of
``deviations`` (principle P3 — the LLM never judges pronunciation without
measured evidence).
"""

from __future__ import annotations

import importlib.util
import json
import logging
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.ext.capt import taxonomy_map
from app.ext.capt.azure import (
    MODE_SCRIPTED,
    MODE_SPONTANEOUS,
    PROSODY_CONFIDENCE_THRESHOLD,
    AzureAssessment,
    CaptNormalizationError,
    CaptNoSpeechError,
    CaptProviderError,
    LocalePass,
    check_recognition,
)
from app.ext.core.config import repo_root

logger = logging.getLogger(__name__)

#: Canonical JSON Schema of the evidence (ROADMAP §4.1).
SCHEMA_PATH = "content/schemas/acoustic_evidence.json"

#: Pydantic model generated from :data:`SCHEMA_PATH` by ``scripts/gen_models.py``.
MODEL_PATH = "packages/contracts/models/acoustic_evidence.py"

#: Import name of the generated module (never imported as a real package).
MODEL_MODULE = "app.ext.capt._generated_acoustic_evidence"

#: Provider ``ErrorType`` → ``acoustic_evidence`` enum value (contract §4.1).
ERROR_TYPES: dict[str, str] = {
    "none": "none",
    "mispronunciation": "mispronunciation",
    "omission": "omission",
    "insertion": "insertion",
    "unexpectedbreak": "unexpected_break",
    "missingbreak": "missing_break",
    "monotone": "monotone",
}

#: Provider offsets/durations are 100-nanosecond ticks (docs, REST response).
_TICKS_PER_MS = 10_000

_KEY_JUNK = re.compile(r"[^a-z]")


def _require_file(relative_path: str) -> Path:
    path = repo_root() / relative_path
    if not path.is_file():
        raise CaptNormalizationError(
            f"missing canonical contract {relative_path!r} at {path}; run "
            "`python scripts/roadmap_sync.py --write` and `scripts/gen_models.py --write`"
        )
    return path


@lru_cache(maxsize=1)
def evidence_schema() -> dict[str, Any]:
    """The ``acoustic_evidence`` JSON Schema, exactly as committed (read-only)."""
    path = _require_file(SCHEMA_PATH)
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise CaptNormalizationError(f"{SCHEMA_PATH} is not valid JSON: {error}") from error
    if not isinstance(document, dict) or not document.get("properties"):
        raise CaptNormalizationError(f"{SCHEMA_PATH} is not a JSON Schema object")
    return document


@lru_cache(maxsize=1)
def acoustic_evidence_model() -> Any:
    """The generated Pydantic ``AcousticEvidence`` model (loaded by path, cached)."""
    path = _require_file(MODEL_PATH)
    spec = importlib.util.spec_from_file_location(MODEL_MODULE, path)
    if spec is None or spec.loader is None:  # pragma: no cover - corrupt install
        raise CaptNormalizationError(f"cannot load the generated model at {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[MODEL_MODULE] = module
    try:
        spec.loader.exec_module(module)
    except Exception as error:  # noqa: BLE001 - a broken generated file is config
        raise CaptNormalizationError(
            f"cannot execute the generated model at {path}: {error}"
        ) from error
    model = getattr(module, "AcousticEvidence", None)
    if model is None:
        raise CaptNormalizationError(f"{MODEL_PATH} does not define AcousticEvidence")
    return model


def validate_evidence(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Validate one normalised payload against the canonical model (T1.1, §4.1)."""
    model = acoustic_evidence_model()
    try:
        validated = model.model_validate(dict(payload))
    except Exception as error:  # noqa: BLE001 - the contract rejects the payload
        raise CaptNormalizationError(
            f"normalised CAPT evidence does not satisfy {SCHEMA_PATH}: {error}"
        ) from error
    dumped: dict[str, Any] = validated.model_dump(mode="json")
    return dumped


# --------------------------------------------------------------------------- #
# Tolerant payload accessors (REST flattened vs SDK nested)
# --------------------------------------------------------------------------- #
def _as_number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(str(value)) if not isinstance(value, (int, float)) else float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in {float("inf"), float("-inf")}:
        return None
    return number


def _score(container: Mapping[str, Any], key: str) -> float | None:
    """Read a 0-100 score, flattened on the container or nested under the PA object."""
    nodes: list[Mapping[str, Any]] = [container]
    nested = container.get("PronunciationAssessment")
    if isinstance(nested, Mapping):
        nodes.append(nested)
    for node in nodes:
        number = _as_number(node.get(key))
        if number is not None:
            return max(0.0, min(100.0, number))
    return None


def _required_score(container: Mapping[str, Any], key: str, context: str) -> float:
    value = _score(container, key)
    if value is None:
        raise CaptNormalizationError(f"Azure payload has no {key} for {context} (T5.1)")
    return value


def _ticks(value: Any) -> int | None:
    number = _as_number(value)
    if number is None or number < 0:
        return None
    return int(round(number / _TICKS_PER_MS))


def _offset_ms(container: Mapping[str, Any]) -> int | None:
    for key in ("Offset", "offset"):
        ticks = _ticks(container.get(key))
        if ticks is not None:
            return ticks
    return None


def _duration_ms(container: Mapping[str, Any]) -> int | None:
    for key in ("Duration", "duration"):
        ticks = _ticks(container.get(key))
        if ticks is not None:
            return ticks
    return None


def error_type(value: Any) -> str:
    """Map a provider ``ErrorType`` onto the canonical enum (never invent one)."""
    key = _KEY_JUNK.sub("", str(value or "none").casefold())
    return ERROR_TYPES.get(key, "none")


def _error_key(value: Any) -> str:
    return _KEY_JUNK.sub("", str(value or "").casefold())


def _confidence(node: Any) -> float:
    if isinstance(node, Mapping):
        number = _as_number(node.get("Confidence"))
        return number or 0.0
    return _as_number(node) or 0.0


def _prosody_flags(raw_word: Mapping[str, Any]) -> tuple[bool, bool, bool]:
    """``(unexpected_break, missing_break, monotone)`` from the word ``Feedback``."""
    feedback = raw_word.get("Feedback")
    if not isinstance(feedback, Mapping):
        return (False, False, False)
    prosody = feedback.get("Prosody")
    if not isinstance(prosody, Mapping):
        return (False, False, False)
    break_node = prosody.get("Break")
    breaks = break_node if isinstance(break_node, Mapping) else {}
    break_types = {_error_key(item) for item in breaks.get("ErrorTypes") or ()}
    unexpected = "unexpectedbreak" in break_types or (
        _confidence(breaks.get("UnexpectedBreak")) >= PROSODY_CONFIDENCE_THRESHOLD
    )
    missing = "missingbreak" in break_types or (
        _confidence(breaks.get("MissingBreak")) >= PROSODY_CONFIDENCE_THRESHOLD
    )
    intonation_node = prosody.get("Intonation")
    intonation = intonation_node if isinstance(intonation_node, Mapping) else {}
    intonation_types = {_error_key(item) for item in intonation.get("ErrorTypes") or ()}
    monotone = "monotone" in intonation_types or (
        _confidence(intonation.get("Monotone")) >= PROSODY_CONFIDENCE_THRESHOLD
    )
    return (bool(unexpected), bool(missing), bool(monotone))


def _heard_alternative(raw_phoneme: Mapping[str, Any], expected: str) -> str | None:
    """The most likely *different* heard phoneme of ``NBestPhonemes``, if any."""
    candidates = raw_phoneme.get("NBestPhonemes")
    if not isinstance(candidates, Sequence) or isinstance(candidates, (str, bytes)):
        return None
    best_score = -1.0
    best_symbol: str | None = None
    expected_base = taxonomy_map.base_phoneme(expected)
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        symbol = str(candidate.get("Phoneme") or candidate.get("phoneme") or "").strip()
        if not symbol:
            continue
        score = _score(candidate, "AccuracyScore")
        if score is None:
            score = _as_number(candidate.get("Score"))
        if score is None:
            score = _as_number(candidate.get("Confidence"))
        value = 0.0 if score is None else score
        if taxonomy_map.base_phoneme(symbol) == expected_base:
            continue
        if value > best_score:
            best_score = value
            best_symbol = symbol
    return best_symbol


def _phoneme_matches(raw_word: Mapping[str, Any]) -> tuple[taxonomy_map.PhonemeMatch, ...]:
    entries = raw_word.get("Phonemes")
    if not isinstance(entries, Sequence) or isinstance(entries, (str, bytes)):
        return ()
    matches: list[taxonomy_map.PhonemeMatch] = []
    for raw in entries:
        if not isinstance(raw, Mapping):
            continue
        expected = str(raw.get("Phoneme") or raw.get("phoneme") or "").strip()
        if not expected:
            continue
        score = _score(raw, "AccuracyScore")
        matches.append(
            taxonomy_map.PhonemeMatch(
                expected=expected,
                heard=_heard_alternative(raw, expected),
                # A phoneme the provider did not score carries no error evidence.
                score=100.0 if score is None else score,
            )
        )
    return tuple(matches)


def _word_assessment(
    raw: Mapping[str, Any], *, segment_start_ms: int
) -> tuple[dict[str, Any], taxonomy_map.WordObservation] | None:
    text = str(raw.get("Word") or raw.get("word") or "").strip()
    if not text:
        return None
    matches = _phoneme_matches(raw)
    accuracy = _score(raw, "AccuracyScore")
    if accuracy is None:
        accuracy = (
            sum(match.score for match in matches) / len(matches) if matches else 0.0
        )
    word_error = error_type(raw.get("ErrorType"))
    unexpected, missing, monotone = _prosody_flags(raw)
    offset = _offset_ms(raw)
    duration = _duration_ms(raw)
    word = text[: taxonomy_map.MAX_WORD_CHARS]
    assessment: dict[str, Any] = {
        "word": word,
        "accuracy_score": round(accuracy, 4),
        "error_type": word_error,
        "offset_ms": None if offset is None else segment_start_ms + offset,
        "duration_ms": duration,
        "phonemes": [
            {
                "phoneme": match.expected[:40],
                "score": round(match.score, 4),
                "expected": True,
                "heard": None if match.heard is None else match.heard[:40],
            }
            for match in matches
        ],
    }
    observation = taxonomy_map.WordObservation(
        word=word,
        accuracy=accuracy,
        phonemes=matches,
        error_type=word_error,
        unexpected_break=unexpected,
        missing_break=missing,
        monotone=monotone,
    )
    return assessment, observation


@dataclass(slots=True)
class _ProsodyData:
    """Full-text prosody of one pass (score + break/intonation flags)."""

    score: float | None = None
    unexpected_break: bool = False
    missing_break: bool = False
    monotone: bool = False

    def merge(self, other: _ProsodyData) -> None:
        if other.score is not None:
            self.score = other.score if self.score is None else (self.score + other.score) / 2.0
        self.unexpected_break = self.unexpected_break or other.unexpected_break
        self.missing_break = self.missing_break or other.missing_break
        self.monotone = self.monotone or other.monotone


@dataclass(slots=True)
class _PassData:
    """Everything one locale pass contributes to the final evidence."""

    words: list[dict[str, Any]] = field(default_factory=list)
    observations: list[taxonomy_map.WordObservation] = field(default_factory=list)
    scores: dict[str, float] = field(default_factory=dict)
    weight_ms: float = 0.0
    prosody: _ProsodyData | None = None

    def add_score(self, key: str, value: float, weight: float) -> None:
        self.scores[key] = self.scores.get(key, 0.0) + value * weight

    def weighted(self, key: str) -> float | None:
        if key not in self.scores or self.weight_ms <= 0:
            return None
        return self.scores[key] / self.weight_ms


def _nbest(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    checked = check_recognition(payload)
    candidates = checked.get("NBest")
    if not isinstance(candidates, Sequence) or isinstance(candidates, (str, bytes)):
        raise CaptProviderError("Azure payload has no NBest list")
    for candidate in candidates:
        if isinstance(candidate, Mapping):
            return candidate
    raise CaptNoSpeechError("Azure returned an empty NBest list")


def _words_of(nbest: Mapping[str, Any]) -> Sequence[Any]:
    raw_words = nbest.get("Words")
    if not isinstance(raw_words, Sequence) or isinstance(raw_words, (str, bytes)):
        return ()
    return raw_words


def _pass_data(locale_pass: LocalePass) -> _PassData:
    """Flatten one locale pass: weighted full-text scores, words and observations."""
    data = _PassData()
    prosody: _ProsodyData | None = None
    for result in locale_pass.segments:
        nbest = _nbest(result.payload)
        weight = float(result.request.duration_ms or 0)
        data.weight_ms += weight
        for key in (
            "AccuracyScore",
            "FluencyScore",
            "CompletenessScore",
            "ProsodyScore",
            "PronScore",
        ):
            value = _score(nbest, key)
            if value is not None:
                data.add_score(key, value, weight)
        segment_prosody = _ProsodyData(score=_score(nbest, "ProsodyScore"))
        for raw in _words_of(nbest):
            if not isinstance(raw, Mapping):
                continue
            built = _word_assessment(raw, segment_start_ms=result.request.start_ms)
            if built is None:
                continue
            assessment, observation = built
            data.words.append(assessment)
            data.observations.append(observation)
            segment_prosody.unexpected_break |= observation.unexpected_break
            segment_prosody.missing_break |= observation.missing_break
            segment_prosody.monotone |= observation.monotone
        if segment_prosody.score is not None or any(
            (
                segment_prosody.unexpected_break,
                segment_prosody.missing_break,
                segment_prosody.monotone,
            )
        ):
            if prosody is None:
                prosody = segment_prosody
            else:
                prosody.merge(segment_prosody)
    data.prosody = prosody
    return data


def _merge_prosody(
    words: list[dict[str, Any]],
    observations: list[taxonomy_map.WordObservation],
    prosody_words: list[dict[str, Any]],
    prosody: list[taxonomy_map.WordObservation],
) -> tuple[list[dict[str, Any]], list[taxonomy_map.WordObservation]]:
    """Apply the en-US prosody pass onto the main pass (flags, and IPA if needed).

    The en-US pass is also the pass whose ``PhonemeAlphabet: IPA`` spoken
    candidates Azure documents (IPA spoken phonemes are en-US only, §R1).  When
    the plan locale is en-GB the main pass may return no heard candidates, so the
    prosody pass supplies the phoneme evidence for the very same words — the
    scores stay the plan-locale ones, only the expected-vs-heard pair moves.
    """
    if not prosody:
        return words, observations
    if len(observations) == len(prosody):
        merged: list[taxonomy_map.WordObservation] = []
        for index, (observation, other) in enumerate(zip(observations, prosody, strict=True)):
            phonemes = observation.phonemes
            main_heard = any(match.heard for match in observation.phonemes)
            other_heard = any(match.heard for match in other.phonemes)
            if not main_heard and other_heard and index < len(words):
                phonemes = other.phonemes
                if index < len(prosody_words) and prosody_words[index].get("phonemes"):
                    words[index] = {**words[index], "phonemes": prosody_words[index]["phonemes"]}
            merged.append(
                replace(
                    observation,
                    phonemes=phonemes,
                    error_type=(
                        other.error_type if other.error_type != "none" else observation.error_type
                    ),
                    unexpected_break=other.unexpected_break,
                    missing_break=other.missing_break,
                    monotone=other.monotone,
                )
            )
        return words, merged
    # Word counts differ (a segment was skipped): attach the aggregate flags to the
    # first observation so the finding still reaches the evidence.
    aggregate = taxonomy_map.WordObservation(
        word=observations[0].word if observations else "",
        accuracy=observations[0].accuracy if observations else 0.0,
    )
    aggregate = replace(
        aggregate,
        unexpected_break=any(item.unexpected_break for item in prosody),
        missing_break=any(item.missing_break for item in prosody),
        monotone=any(item.monotone for item in prosody),
    )
    if not observations:
        return words, observations
    if not any((aggregate.unexpected_break, aggregate.missing_break, aggregate.monotone)):
        return words, observations
    merged = [
        replace(
            observations[0],
            unexpected_break=aggregate.unexpected_break,
            missing_break=aggregate.missing_break,
            monotone=aggregate.monotone,
        ),
        *observations[1:],
    ]
    return words, merged


def _overall(main: _PassData) -> dict[str, Any]:
    accuracy = main.weighted("AccuracyScore")
    if accuracy is None:
        accuracy = (
            sum(word["accuracy_score"] for word in main.words) / len(main.words)
            if main.words
            else 0.0
        )
    return {
        "accuracy_score": round(accuracy, 4),
        "fluency_score": _rounded(main.weighted("FluencyScore")),
        "completeness_score": _rounded(main.weighted("CompletenessScore")),
        "prosody_score": _rounded(main.weighted("ProsodyScore")),
        "pron_score": _rounded(main.weighted("PronScore")),
        "cefr_score": None,
        "expected_score": None,
    }


def _rounded(value: float | None) -> float | None:
    return None if value is None else round(max(0.0, min(100.0, value)), 4)


def normalize_assessment(
    assessment: AzureAssessment,
    *,
    utterance_id: Any,
    mode: str,
    reference_text: str,
) -> dict[str, Any]:
    """Build the canonical evidence of one assessment (validated before returning).

    ``mode`` is ``scripted`` (the reference is the card's target sentence) or
    ``spontaneous`` (the reference is the validated verbatim of T4.2 — never the
    dialogue ``transcript_stream``).
    """
    if mode not in {MODE_SCRIPTED, MODE_SPONTANEOUS}:
        raise CaptNormalizationError(
            f"unknown CAPT mode {mode!r}; expected {MODE_SCRIPTED!r} or "
            f"{MODE_SPONTANEOUS!r}"
        )
    main = _pass_data(assessment.main)
    prosody_pass = assessment.prosody_pass
    prosody_data = _pass_data(prosody_pass) if prosody_pass and prosody_pass.segments else None
    words = main.words
    observations = list(main.observations)
    if prosody_data is not None and prosody_data.observations:
        words, observations = _merge_prosody(
            words, observations, prosody_data.words, prosody_data.observations
        )
    overall = _overall(main)
    prosody_available = any(
        locale_pass.prosody and locale_pass.segments for locale_pass in assessment.passes
    ) and (prosody_data is not None or main.prosody is not None)
    if prosody_data is not None and prosody_data.prosody is not None:
        if prosody_data.prosody.score is not None:
            overall["prosody_score"] = _rounded(prosody_data.prosody.score)
    merged_flags = (
        any(observation.unexpected_break for observation in observations),
        any(observation.missing_break for observation in observations),
        any(observation.monotone for observation in observations),
    )
    prosody_object: dict[str, Any] | None = None
    if prosody_available:
        prosody_object = {
            "unexpected_break": merged_flags[0],
            "missing_break": merged_flags[1],
            "monotone": merged_flags[2],
            "stress_score": None,
            "pitch_range": None,
            "all_pause_list": None,
        }
    text = str(reference_text or "").strip()
    payload = {
        "engine": "azure",
        "utterance_id": str(utterance_id),
        "mode": mode,
        "reference_text": text or None,
        "audio_duration_ms": int(max(assessment.audio_duration_ms, 0)),
        "overall": overall,
        "prosody": prosody_object,
        "words": words,
        "deviations": taxonomy_map.deviations(observations),
    }
    return validate_evidence(payload)


__all__ = [
    "ERROR_TYPES",
    "MODEL_MODULE",
    "MODEL_PATH",
    "SCHEMA_PATH",
    "acoustic_evidence_model",
    "error_type",
    "evidence_schema",
    "normalize_assessment",
    "validate_evidence",
]

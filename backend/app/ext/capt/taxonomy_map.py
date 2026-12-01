"""Phoneme deviations → PB→EN taxonomy (ROADMAP T5.1, §4.2, T0.4 content).

The evidence of ``content/schemas/acoustic_evidence.json`` labels a deviation with
one of the four **acoustic** taxonomy keys (:class:`~app.ext.capt.azure` produces
the raw phonemes).  This module is the only place that decides *which* key a heard
phoneme belongs to, and it never invents one: every rule points at a
``pattern_keys`` entry that ``content/taxonomy/pb_en.yaml`` already declares, and
the taxonomy names come from ``content/taxonomy/keys.yaml`` (both are generated
from ROADMAP §3.6 — read-only here, §0.1).

Rules implemented (the mechanisms are the ones documented in ``pb_en.yaml``):

* ``vowel_collapse`` — the tense/lax vowel merges of Brazilian Portuguese
  (``/ɪ/→/i/``, ``/æ/→/ɛ/``, ``/ʊ/→/u/``), pattern keys
  ``vowel_i_ih_merge`` / ``vowel_e_ae_merge`` / ``vowel_u_uh_merge``;
* ``pb_palatalization`` — ``/t/→[tʃ]`` and ``/d/→[dʒ]`` (``palatalization_*``);
* ``pb_epenthesis`` — an expected consonant heard as a vowel ([i] before an /s/
  cluster, [ɪd] after ``-ed``, a support vowel in a final coda);
* ``stress_timing`` — the prosody axis: ``UnexpectedBreak``/``MissingBreak``
  become ``even_syllable_timing`` and ``Monotone`` becomes
  ``lexical_stress_shift`` (the K1 §2 rhythm/loudness mechanisms).

A heard candidate that matches none of the tables is **not** mapped: the evidence
leaves the word score in place and no finding is fabricated (principle P3).
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from app.ext.capt.azure import MISPRONUNCIATION_THRESHOLD, CaptConfigurationError
from app.ext.core.config import read_yaml, taxonomy_keys

logger = logging.getLogger(__name__)

#: Editorial content of the taxonomy (T0.4; read-only — ROADMAP §4.2).
TAXONOMY_PATH = "content/taxonomy/pb_en.yaml"

#: The four taxonomy keys whose evidence is acoustic (§4.2 ``detect``).
ACOUSTIC_TAXONOMIES: tuple[str, ...] = (
    "pb_epenthesis",
    "pb_palatalization",
    "vowel_collapse",
    "stress_timing",
)

#: ``detect`` values that make a taxonomy key legible for this engine.
ACOUSTIC_DETECTORS = frozenset({"acoustic", "acoustic_prosody"})

#: Longest strings the canonical schema accepts (``acoustic_evidence.json``).
MAX_IPA_CHARS = 120
MAX_WORD_CHARS = 64
MAX_RULE_CHARS = 120

#: Vowel symbols of the IPA inventory Azure may return (base forms, no marks).
VOWEL_SYMBOLS = frozenset(
    {
        "i",
        "ɪ",
        "e",
        "ɛ",
        "æ",
        "a",
        "ɑ",
        "ɒ",
        "ɔ",
        "o",
        "u",
        "ʊ",
        "ʌ",
        "ə",
        "ɜ",
        "ɝ",
        "ɚ",
        "ɐ",
        "y",
        "ø",
        "œ",
    }
)

#: Tense/lax merges documented in ``pb_en.yaml`` (expected, heard) → pattern key.
VOWEL_COLLAPSE: dict[tuple[str, str], str] = {
    ("ɪ", "i"): "vowel_i_ih_merge",
    ("i", "ɪ"): "vowel_i_ih_merge",
    ("æ", "ɛ"): "vowel_e_ae_merge",
    ("ɛ", "æ"): "vowel_e_ae_merge",
    ("æ", "e"): "vowel_e_ae_merge",
    ("e", "æ"): "vowel_e_ae_merge",
    ("ʊ", "u"): "vowel_u_uh_merge",
    ("u", "ʊ"): "vowel_u_uh_merge",
}

#: Palatalisation of alveolar stops before a front vowel (expected, heard).
PALATALIZATION: dict[tuple[str, str], str] = {
    ("t", "tʃ"): "palatalization_t_before_i",
    ("d", "dʒ"): "palatalization_d_before_i",
    ("t", "ʧ"): "palatalization_t_before_i",
    ("d", "ʤ"): "palatalization_d_before_i",
}

#: Word-level prosody error type → (taxonomy, pattern key).
PROSODY_ERRORS: dict[str, tuple[str, str]] = {
    "unexpected_break": ("stress_timing", "even_syllable_timing"),
    "missing_break": ("stress_timing", "even_syllable_timing"),
    "monotone": ("stress_timing", "lexical_stress_shift"),
}

#: Symbols Azure/other engines spell differently; normalise before comparing.
_ALIASES: dict[str, str] = {
    "ʧ": "tʃ",
    "ʤ": "dʒ",
    "ɡ": "g",
    "ɹ": "r",
    "ɚ": "ə",
}
_MARKS = "ˈˌːˑ.ˌ‿ \t"


def base_phoneme(symbol: str) -> str:
    """Normalise one IPA symbol: drop stress/length marks, fold known variants."""
    text = str(symbol or "").strip()
    for mark in _MARKS:
        text = text.replace(mark, "")
    return _ALIASES.get(text, text)


@dataclass(frozen=True, slots=True)
class PhonemeMatch:
    """One expected phoneme and the most likely heard alternative, if any."""

    expected: str
    heard: str | None
    score: float

    @property
    def differs(self) -> bool:
        return bool(self.heard) and base_phoneme(str(self.heard)) != base_phoneme(self.expected)


@dataclass(frozen=True, slots=True)
class WordObservation:
    """The normaliser's view of one assessed word (input of the mapper)."""

    word: str
    accuracy: float
    phonemes: tuple[PhonemeMatch, ...] = ()
    error_type: str = "none"
    unexpected_break: bool = False
    missing_break: bool = False
    monotone: bool = False


@dataclass(frozen=True, slots=True)
class Deviation:
    """One schema-shaped ``acoustic_evidence.deviations`` entry."""

    taxonomy: str
    word: str
    expected_ipa: str
    heard_ipa: str
    score: float
    rule: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "taxonomy": self.taxonomy,
            "word": self.word,
            "expected_ipa": self.expected_ipa,
            "heard_ipa": self.heard_ipa,
            "score": round(float(self.score), 2),
            "rule": self.rule,
        }


@lru_cache(maxsize=1)
def pb_en() -> dict[str, Any]:
    """The ``content/taxonomy/pb_en.yaml`` document (T0.4 editorial content)."""
    document = read_yaml(TAXONOMY_PATH)
    taxonomy = document.get("taxonomy")
    if not isinstance(taxonomy, Mapping):
        raise CaptConfigurationError(f"{TAXONOMY_PATH} has no taxonomy mapping")
    return dict(taxonomy)


def _pattern_keys(taxonomy: str) -> tuple[str, ...]:
    node = pb_en().get(taxonomy) or {}
    keys = node.get("pattern_keys") if isinstance(node, Mapping) else None
    return tuple(str(key) for key in (keys or ()))


def mapping_problems() -> list[str]:
    """Every way the canonical taxonomy content and the mapper disagree."""
    problems: list[str] = []
    canonical = set((taxonomy_keys().get("taxonomy") or {}).keys())
    acoustic = set(ACOUSTIC_TAXONOMIES)
    missing = acoustic - canonical
    if missing:
        problems.append(f"acoustic taxonomies missing from keys.yaml: {sorted(missing)}")
    content = pb_en()
    content_keys = set(content)
    if content_keys != canonical:
        problems.append(
            f"pb_en.yaml taxonomy keys differ from keys.yaml: {sorted(content_keys ^ canonical)}"
        )
    for taxonomy in ACOUSTIC_TAXONOMIES:
        node = content.get(taxonomy)
        if not isinstance(node, Mapping):
            problems.append(f"{taxonomy} is not described in {TAXONOMY_PATH}")
            continue
        if str(node.get("detect")) not in ACOUSTIC_DETECTORS:
            problems.append(f"{taxonomy} is not acoustic in {TAXONOMY_PATH}")
        if not _pattern_keys(taxonomy):
            problems.append(f"{taxonomy} has no pattern_keys in {TAXONOMY_PATH}")
    rules: dict[str, Sequence[str]] = {
        "vowel_collapse": tuple(VOWEL_COLLAPSE.values()),
        "pb_palatalization": tuple(PALATALIZATION.values()),
        "pb_epenthesis": (
            "epenthesis_initial_s_cluster",
            "epenthesis_ed_suffix",
            "epenthesis_final_coda",
        ),
        "stress_timing": tuple(key for _, key in PROSODY_ERRORS.values()),
    }
    for taxonomy, used in rules.items():
        known = set(_pattern_keys(taxonomy))
        for pattern_key in sorted(set(used)):
            if pattern_key not in known:
                problems.append(
                    f"rule {pattern_key!r} is not a pattern key of {taxonomy} in "
                    f"{TAXONOMY_PATH}"
                )
    return problems


_ready = False


def validate_mapping() -> None:
    """Validate the mapper against the canonical content, once per process."""
    global _ready
    if _ready:
        return
    problems = mapping_problems()
    if problems:
        raise CaptConfigurationError("invalid acoustic taxonomy mapping: " + "; ".join(problems))
    _ready = True


def _ipa(phonemes: Iterable[str]) -> str:
    return "".join(str(phoneme).strip() for phoneme in phonemes).strip()


def _truncate(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[:limit]


def _epenthesis_rule(word: str, index: int, total: int, expected: str) -> str:
    lowered = word.strip(" .,!?;:").lower()
    final = index == total - 1
    if final and lowered.endswith("ed") and expected in {"t", "d"}:
        return "epenthesis_ed_suffix"
    if index == 0 and expected == "s":
        return "epenthesis_initial_s_cluster"
    if final:
        return "epenthesis_final_coda"
    return "epenthesis_initial_s_cluster"


def _phoneme_rule(
    observation: WordObservation,
) -> list[tuple[str, str, str, str, float]]:
    """``(taxonomy, pattern_key, expected, heard, score)`` for every mapped phoneme."""
    rules: list[tuple[str, str, str, str, float]] = []
    total = len(observation.phonemes)
    # Azure documents a word as a mispronunciation when its accuracy is below 60;
    # the same boundary keeps a confident phoneme from being reported as a finding
    # just because an NBest candidate exists (P3: evidence, not noise).
    word_is_error = observation.accuracy < MISPRONUNCIATION_THRESHOLD
    for index, phoneme in enumerate(observation.phonemes):
        if not phoneme.differs or phoneme.heard is None:
            continue
        if not word_is_error and phoneme.score >= MISPRONUNCIATION_THRESHOLD:
            continue
        expected = base_phoneme(phoneme.expected)
        heard = base_phoneme(phoneme.heard)
        if not expected or not heard or expected == heard:
            continue
        pattern_key = VOWEL_COLLAPSE.get((expected, heard))
        if pattern_key is not None:
            rules.append(
                ("vowel_collapse", pattern_key, phoneme.expected, phoneme.heard, phoneme.score)
            )
            continue
        pattern_key = PALATALIZATION.get((expected, heard))
        if pattern_key is not None:
            if expected == "t" and index == total - 1:
                pattern_key = "palatalization_final_t"
            rules.append(
                ("pb_palatalization", pattern_key, phoneme.expected, phoneme.heard, phoneme.score)
            )
            continue
        if expected not in VOWEL_SYMBOLS and heard in VOWEL_SYMBOLS:
            rules.append(
                (
                    "pb_epenthesis",
                    _epenthesis_rule(observation.word, index, total, expected),
                    phoneme.expected,
                    phoneme.heard,
                    phoneme.score,
                )
            )
    return rules


def deviations_for(observation: WordObservation) -> tuple[Deviation, ...]:
    """Map one word's phoneme/prosody observations onto the PB→EN taxonomy."""
    validate_mapping()
    word = _truncate(str(observation.word).strip(), MAX_WORD_CHARS) or "?"
    if not observation.phonemes and observation.error_type == "none":
        return ()
    expected_ipa = _ipa(phoneme.expected for phoneme in observation.phonemes)
    heard_ipa = _ipa(
        phoneme.heard or phoneme.expected for phoneme in observation.phonemes
    ) if observation.phonemes else ""
    entries: dict[tuple[str, str], Deviation] = {}
    for taxonomy, pattern_key, expected, heard, score in _phoneme_rule(observation):
        key = (taxonomy, pattern_key)
        rule = _truncate(f"{pattern_key}: {expected}→{heard}", MAX_RULE_CHARS)
        candidate = Deviation(
            taxonomy=taxonomy,
            word=word,
            expected_ipa=_truncate(expected_ipa or expected, MAX_IPA_CHARS),
            heard_ipa=_truncate(heard_ipa or heard, MAX_IPA_CHARS),
            score=score,
            rule=rule,
        )
        current = entries.get(key)
        if current is None or candidate.score < current.score:
            entries[key] = candidate
    if observation.error_type in PROSODY_ERRORS and expected_ipa:
        taxonomy, pattern_key = PROSODY_ERRORS[observation.error_type]
        rule = _truncate(
            f"{pattern_key}: {observation.error_type.replace('_', ' ')}", MAX_RULE_CHARS
        )
        entries.setdefault(
            (taxonomy, pattern_key),
            Deviation(
                taxonomy=taxonomy,
                word=word,
                expected_ipa=_truncate(expected_ipa, MAX_IPA_CHARS),
                heard_ipa=_truncate(heard_ipa or expected_ipa, MAX_IPA_CHARS),
                score=observation.accuracy,
                rule=rule,
            ),
        )
    return tuple(entries.values())


def deviations(observations: Iterable[WordObservation]) -> list[dict[str, Any]]:
    """Every schema-shaped deviation of an assessment, in word order."""
    return [
        deviation.as_dict()
        for observation in observations
        for deviation in deviations_for(observation)
    ]


__all__ = [
    "ACOUSTIC_DETECTORS",
    "ACOUSTIC_TAXONOMIES",
    "MAX_IPA_CHARS",
    "MAX_RULE_CHARS",
    "MAX_WORD_CHARS",
    "PALATALIZATION",
    "PROSODY_ERRORS",
    "TAXONOMY_PATH",
    "VOWEL_COLLAPSE",
    "VOWEL_SYMBOLS",
    "Deviation",
    "PhonemeMatch",
    "WordObservation",
    "base_phoneme",
    "deviations",
    "deviations_for",
    "mapping_problems",
    "pb_en",
    "validate_mapping",
]

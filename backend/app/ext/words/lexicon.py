"""Local lexicon: CMUdict pronunciations and frequency bands (ROADMAP T3.6, §4.5).

The vocabulary game needs three things that must not depend on a paid provider
(ROADMAP §4.5, T3.6):

* the **IPA** of a word, so the feedback can show the expected sound;
* **phonetic neighbours**, to build the listen-step distractors (IPA edit
  distance ≤ 2 — ``config/flags.yaml['word_game']['distractors']
  ['listen_max_ipa_edit']``);
* **homophones**, which the listen step must never offer as an option, plus a
  **frequency band** to rank candidate distractors.

All of it ships with the repository, under ``content/lexicon/``:

``cmudict_subset.dict``
    A subset of CMUdict (BSD-2-Clause, see ``THIRD_PARTY_NOTICES.txt`` [8]) in the
    CMUdict line format, extended with a broad General American IPA column:
    ``term(\\<n>)? <ARPAbet phones> /<ipa>/``. The ARPAbet→IPA conversion happened
    once, offline (T3.6); the shipped IPA is reviewed data, so nothing here
    converts phonemes at run time.
``frequency.txt``
    The word-frequency bands (``[band N]`` sections), authored for this project;
    see the file header for provenance and licence.
``false_friends_pt.yaml``
    Portuguese false friends used as translate-step distractors.

Everything is read once per process and cached; :func:`clear_lexicon_cache`
drops the cache for tests that rewrite the files.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from functools import cache, lru_cache
from pathlib import Path
from typing import Final

import yaml

from app.ext.core.config import repo_root

#: Canonical data files, relative to the repository root.
CMUDICT_PATH: Final = "content/lexicon/cmudict_subset.dict"
FREQUENCY_PATH: Final = "content/lexicon/frequency.txt"
FALSE_FRIENDS_PATH: Final = "content/lexicon/false_friends_pt.yaml"

#: Default IPA edit distance for a phonetic neighbour (§4.5: "distância ≤ 2").
DEFAULT_MAX_EDIT_DISTANCE: Final = 2

#: Default edit distance for an orthographic neighbour ("vizinhos ortográficos").
DEFAULT_MAX_ORTHOGRAPHIC_DISTANCE: Final = 2

STRESS_MARKS: Final = "ˈˌ"
SLASHES: Final = "/[]"

_BAND_RE = re.compile(r"^\[band (\d+)\]$")
_VARIANT_RE = re.compile(r"\(\d+\)$")

#: Longest-match first: affricates, long vowels, diphthongs and then single symbols.
PHONEMES: Final[tuple[str, ...]] = tuple(
    sorted(
        (
            "tʃ",
            "dʒ",
            "aɪ",
            "aʊ",
            "eɪ",
            "oʊ",
            "ɔɪ",
            "iː",
            "uː",
            "ɑː",
            "ɔː",
            "ɜː",
            "ɪ",
            "ɛ",
            "æ",
            "ʌ",
            "ʊ",
            "ə",
            "ɑ",
            "ɔ",
            "ɝ",
            "ɚ",
            "i",
            "u",
            "e",
            "o",
            "a",
            "b",
            "d",
            "f",
            "g",
            "ɡ",
            "h",
            "j",
            "k",
            "l",
            "m",
            "n",
            "p",
            "r",
            "ɹ",
            "s",
            "t",
            "v",
            "w",
            "z",
            "ʃ",
            "ʒ",
            "θ",
            "ð",
            "ŋ",
        ),
        key=len,
        reverse=True,
    )
)


class LexiconError(RuntimeError):
    """Raised when a lexicon data file is missing or malformed."""


@dataclass(frozen=True, slots=True)
class FalseFriend:
    """One entry of ``content/lexicon/false_friends_pt.yaml``."""

    term: str
    pt_trap: str
    note_pt: str


def normalise_term(term: str) -> str:
    """Lowercase/trim a term for lookups (see :func:`app.ext.words.bank.term_norm`)."""
    return re.sub(r"\s+", " ", term.strip().casefold())


@cache
def ipa_phonemes(ipa: str) -> tuple[str, ...]:
    """Split a broad IPA transcription into phoneme tokens (stress marks dropped).

    ``"/ˈæktʃuːəli/"`` → ``("æ", "k", "tʃ", "uː", "ə", "l", "i")``. Unknown symbols
    become one-token entries so a distance is still defined for edited data.
    """
    text = ipa.strip()
    for mark in SLASHES:
        text = text.replace(mark, "")
    for mark in STRESS_MARKS:
        text = text.replace(mark, "")
    tokens: list[str] = []
    index = 0
    while index < len(text):
        for phoneme in PHONEMES:
            if text.startswith(phoneme, index):
                tokens.append(phoneme)
                index += len(phoneme)
                break
        else:  # pragma: no cover - only for hand-edited data with unknown symbols
            tokens.append(text[index])
            index += 1
    return tuple(tokens)


def _edit_distance(left: tuple[str, ...], right: tuple[str, ...]) -> int:
    """Levenshtein distance over token sequences (insertions/edits/deletions)."""
    if left == right:
        return 0
    if not left:
        return len(right)
    if not right:
        return len(left)
    previous = list(range(len(right) + 1))
    for row, left_item in enumerate(left, start=1):
        current = [row]
        for column, right_item in enumerate(right, start=1):
            insert = current[column - 1] + 1
            delete = previous[column] + 1
            substitute = previous[column - 1] + (left_item != right_item)
            current.append(min(insert, delete, substitute))
        previous = current
    return previous[-1]


def ipa_distance(left: str, right: str) -> int:
    """Phoneme edit distance between two IPA transcriptions."""
    return _edit_distance(ipa_phonemes(left), ipa_phonemes(right))


def orthographic_distance(left: str, right: str) -> int:
    """Letter edit distance between two spellings (case-insensitive)."""
    return _edit_distance(tuple(normalise_term(left)), tuple(normalise_term(right)))


def phonetic_similarity(left: str, right: str) -> float:
    """0–1 confusability from the IPA edit distance (1 = identical phonemes)."""
    return _sequence_similarity(ipa_phonemes(left), ipa_phonemes(right))


def orthographic_similarity(left: str, right: str) -> float:
    """0–1 confusability from the spelling edit distance (1 = identical)."""
    return _sequence_similarity(tuple(normalise_term(left)), tuple(normalise_term(right)))


def _sequence_similarity(left: tuple[str, ...], right: tuple[str, ...]) -> float:
    longest = max(len(left), len(right))
    if longest == 0:
        return 1.0
    return max(0.0, 1.0 - _edit_distance(left, right) / longest)


@dataclass(frozen=True, slots=True)
class Lexicon:
    """The shipped lexicon: pronunciations, frequency bands and false friends."""

    #: ``term -> all of its IPA transcriptions``; the first entry is the most common.
    pronunciations: dict[str, tuple[str, ...]]
    #: ``term -> Zipf-like band`` (1 = most frequent).
    bands: dict[str, int]
    #: ``term -> the Portuguese false friend`` used as a translate-step distractor.
    false_friends: dict[str, FalseFriend]
    #: ``term -> where its IPA came from`` (``cmudict`` or ``model``).
    ipa_sources: dict[str, str]

    # -- pronunciation -----------------------------------------------------
    def __contains__(self, term: str) -> bool:
        return normalise_term(term) in self.pronunciations

    def known(self, term: str) -> bool:
        """True when the lexicon has a pronunciation or a frequency band for ``term``."""
        normalised = normalise_term(term)
        return normalised in self.pronunciations or normalised in self.bands

    def terms(self) -> tuple[str, ...]:
        """Every term with a pronunciation, in data-file order."""
        return tuple(self.pronunciations)

    def pronunciations_for(self, term: str) -> tuple[str, ...]:
        """Every IPA variant of ``term`` (empty when the lexicon has none)."""
        return self.pronunciations.get(normalise_term(term), ())

    def ipa(self, term: str) -> str | None:
        """Most common IPA of ``term``, or ``None`` when it is not in the lexicon."""
        variants = self.pronunciations_for(term)
        return variants[0] if variants else None

    def ipa_source(self, term: str) -> str:
        """``cmudict`` when the pronunciation is grounded in the dictionary."""
        return self.ipa_sources.get(normalise_term(term), "none")

    def spoken_as(self, term: str, ipa: str | None) -> bool:
        """True when ``ipa`` is one of the term's lexicon pronunciations.

        Used by the enricher: a model answer may pick the variant that matches the
        taught sense (``live`` as a verb is /lɪv/, not /laɪv/), but it may not
        invent a pronunciation the dictionary does not support.
        """
        if not ipa:
            return False
        wanted = ipa_phonemes(ipa)
        return any(ipa_phonemes(variant) == wanted for variant in self.pronunciations_for(term))

    # -- homophones --------------------------------------------------------
    def homophones(self, term: str) -> tuple[str, ...]:
        """English words pronounced exactly like ``term`` (any variant counts).

        Matches on phoneme sequences, so ``read`` is a homophone of ``red`` *and*
        of ``reed``: by sound alone the learner cannot tell them apart.
        """
        normalised = normalise_term(term)
        wanted = {ipa_phonemes(variant) for variant in self.pronunciations_for(normalised)}
        if not wanted:
            return ()
        found: set[str] = set()
        for candidate, variants in self.pronunciations.items():
            if candidate == normalised:
                continue
            if any(ipa_phonemes(variant) in wanted for variant in variants):
                found.add(candidate)
        return tuple(sorted(found, key=self.rank))

    # -- neighbours --------------------------------------------------------
    def phonetic_neighbours(
        self, term: str, max_edit_distance: int = DEFAULT_MAX_EDIT_DISTANCE
    ) -> tuple[tuple[str, int], ...]:
        """Terms within ``max_edit_distance`` phonemes of ``term``, nearest first.

        Homophones (distance 0) are **not** filtered here: this is a lexical
        primitive, and the listen step's "no homophone" rule belongs to
        :mod:`app.ext.words.distractors`.
        """
        normalised = normalise_term(term)
        variants = self.pronunciations_for(normalised)
        if not variants:
            return ()
        best: list[tuple[str, int]] = []
        for candidate, candidate_variants in self.pronunciations.items():
            if candidate == normalised:
                continue
            distance = min(
                ipa_distance(variant, other)
                for variant in variants
                for other in candidate_variants
            )
            if distance <= max_edit_distance:
                best.append((candidate, distance))
        best.sort(key=lambda item: (item[1], self.rank(item[0])))
        return tuple(best)

    def orthographic_neighbours(
        self, term: str, max_edit_distance: int = DEFAULT_MAX_ORTHOGRAPHIC_DISTANCE
    ) -> tuple[tuple[str, int], ...]:
        """Terms whose spelling is within ``max_edit_distance`` letters of ``term``."""
        normalised = normalise_term(term)
        vocabulary = [candidate for candidate in self.pronunciations if candidate != normalised]
        best: list[tuple[str, int]] = []
        for candidate in vocabulary:
            distance = orthographic_distance(normalised, candidate)
            if distance <= max_edit_distance:
                best.append((candidate, distance))
        best.sort(key=lambda item: (item[1], self.rank(item[0])))
        return tuple(best)

    # -- frequency ---------------------------------------------------------
    def frequency_band(self, term: str) -> int | None:
        """Zipf-like band of ``term`` (1 = most frequent), or ``None`` if unknown."""
        return self.bands.get(normalise_term(term))

    def rank(self, term: str) -> tuple[int, str]:
        """Sort key: frequent words first, then alphabetical."""
        normalised = normalise_term(term)
        return (self.bands.get(normalised, 99), normalised)

    # -- false friends -----------------------------------------------------
    def false_friend(self, term: str) -> FalseFriend | None:
        """The Portuguese trap of ``term``, when the curated list has one."""
        return self.false_friends.get(normalise_term(term))

    def all_false_friends(self) -> tuple[FalseFriend, ...]:
        """Every curated false friend, in file order."""
        return tuple(self.false_friends.values())


def _read_pronunciations(path: Path) -> tuple[dict[str, tuple[str, ...]], dict[str, str]]:
    if not path.is_file():
        raise LexiconError(f"missing lexicon file {path} (content/lexicon, ROADMAP T3.6)")
    pronunciations: dict[str, list[str]] = defaultdict(list)
    sources: dict[str, str] = {}
    for number, raw in enumerate(path.read_text(encoding="utf-8").split("\n"), start=1):
        line = raw.strip()
        if not line or line.startswith(";;;") or line.startswith("#"):
            continue
        fields = [field.strip() for field in line.split("\t")]
        term = _VARIANT_RE.sub("", fields[0].lower())
        ipa = ""
        source = "cmudict"
        for field in fields[1:]:
            if field.startswith("/") and field.endswith("/"):
                ipa = field
            elif field.startswith(";"):
                marker = field.lstrip("; ").strip()
                if marker == "model":
                    source = "model"
        if not term or not ipa:
            raise LexiconError(f"{path.name}:{number}: expected '<term>\\t<arpabet>\\t/<ipa>/'")
        pronunciations[term].append(ipa)
        sources.setdefault(term, source)
    if not pronunciations:
        raise LexiconError(f"{path} contains no pronunciations")
    return {term: tuple(variants) for term, variants in pronunciations.items()}, sources


def _read_bands(path: Path) -> dict[str, int]:
    if not path.is_file():
        raise LexiconError(f"missing lexicon file {path} (content/lexicon, ROADMAP T3.6)")
    bands: dict[str, int] = {}
    band = 0
    for raw in path.read_text(encoding="utf-8").split("\n"):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = _BAND_RE.match(line)
        if match:
            band = int(match.group(1))
            continue
        if band == 0:
            raise LexiconError(f"{path.name}: words before the first '[band N]' header")
        for word in line.split():
            bands.setdefault(word.casefold(), band)
    if not bands:
        raise LexiconError(f"{path} contains no words")
    return bands


def _read_false_friends(path: Path) -> dict[str, FalseFriend]:
    if not path.is_file():
        raise LexiconError(f"missing lexicon file {path} (content/lexicon, ROADMAP T3.6)")
    document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    entries: dict[str, FalseFriend] = {}
    for item in document.get("items") or []:
        if not isinstance(item, dict):
            raise LexiconError(f"{path.name}: every item must be a mapping")
        term = normalise_term(str(item.get("term", "")))
        trap = str(item.get("pt_trap", "")).strip()
        note = str(item.get("note_pt", "")).strip()
        if not term or not trap:
            raise LexiconError(f"{path.name}: item {item!r} needs 'term' and 'pt_trap'")
        entries[term] = FalseFriend(term=term, pt_trap=trap, note_pt=note)
    return entries


@lru_cache(maxsize=1)
def get_lexicon() -> Lexicon:
    """The process-wide lexicon (read once from ``content/lexicon/``)."""
    root = repo_root()
    pronunciations, sources = _read_pronunciations(root / CMUDICT_PATH)
    return Lexicon(
        pronunciations=pronunciations,
        bands=_read_bands(root / FREQUENCY_PATH),
        false_friends=_read_false_friends(root / FALSE_FRIENDS_PATH),
        ipa_sources=sources,
    )


def clear_lexicon_cache() -> None:
    """Drop the cached lexicon (tests that point ``EP_REPO_ROOT`` elsewhere)."""
    get_lexicon.cache_clear()
    ipa_phonemes.cache_clear()


# -- module-level helpers (the surface the deliverable names) ---------------
def ipa_for(term: str) -> str | None:
    """Most common IPA of ``term`` (e.g. ``"/siː/"``), or ``None``."""
    return get_lexicon().ipa(term)


def homophones(term: str) -> tuple[str, ...]:
    """English words pronounced exactly like ``term`` (``sea`` → ``("see",)``)."""
    return get_lexicon().homophones(term)


def phonetic_neighbours(
    term: str, max_edit_distance: int = DEFAULT_MAX_EDIT_DISTANCE
) -> tuple[tuple[str, int], ...]:
    """Terms within ``max_edit_distance`` phonemes of ``term`` (nearest first)."""
    return get_lexicon().phonetic_neighbours(term, max_edit_distance)


def orthographic_neighbours(
    term: str, max_edit_distance: int = DEFAULT_MAX_ORTHOGRAPHIC_DISTANCE
) -> tuple[tuple[str, int], ...]:
    """Terms whose spelling is within ``max_edit_distance`` letters of ``term``."""
    return get_lexicon().orthographic_neighbours(term, max_edit_distance)


def frequency_band(term: str) -> int | None:
    """Zipf-like frequency band of ``term`` (1 = most frequent), or ``None``."""
    return get_lexicon().frequency_band(term)


def false_friend(term: str) -> FalseFriend | None:
    """The curated Portuguese trap of ``term``, when there is one."""
    return get_lexicon().false_friend(term)


def known(term: str) -> bool:
    """True when the lexicon can say something about ``term``."""
    return get_lexicon().known(term)


__all__ = [
    "CMUDICT_PATH",
    "DEFAULT_MAX_EDIT_DISTANCE",
    "DEFAULT_MAX_ORTHOGRAPHIC_DISTANCE",
    "FALSE_FRIENDS_PATH",
    "FREQUENCY_PATH",
    "FalseFriend",
    "Lexicon",
    "LexiconError",
    "clear_lexicon_cache",
    "false_friend",
    "frequency_band",
    "get_lexicon",
    "homophones",
    "ipa_distance",
    "ipa_for",
    "ipa_phonemes",
    "known",
    "normalise_term",
    "orthographic_distance",
    "orthographic_neighbours",
    "orthographic_similarity",
    "phonetic_neighbours",
    "phonetic_similarity",
]

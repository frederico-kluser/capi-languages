"""Distractor pools for the vocabulary game (ROADMAP §4.5, Appendix A.9, T3.6).

A round of the game (ROADMAP §4.5) shows four options twice: the target plus
three distractors in the **listen** step and the target translation plus three
distractors in the **translate** step. This module builds those pools:

1. **Deterministic candidates** come from the lexicon and the learner's own bank:
   the PB minimal pairs of ``content/drills/minimal_pairs_pb.yaml``, IPA neighbours
   (edit distance ≤ ``word_game.distractors.listen_max_ipa_edit``), spelling
   neighbours, the learner's own words, the translations of the listen-step
   distractors and the curated false friends of
   ``content/lexicon/false_friends_pt.yaml``;
2. **The model** (prompt A.9) proposes more candidates and its own
   exactly-one-correct verdict. Its answer is only ever a *candidate source*: the
   verdict that counts is :func:`validate_set`, which runs here as a pure
   function so it can be tested exhaustively;
3. :func:`generate_distractors` stores the validated pool in
   ``ep.word_distractors`` and publishes ``word.ready`` once both steps have a
   valid trio.

Hard rules (§4.5, T3.6 acceptance criteria):

* **listen**: zero homophones of the target and zero spelling variants
  (``color/colour``), because by sound they are indistinguishable answers;
* **translate**: zero accepted translation of the target
  (``translations_accepted`` included), so exactly one option is correct;
* a pool has at least ``word_game.distractors.pool_size`` candidates (8) per step
  and the selected set has exactly ``word_game.options_per_step - 1`` (3)
  distractors;
* every stored candidate carries its ``kind`` (the §3.5 enum) and a
  ``similarity`` of 0–1.
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
import re
import uuid
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Final

import jsonschema
import yaml
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core import config as ext_config
from app.ext.db.models import Word, WordDistractor
from app.ext.db.session import session_scope
from app.ext.events import Envelope
from app.ext.telemetry.usage import usage_from_completion
from app.ext.words import bank, lexicon

logger = logging.getLogger("app.ext.words.distractors")

#: Provider profile of ``config/providers.yaml`` used by prompt A.9 (§3.6).
DISTRACTOR_PROFILE: Final = "diagnostic_frontier"

#: Canonical prompt (Appendix A.9) and answer contract of this worker.
PROMPT_NAME: Final = "word_distractors.txt"
SCHEMA_PATH: Final = "content/schemas/word_distractors.json"
SCHEMA_NAME: Final = "word_distractors"
SCHEMA_VERSION: Final = "word_distractors@1"

#: The two steps that have distractors (``ep.word_distractors.step``).
STEP_LISTEN: Final = "listen"
STEP_TRANSLATE: Final = "translate"
STEPS: Final[tuple[str, ...]] = (STEP_LISTEN, STEP_TRANSLATE)

#: ``ep.word_distractors.kind`` values (§3.5).
KIND_MINIMAL_PAIR: Final = "minimal_pair"
KIND_PHONETIC_NEIGHBOUR: Final = "phonetic_neighbor"
KIND_ORTHOGRAPHIC_NEIGHBOUR: Final = "orthographic_neighbor"
KIND_USER_BANK: Final = "user_bank"
KIND_FALSE_FRIEND: Final = "false_friend"
KIND_SEMANTIC_NEIGHBOUR: Final = "semantic_neighbor"
KIND_DISTRACTOR_TRANSLATION: Final = "distractor_translation"

KINDS: Final[frozenset[str]] = frozenset(
    {
        KIND_MINIMAL_PAIR,
        KIND_PHONETIC_NEIGHBOUR,
        KIND_ORTHOGRAPHIC_NEIGHBOUR,
        KIND_USER_BANK,
        KIND_FALSE_FRIEND,
        KIND_SEMANTIC_NEIGHBOUR,
        KIND_DISTRACTOR_TRANSLATION,
    }
)

#: Kinds the model may propose per step (A.9).
LISTEN_KINDS: Final[frozenset[str]] = frozenset(
    {KIND_MINIMAL_PAIR, KIND_PHONETIC_NEIGHBOUR, KIND_ORTHOGRAPHIC_NEIGHBOUR, KIND_USER_BANK}
)
TRANSLATE_KINDS: Final[frozenset[str]] = frozenset(
    {KIND_FALSE_FRIEND, KIND_SEMANTIC_NEIGHBOUR, KIND_DISTRACTOR_TRANSLATION}
)

#: Canonical minimal pairs of T0.4 (used for the PB traps of the listen step).
MINIMAL_PAIRS_PATH: Final = "content/drills/minimal_pairs_pb.yaml"

#: Highest number of candidates kept per pool (the game only needs a handful).
MAX_POOL_SIZE: Final = 24

_SPACES = re.compile(r"\s+")
_WORD_RE = re.compile(r"^[a-z][a-z' -]*$")

#: Spellings that are the same word in two standards: never a listen distractor.
SPELLING_VARIANTS: Final[tuple[tuple[str, ...], ...]] = (
    ("color", "colour"),
    ("favor", "favour"),
    ("favorite", "favourite"),
    ("honor", "honour"),
    ("labor", "labour"),
    ("neighbor", "neighbour"),
    ("behavior", "behaviour"),
    ("harbor", "harbour"),
    ("humor", "humour"),
    ("rumor", "rumour"),
    ("savor", "savour"),
    ("flavor", "flavour"),
    ("armor", "armour"),
    ("endeavor", "endeavour"),
    ("valor", "valour"),
    ("vapor", "vapour"),
    ("vigor", "vigour"),
    ("odor", "odour"),
    ("parlor", "parlour"),
    ("splendor", "splendour"),
    ("tumor", "tumour"),
    ("glamor", "glamour"),
    ("centre", "center"),
    ("metre", "meter"),
    ("litre", "liter"),
    ("theatre", "theater"),
    ("fibre", "fiber"),
    ("calibre", "caliber"),
    ("sombre", "somber"),
    ("spectre", "specter"),
    ("grey", "gray"),
    ("defence", "defense"),
    ("offence", "offense"),
    ("licence", "license"),
    ("pretence", "pretense"),
    ("practise", "practice"),
    ("catalogue", "catalog"),
    ("dialogue", "dialog"),
    ("analogue", "analog"),
    ("programme", "program"),
    ("cheque", "check"),
    ("tyre", "tire"),
    ("kerb", "curb"),
    ("plough", "plow"),
    ("aluminium", "aluminum"),
    ("aeroplane", "airplane"),
    ("maths", "math"),
    ("travelled", "traveled"),
    ("travelling", "traveling"),
    ("traveller", "traveler"),
    ("cancelled", "canceled"),
    ("labelling", "labeling"),
    ("modelling", "modeling"),
    ("fuelled", "fueled"),
    ("jewellery", "jewelry"),
    ("judgement", "judgment"),
    ("sceptical", "skeptical"),
    ("sulphur", "sulfur"),
    ("ageing", "aging"),
    ("storey", "story"),
    ("enquiry", "inquiry"),
    ("fulfil", "fulfill"),
    ("enrolment", "enrollment"),
    ("instalment", "installment"),
    ("skilful", "skillful"),
    ("wilful", "willful"),
)

#: Productive suffixes that differ between British and American spelling.
_VARIANT_SUFFIXES: Final[tuple[tuple[str, str], ...]] = (
    ("ise", "ize"),
    ("yse", "yze"),
    ("isation", "ization"),
    ("ised", "ized"),
    ("ising", "izing"),
    ("iser", "izer"),
)

#: Portuguese articles dropped before comparing translations.
_PT_ARTICLES: Final[frozenset[str]] = frozenset({"o", "a", "os", "as", "um", "uma"})


class DistractorError(RuntimeError):
    """The distractor pipeline cannot build a valid pool."""


class DistractorConfigError(DistractorError):
    """``config/flags.yaml['word_game']`` is missing a value this worker needs."""


@dataclass(frozen=True, slots=True)
class DistractorConfig:
    """The canonical knobs of ``config/flags.yaml['word_game']`` (§3.6)."""

    options_per_step: int
    pool_size: int
    listen_max_ipa_edit: int
    prefer_user_bank: bool
    exclude_homophones: bool
    drop_after_ambiguous_reports: int

    @property
    def distractors_per_set(self) -> int:
        """Exactly three distractors behind one target (4 options per step)."""
        return self.options_per_step - 1


@dataclass(frozen=True, slots=True)
class Candidate:
    """One possible wrong option, before it is validated."""

    option_text: str
    kind: str
    similarity: float
    reason: str = ""

    @property
    def similarity_rounded(self) -> float:
        """Value stored in ``ep.word_distractors.similarity`` (``numeric(4,3)``)."""
        return round(min(max(self.similarity, 0.0), 1.0), 3)


@dataclass(frozen=True, slots=True)
class ValidationResult:
    """Outcome of a single-option check (pure function)."""

    ok: bool
    reason: str = ""


@dataclass(frozen=True, slots=True)
class SetValidation:
    """Outcome of the "exactly one correct answer" check (pure function)."""

    step: str
    options: tuple[str, ...]
    correct_option: str
    ok: bool
    reason: str = ""


@dataclass(frozen=True, slots=True)
class StepPool:
    """Candidates and the validated trio of one step."""

    step: str
    candidates: tuple[Candidate, ...]
    selected: tuple[Candidate, ...]
    validation: SetValidation

    @property
    def ready(self) -> bool:
        """True when the pool has enough candidates *and* a valid trio."""
        return self.validation.ok


@dataclass(frozen=True, slots=True)
class DistractorResult:
    """Everything :func:`generate_distractors` did for one word."""

    word_id: uuid.UUID
    listen: StepPool
    translate: StepPool
    ready: bool
    published: bool = False
    usage_record_ids: tuple[int, ...] = field(default_factory=tuple)
    stats: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        """JSON-friendly shape for the API, the tests and the worker log."""
        return {
            "word_id": str(self.word_id),
            "ready": self.ready,
            "published": self.published,
            "listen": {
                "candidates": [
                    {
                        "option_text": candidate.option_text,
                        "kind": candidate.kind,
                        "similarity": candidate.similarity_rounded,
                    }
                    for candidate in self.listen.candidates
                ],
                "selected": [candidate.option_text for candidate in self.listen.selected],
                "options": list(self.listen.validation.options),
                "ok": self.listen.validation.ok,
            },
            "translate": {
                "candidates": [
                    {
                        "option_text": candidate.option_text,
                        "kind": candidate.kind,
                        "similarity": candidate.similarity_rounded,
                    }
                    for candidate in self.translate.candidates
                ],
                "selected": [candidate.option_text for candidate in self.translate.selected],
                "options": list(self.translate.validation.options),
                "ok": self.translate.validation.ok,
            },
            "usage_record_ids": list(self.usage_record_ids),
            "stats": dict(self.stats),
        }


# -- configuration ---------------------------------------------------------
def load_config() -> DistractorConfig:
    """Read ``word_game`` from ``config/flags.yaml``; fail loudly when malformed."""
    game = ext_config.flags().get("word_game")
    if not isinstance(game, dict):
        raise DistractorConfigError("config/flags.yaml has no 'word_game' block")
    distractors = game.get("distractors")
    if not isinstance(distractors, dict):
        raise DistractorConfigError("config/flags.yaml lacks 'word_game.distractors'")

    def require_int(source: dict[str, Any], key: str, where: str) -> int:
        value = source.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise DistractorConfigError(f"{where}.{key} must be a positive integer, got {value!r}")
        return value

    def require_bool(source: dict[str, Any], key: str, where: str) -> bool:
        value = source.get(key)
        if not isinstance(value, bool):
            raise DistractorConfigError(f"{where}.{key} must be a boolean, got {value!r}")
        return value

    options = require_int(game, "options_per_step", "word_game")
    if options < 2:
        raise DistractorConfigError("word_game.options_per_step must be at least 2")
    pool_size = require_int(distractors, "pool_size", "word_game.distractors")
    if pool_size < options - 1:
        raise DistractorConfigError(
            "word_game.distractors.pool_size must cover the options of a step"
        )
    return DistractorConfig(
        options_per_step=options,
        pool_size=pool_size,
        listen_max_ipa_edit=require_int(
            distractors, "listen_max_ipa_edit", "word_game.distractors"
        ),
        prefer_user_bank=require_bool(distractors, "prefer_user_bank", "word_game.distractors"),
        exclude_homophones=require_bool(
            distractors, "exclude_homophones", "word_game.distractors"
        ),
        drop_after_ambiguous_reports=require_int(
            distractors, "drop_after_ambiguous_reports", "word_game.distractors"
        ),
    )


# -- normalisation helpers (pure) ------------------------------------------
def _normalise(text: str) -> str:
    return _SPACES.sub(" ", text).strip().casefold()


def translation_norm(text: str) -> str:
    """Comparison key of a Portuguese option (accents are kept on purpose).

    Lowercase, trimmed, single spaces, trailing punctuation dropped and a leading
    definite/indefinite article removed, so ``"O mar"`` and ``"mar"`` are the same
    answer when deciding whether a distractor is in fact correct.
    """
    value = _normalise(text)
    value = value.strip(" .,;:!?\"'“”«»")
    words = value.split(" ")
    if len(words) > 1 and words[0] in _PT_ARTICLES:
        value = " ".join(words[1:])
    return value


_VARIANT_INDEX: Final[dict[str, frozenset[str]]] = {
    word: frozenset(group) for group in SPELLING_VARIANTS for word in group
}


def spelling_variant(left: str, right: str) -> bool:
    """True when two spellings are the same word in two standards (§4.5).

    ``color/colour``, ``centre/center``, ``grey/gray``, ``organise/organize`` and
    the whole curated list of :data:`SPELLING_VARIANTS`. ``four``/``for`` is *not*
    a variant: it is a homophone, and it is rejected by the homophone rule.
    """
    first, second = _normalise(left), _normalise(right)
    if not first or not second or first == second:
        return False
    group = _VARIANT_INDEX.get(first)
    if group is not None and second in group:
        return True
    for british, american in _VARIANT_SUFFIXES:
        if first.endswith(british) and first[: -len(british)] + american == second:
            return True
        if second.endswith(british) and second[: -len(british)] + american == first:
            return True
    return False


def accepted_translations(word: Word) -> frozenset[str]:
    """Every correct Portuguese translation of ``word``, normalised."""
    values = [word.translation_main or "", *(word.translations_accepted or [])]
    return frozenset(key for key in (translation_norm(value) for value in values) if key)


def homophones_of(word: Word) -> frozenset[str]:
    """Homophones of the target: the column of §3.5 plus the lexicon's phonemes."""
    values = {_normalise(value) for value in (word.homophones or [])}
    values |= {_normalise(value) for value in lexicon.homophones(word.term)}
    values.discard(_normalise(word.term))
    return frozenset(value for value in values if value)


# -- pure validation -------------------------------------------------------
def validate_listen_option(word: Word, option: str) -> ValidationResult:
    """A listen-step option may not be the target, a homophone or a variant.

    The rule is about *sound*: by hearing the audio, the learner must be able to
    tell the right word from the wrong ones (ROADMAP §4.5).
    """
    text = _normalise(option)
    if not text:
        return ValidationResult(False, "empty option")
    if text == _normalise(word.term):
        return ValidationResult(False, "the option is the target itself")
    if text in homophones_of(word):
        return ValidationResult(False, f"{text!r} is a homophone of the target")
    if spelling_variant(text, word.term):
        return ValidationResult(False, f"{text!r} is a spelling variant of the target")
    return ValidationResult(True)


def validate_translate_option(word: Word, option: str) -> ValidationResult:
    """A translate-step option may not be a correct translation of the target."""
    key = translation_norm(option)
    if not key:
        return ValidationResult(False, "empty option")
    accepted = accepted_translations(word)
    if not accepted:
        return ValidationResult(False, "the target has no translation to validate against")
    if key in accepted:
        return ValidationResult(False, f"{option!r} is a correct translation of the target")
    return ValidationResult(True)


def validate_set(
    step: str,
    word: Word,
    options: list[str],
    *,
    options_per_step: int | None = None,
) -> SetValidation:
    """The "exactly one correct answer" check of T3.6 (pure, exhaustive).

    ``options`` is everything the game would show, the correct option included.
    The check fails when the set has the wrong size, when no option (or more than
    one) is correct, when two options are textually the same, or when a distractor
    breaks the rule of its step.
    """
    if step not in STEPS:
        raise DistractorError(f"unknown step {step!r}; expected one of {list(STEPS)}")
    expected = options_per_step if options_per_step is not None else load_config().options_per_step
    texts = [str(option).strip() for option in options]
    correct = (
        _normalise(word.term)
        if step == STEP_LISTEN
        else translation_norm(word.translation_main or "")
    )
    if not correct:
        return SetValidation(step, tuple(texts), "", False, "the target has no correct option")
    if len(texts) != expected:
        return SetValidation(
            step, tuple(texts), correct, False, f"expected {expected} options, got {len(texts)}"
        )

    if step == STEP_LISTEN:
        keys = [_normalise(text) for text in texts]
        correct_indexes = [index for index, key in enumerate(keys) if key == correct]
    else:
        keys = [translation_norm(text) for text in texts]
        correct_indexes = [index for index, key in enumerate(keys) if key and key == correct]

    if len(correct_indexes) != 1:
        return SetValidation(
            step,
            tuple(texts),
            correct,
            False,
            f"expected exactly one correct option, found {len(correct_indexes)}",
        )
    if any(not key for key in keys):
        return SetValidation(step, tuple(texts), correct, False, "an option is empty")
    if len(set(keys)) != len(keys):
        return SetValidation(step, tuple(texts), correct, False, "two options are the same text")

    correct_index = correct_indexes[0]
    for index, text in enumerate(texts):
        if index == correct_index:
            continue
        result = (
            validate_listen_option(word, text)
            if step == STEP_LISTEN
            else validate_translate_option(word, text)
        )
        if not result.ok:
            return SetValidation(step, tuple(texts), correct, False, result.reason)
    return SetValidation(step, tuple(texts), correct, True)


def select_distractors(
    step: str,
    word: Word,
    candidates: list[Candidate],
    *,
    count: int,
    seed: int | None = None,
) -> tuple[tuple[Candidate, ...], SetValidation]:
    """Pick ``count`` distinct, individually valid distractors and validate the set.

    Deterministic for a given ``seed``: candidates are shuffled with it and then
    ordered by similarity (most confusable first), so equal-similarity candidates
    rotate with the seed while the quality bar stays fixed.
    """
    if step not in STEPS:
        raise DistractorError(f"unknown step {step!r}; expected one of {list(STEPS)}")
    options_per_step = count + 1
    validator = validate_listen_option if step == STEP_LISTEN else validate_translate_option
    key = _normalise if step == STEP_LISTEN else translation_norm

    shuffled = list(candidates)
    random.Random(seed).shuffle(shuffled)  # noqa: S311 - reproducible selection, not crypto
    ordered = sorted(shuffled, key=lambda candidate: -candidate.similarity_rounded)

    chosen: list[Candidate] = []
    seen: set[str] = set()
    for candidate in ordered:
        option_key = key(candidate.option_text)
        if not option_key or option_key in seen:
            continue
        if not validator(word, candidate.option_text).ok:
            continue
        seen.add(option_key)
        chosen.append(candidate)
        if len(chosen) == count:
            break

    correct = word.term if step == STEP_LISTEN else (word.translation_main or "")
    options = [correct, *(candidate.option_text for candidate in chosen)]
    validation = validate_set(step, word, options, options_per_step=options_per_step)
    return tuple(chosen), validation


# -- candidate generation --------------------------------------------------
@lru_cache(maxsize=1)
def minimal_pair_partners() -> dict[str, tuple[str, ...]]:
    """``term -> its minimal-pair partners`` from ``content/drills/minimal_pairs_pb.yaml``.

    Only real English words are kept (the trap forms such as ``is-ky`` are
    production drills, not distractors), and only those the lexicon can
    pronounce.
    """
    path = ext_config.repo_root() / MINIMAL_PAIRS_PATH
    if not path.is_file():
        raise DistractorError(f"missing {MINIMAL_PAIRS_PATH} at {path}")
    document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    current = lexicon.get_lexicon()
    partners: dict[str, set[str]] = {}
    for category in document.get("categories") or []:
        for pair in category.get("pairs") or []:
            first = str(pair["a"]["word"]).strip().lower()
            second = str(pair["b"]["word"]).strip().lower()
            for left, right in ((first, second), (second, first)):
                if not _WORD_RE.fullmatch(right) or right not in current:
                    continue
                partners.setdefault(left, set()).add(right)
    return {term: tuple(sorted(values, key=current.rank)) for term, values in partners.items()}


def listen_candidates(
    word: Word,
    *,
    lexicon_instance: lexicon.Lexicon,
    bank_words: list[Word] | None = None,
    config: DistractorConfig | None = None,
    limit: int = MAX_POOL_SIZE,
) -> list[Candidate]:
    """Sound-alike options for the listen step, best first (§4.5).

    Sources, in the order the ROADMAP lists them: the learner's own bank, the PB
    minimal pairs, IPA neighbours (distance ≤ ``listen_max_ipa_edit``) and spelling
    neighbours. Homophones and spelling variants are dropped by
    :func:`validate_listen_option`, never by a source-specific shortcut.
    """
    active = config or load_config()
    target = word.term_norm
    target_ipa = lexicon_instance.ipa(target)
    pool: dict[str, Candidate] = {}

    def add(option: str, kind: str, similarity: float, reason: str) -> None:
        text = _normalise(option)
        if not text or text == target or text in pool:
            return
        if not lexicon_instance.known(text):
            return
        # The pool itself must already be playable: a homophone or a spelling
        # variant is never a valid listen option (ROADMAP §4.5).
        if not validate_listen_option(word, text).ok:
            return
        pool[text] = Candidate(text, kind, min(max(similarity, 0.0), 1.0), reason)

    for other in bank_words or []:
        if other.id == word.id:
            continue
        option = other.term_norm
        if not option or option == target:
            continue
        phonetic = (
            lexicon.ipa_distance(target_ipa, other.ipa) if target_ipa and other.ipa else 99
        )
        spelling = lexicon.orthographic_distance(target, option)
        if phonetic > active.listen_max_ipa_edit and spelling > 2:
            continue
        similarity = lexicon.orthographic_similarity(target, option)
        if target_ipa and other.ipa:
            similarity = max(similarity, lexicon.phonetic_similarity(target_ipa, other.ipa))
        add(option, KIND_USER_BANK, similarity, "word from the learner's own bank")

    partners = minimal_pair_partners().get(target, ())
    for partner in partners:
        partner_ipa = lexicon_instance.ipa(partner)
        if not partner_ipa:
            continue
        add(
            partner,
            KIND_MINIMAL_PAIR,
            lexicon.phonetic_similarity(target_ipa or "", partner_ipa),
            "PB minimal pair (content/drills/minimal_pairs_pb.yaml)",
        )

    if target_ipa:
        for neighbour, distance in lexicon_instance.phonetic_neighbours(
            target, active.listen_max_ipa_edit
        ):
            if distance == 0:  # a homophone: no candidate source may add it
                continue
            neighbour_ipa = lexicon_instance.ipa(neighbour) or ""
            add(
                neighbour,
                KIND_PHONETIC_NEIGHBOUR,
                lexicon.phonetic_similarity(target_ipa, neighbour_ipa),
                f"IPA edit distance {distance}",
            )
        for neighbour, distance in lexicon_instance.orthographic_neighbours(target, 2):
            similarity = lexicon.orthographic_similarity(target, neighbour)
            add(
                neighbour,
                KIND_ORTHOGRAPHIC_NEIGHBOUR,
                similarity,
                f"spelling edit distance {distance}",
            )

    ranked = sorted(
        pool.values(),
        key=lambda candidate: (
            -candidate.similarity_rounded,
            0 if candidate.kind == KIND_USER_BANK else 1,
            lexicon_instance.rank(candidate.option_text),
        ),
    )
    return ranked[:limit]


def translate_candidates(
    word: Word,
    *,
    listen: list[Candidate] | None = None,
    bank_words: list[Word] | None = None,
    lexicon_instance: lexicon.Lexicon,
    config: DistractorConfig | None = None,
    limit: int = MAX_POOL_SIZE,
) -> list[Candidate]:
    """Plausible wrong Portuguese translations, best first (§4.5, step 2).

    Sources: the translations of the listen-step distractors, the curated false
    friends and the words of the learner's bank with the same part of speech.
    Every candidate is filtered through :func:`validate_translate_option`, so an
    accepted translation never enters the pool.
    """
    pool: dict[str, Candidate] = {}
    by_term = {other.term_norm: other for other in (bank_words or []) if other.id != word.id}

    def add(option: str, kind: str, similarity: float, reason: str) -> None:
        text = str(option).strip()
        key = translation_norm(text)
        if not key or key in pool:
            return
        if not validate_translate_option(word, text).ok:
            return
        pool[key] = Candidate(text, kind, min(max(similarity, 0.0), 1.0), reason)

    for candidate in listen or []:
        other = by_term.get(candidate.option_text)
        if other is None or not other.translation_main:
            continue
        add(
            other.translation_main,
            KIND_DISTRACTOR_TRANSLATION,
            max(candidate.similarity, 0.5),
            f"translation of the listen-step distractor {other.term!r}",
        )

    trap = lexicon_instance.false_friend(word.term)
    if trap is not None:
        add(trap.pt_trap, KIND_FALSE_FRIEND, 0.8, trap.note_pt or "Portuguese false friend")

    for other in by_term.values():
        if not other.translation_main or not word.pos or other.pos != word.pos:
            continue
        same_band = (
            lexicon_instance.frequency_band(other.term)
            == lexicon_instance.frequency_band(word.term)
        )
        similarity = 0.45 if same_band else 0.35
        add(
            other.translation_main,
            KIND_SEMANTIC_NEIGHBOUR,
            similarity,
            f"same part of speech ({word.pos}) in the learner's bank",
        )

    ranked = sorted(
        pool.values(),
        key=lambda candidate: (-candidate.similarity_rounded, candidate.option_text.casefold()),
    )
    return ranked[:limit]


# -- the model's candidates (A.9) ------------------------------------------
@lru_cache(maxsize=1)
def load_schema() -> dict[str, Any]:
    """The A.9 answer schema (``content/schemas/word_distractors.json``)."""
    path = ext_config.repo_root() / SCHEMA_PATH
    if not path.is_file():
        raise DistractorError(f"missing schema {SCHEMA_PATH} at {path}")
    schema: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    return schema


def build_messages(
    word: Word,
    *,
    listen: list[Candidate],
    translate: list[Candidate],
    bank_words: list[Word] | None = None,
    config: DistractorConfig | None = None,
) -> list[Any]:
    """Prompt A.9 plus one user message with the pools gathered so far."""
    from llm_router import Message

    active = config or load_config()
    system = ext_config.read_prompt(PROMPT_NAME).strip()
    trap = lexicon.get_lexicon().false_friend(word.term)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "term": word.term,
        "part_of_speech": word.pos,
        "translation_main": word.translation_main,
        "translations_accepted": list(word.translations_accepted or []),
        "homophones": sorted(homophones_of(word)),
        "false_friend": trap.pt_trap if trap else None,
        "listen_candidates": [candidate.option_text for candidate in listen],
        "translate_candidates": [candidate.option_text for candidate in translate],
        "user_bank": [other.term for other in bank_words or []][:40],
        "needed": {
            "listen": max(active.pool_size - len(listen), 0),
            "translate": max(active.pool_size - len(translate), 0),
            "distractors_per_set": active.distractors_per_set,
        },
    }
    return [
        Message(role="system", content=system),
        Message(role="user", content=json.dumps(payload, ensure_ascii=False, sort_keys=True)),
    ]


def candidates_from_payload(
    word: Word,
    payload: dict[str, Any],
    *,
    lexicon_instance: lexicon.Lexicon | None = None,
) -> tuple[list[Candidate], list[Candidate], dict[str, int]]:
    """Turn an A.9 answer into candidates, dropping everything the rules forbid.

    Returns ``(listen, translate, stats)``; ``stats`` counts why model candidates
    were dropped, which is the raw material of the ambiguity report. A listen
    candidate the local lexicon cannot confirm is dropped as well: the game may
    only offer real English words, and the shipped CMUdict subset is the only
    offline proof of that.
    """
    current = lexicon_instance or lexicon.get_lexicon()
    stats: dict[str, int] = {
        "model_candidates": 0,
        "model_rejected_homophone_or_variant": 0,
        "model_rejected_target": 0,
        "model_rejected_accepted_translation": 0,
        "model_rejected_unknown_word": 0,
        "model_rejected_kind": 0,
    }
    listen: list[Candidate] = []
    translate: list[Candidate] = []
    for step, key, kinds, validator in (
        (STEP_LISTEN, "listen_candidates", LISTEN_KINDS, validate_listen_option),
        (STEP_TRANSLATE, "translate_candidates", TRANSLATE_KINDS, validate_translate_option),
    ):
        for item in payload.get(key) or []:
            stats["model_candidates"] += 1
            option = str(item.get("option_text", "")).strip()
            kind = str(item.get("kind", "")).strip()
            if kind not in kinds or kind not in KINDS:
                stats["model_rejected_kind"] += 1
                continue
            if step == STEP_LISTEN and not current.known(option):
                stats["model_rejected_unknown_word"] += 1
                continue
            result = validator(word, option)
            if not result.ok:
                if _normalise(option) == _normalise(word.term):
                    stats["model_rejected_target"] += 1
                elif step == STEP_LISTEN:
                    stats["model_rejected_homophone_or_variant"] += 1
                else:
                    stats["model_rejected_accepted_translation"] += 1
                continue
            candidate = Candidate(
                option, kind, float(item.get("similarity", 0.5)), str(item.get("reason") or "")
            )
            if step == STEP_LISTEN:
                listen.append(candidate)
            else:
                translate.append(candidate)
    return listen, translate, stats


# -- persistence -----------------------------------------------------------
async def _store_pool(
    session: AsyncSession, word: Word, step: str, candidates: list[Candidate]
) -> int:
    """Upsert the validated pool of one step and delete options that fell out."""
    result = await session.execute(
        select(WordDistractor).where(
            WordDistractor.word_id == word.id, WordDistractor.step == step
        )
    )
    existing = {row.option_text: row for row in result.scalars().all()}
    written = 0
    keep: set[str] = set()
    for candidate in candidates:
        keep.add(candidate.option_text)
        row = existing.get(candidate.option_text)
        if row is None:
            session.add(
                WordDistractor(
                    word_id=word.id,
                    step=step,
                    option_text=candidate.option_text,
                    kind=candidate.kind,
                    similarity=candidate.similarity_rounded,
                    validated=True,
                )
            )
        else:
            row.kind = candidate.kind
            row.similarity = candidate.similarity_rounded
            row.validated = True
        written += 1
    for option_text, row in existing.items():
        if option_text not in keep:
            await session.delete(row)
    await session.flush()
    return written


async def _ask_model(
    session: AsyncSession,
    word: Word,
    *,
    listen: list[Candidate],
    translate: list[Candidate],
    bank_words: list[Word],
    router: Any | None,
    config: DistractorConfig,
) -> tuple[list[Candidate], list[Candidate], dict[str, int], tuple[int, ...]]:
    """Ask prompt A.9 for extra candidates; a failure never blocks the round."""
    if router is None:
        from llm_router import get_router

        router = get_router()
    try:
        result = await router.structured(
            DISTRACTOR_PROFILE,
            build_messages(
                word, listen=listen, translate=translate, bank_words=bank_words, config=config
            ),
            load_schema(),
            schema_name=SCHEMA_NAME,
        )
    except Exception as error:  # noqa: BLE001 - deterministic candidates still stand
        logger.warning("A.9 generation failed for word %s: %s", word.id, error)
        return [], [], {"model_error": 1}, ()

    digest = hashlib.sha256(word.term_norm.encode("utf-8")).hexdigest()[:16]
    usage_ids: tuple[int, ...] = ()
    try:
        usage_ids = tuple(
            await usage_from_completion(
                result.usage,  # type: ignore[arg-type]
                profile=DISTRACTOR_PROFILE,
                meta={
                    "stage": "word_distractors",
                    "word_id": str(word.id),
                    "term_sha256": digest,
                    "schema": SCHEMA_VERSION,
                },
                session=session,
            )
        )
    except Exception:  # noqa: BLE001 - telemetry must never lose the pools
        logger.warning("could not record the distractor usage of word %s", word.id, exc_info=True)

    listen_extra, translate_extra, stats = candidates_from_payload(word, dict(result.data))
    model_sets = dict(result.data).get("sets") or []
    stats["model_sets_proposed"] = len(model_sets)
    stats["model_sets_disagreeing"] = sum(
        1
        for entry in model_sets
        if not bool(entry.get("exactly_one_correct", False))
    )
    return listen_extra, translate_extra, stats, usage_ids


def _merge(base: list[Candidate], extra: list[Candidate], *, limit: int) -> list[Candidate]:
    """Merge two candidate lists keeping the order of first appearance."""
    merged: dict[str, Candidate] = {}
    for candidate in [*base, *extra]:
        merged.setdefault(_normalise(candidate.option_text), candidate)
    return list(merged.values())[:limit]


async def generate_distractors(
    session: AsyncSession,
    word_id: uuid.UUID | str,
    *,
    router: Any | None = None,
    seed: int | None = None,
    config: DistractorConfig | None = None,
    ask_model: bool = True,
    force_model: bool = False,
    publish: bool = True,
) -> DistractorResult:
    """Build, validate and store the distractor pools of one word (T3.6).

    ``seed`` makes the selection reproducible; ``ask_model=False`` runs the
    deterministic path only and ``force_model=True`` consults prompt A.9 even
    when the deterministic pool is already big enough (used by the tests).
    """
    active = config or load_config()
    word = await bank.require_word(session, word_id)
    if word.status not in {bank.STATUS_READY, bank.STATUS_ENRICHING}:
        raise DistractorError(
            f"word {word.id} is {word.status!r}; distractors need an enriched word"
        )
    if not word.translation_main:
        raise DistractorError(f"word {word.id} has no translation yet")

    current = lexicon.get_lexicon()
    bank_words = [
        other
        for other in await bank.bank_words(session, word.user_id, status=bank.STATUS_READY)
        if other.id != word.id
    ]
    stats: dict[str, int] = {}
    listen_pool = listen_candidates(
        word, lexicon_instance=current, bank_words=bank_words, config=active
    )
    translate_pool = translate_candidates(
        word, listen=listen_pool, bank_words=bank_words, lexicon_instance=current, config=active
    )

    usage_ids: tuple[int, ...] = ()
    short = len(listen_pool) < active.pool_size or len(translate_pool) < active.pool_size
    if ask_model and (force_model or short):
        extra_listen, extra_translate, model_stats, usage_ids = await _ask_model(
            session,
            word,
            listen=listen_pool,
            translate=translate_pool,
            bank_words=bank_words,
            router=router,
            config=active,
        )
        stats.update(model_stats)
        listen_pool = _merge(listen_pool, extra_listen, limit=MAX_POOL_SIZE)
        translate_pool = _merge(translate_pool, extra_translate, limit=MAX_POOL_SIZE)

    listen_selected, listen_validation = select_distractors(
        STEP_LISTEN, word, listen_pool, count=active.distractors_per_set, seed=seed
    )
    translate_selected, translate_validation = select_distractors(
        STEP_TRANSLATE, word, translate_pool, count=active.distractors_per_set, seed=seed
    )
    stats["listen_candidates"] = len(listen_pool)
    stats["translate_candidates"] = len(translate_pool)
    stats["listen_not_selected"] = max(len(listen_pool) - len(listen_selected), 0)
    stats["translate_not_selected"] = max(len(translate_pool) - len(translate_selected), 0)

    await _store_pool(session, word, STEP_LISTEN, list(listen_pool))
    await _store_pool(session, word, STEP_TRANSLATE, list(translate_pool))
    await session.flush()

    listen_step = StepPool(STEP_LISTEN, tuple(listen_pool), listen_selected, listen_validation)
    translate_step = StepPool(
        STEP_TRANSLATE, tuple(translate_pool), translate_selected, translate_validation
    )
    ready = (
        listen_step.ready
        and translate_step.ready
        and len(listen_pool) >= active.pool_size
        and len(translate_pool) >= active.pool_size
    )
    if ready:
        word.status = bank.check_transition(word.status, bank.STATUS_READY)
        await session.flush()
        if publish:
            await bank.publish_word_ready(word)
    else:
        logger.info(
            "word %s has incomplete pools (listen=%d translate=%d)",
            word.id,
            len(listen_pool),
            len(translate_pool),
        )
    return DistractorResult(
        word_id=word.id,
        listen=listen_step,
        translate=translate_step,
        ready=ready,
        published=ready and publish,
        usage_record_ids=usage_ids,
        stats=stats,
    )


async def handle_word_enriched(envelope: Envelope) -> None:
    """Worker handler for ``word.enriched`` (``app.ext.workers`` group ``word_distractors``)."""
    word_id = envelope.payload.get("word_id")
    if not word_id:
        logger.error("word.enriched without word_id: %s", envelope.payload)
        return
    try:
        async with session_scope() as session:
            await generate_distractors(session, word_id)
    except (bank.WordNotFoundError, DistractorError) as error:
        logger.error("word.enriched for %s could not be processed: %s", word_id, error)


__all__ = [
    "Candidate",
    "DISTRACTOR_PROFILE",
    "DistractorConfig",
    "DistractorConfigError",
    "DistractorError",
    "DistractorResult",
    "KINDS",
    "MAX_POOL_SIZE",
    "PROMPT_NAME",
    "SCHEMA_PATH",
    "SPELLING_VARIANTS",
    "STEP_LISTEN",
    "STEP_TRANSLATE",
    "STEPS",
    "SetValidation",
    "StepPool",
    "ValidationResult",
    "accepted_translations",
    "build_messages",
    "candidates_from_payload",
    "generate_distractors",
    "handle_word_enriched",
    "homophones_of",
    "listen_candidates",
    "load_config",
    "load_schema",
    "minimal_pair_partners",
    "select_distractors",
    "spelling_variant",
    "translation_norm",
    "translate_candidates",
    "validate_listen_option",
    "validate_set",
    "validate_translate_option",
]

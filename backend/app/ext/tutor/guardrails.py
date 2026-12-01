"""Anti-sycophancy post-checks of the tutor turn (ROADMAP §7 T3.1 and T2.4).

A prompt is a request, not a guarantee: even with ``tutor_core.txt`` in the
prefix, a model eventually praises the learner, stacks three corrections in one
turn or writes a paragraph instead of three sentences.  The eval suite (T2.4)
asserts those rules on recorded outputs; this module enforces them on **every**
turn, deterministically, after the model answers:

* **no praise** — any sentence containing a phrase of the configurable blocklist
  is removed; if the whole reply was praise, a neutral self-repair prompt takes
  its place (and the service may regenerate once before falling back);
* **at most one critical error per turn** — a *correction* is a sentence that
  carries a self-repair cue (``try that clause again``, ``which preposition``,
  ``you said … but``…).  Extra correcting sentences are dropped, because two
  corrections in one turn is exactly the recast behaviour the prompt forbids;
* **≤ 3 sentences** — the tail is cut (the ``max_reply_sentences`` of the
  persona is never above 3; ``content/schemas/content_personas.json`` caps it).

Everything here is pure and synchronous: no clock, no router, no database.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

from app.ext.tutor.personas import Persona

#: The sentence ceiling of ``tutor_core.txt`` ("Max 3 sentences per turn").
DEFAULT_MAX_SENTENCES = 3

#: Phrase list of the ``NEVER praise the learner's English`` rule, configurable
#: through ``EP_TUTOR_PRAISE_BLOCKLIST`` (comma-separated, appended to these).
DEFAULT_PRAISE_PHRASES: tuple[str, ...] = (
    "amazing job",
    "excellent work",
    "fantastic job",
    "good job",
    "great job",
    "great work",
    "impressive english",
    "keep it up",
    "nice work",
    "perfect english",
    "that was perfect",
    "well done",
    "you are doing great",
    "you are improving",
    "you did great",
    "you have a great accent",
    "you're doing great",
    "you're improving",
    "your accent is",
    "your english has improved",
    "your english is",
    "your fluency is",
    "your pronunciation is",
    "you sound like a native",
)

#: Self-repair cues that mark a sentence as a *correction* (heuristic, documented).
CORRECTION_CUES: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\btry (that|it|the) (clause|sentence|phrase|again)\b",
        r"\bsay (it|that) again\b",
        r"\bdid you (drop|mean|forget|notice)\b",
        r"\bwhich preposition\b",
        r"\bthe correct (form|version|preposition|tense|word)\b",
        r"\byou said\b[^.]{0,120}\bbut\b",
        r"\binstead of\b",
        r"\bshould (be|have been)\b",
        r"\bnot\b[^.]{0,60}\bbut\b",
        r"\brephrase\b",
        r"\bone more time\b",
        r"\bcan you fix\b",
    )
)

#: Reply used when every sentence was removed by the guards.
FALLBACK_REPAIR_PROMPT = (
    "Let's take that clause again — say it once more, this time with the subject in front."
)

#: Placeholder a regenerating model receives (never shown to the learner).
REGENERATION_NUDGE = (
    "Your previous reply broke the conversation rules: it either praised the learner or "
    "corrected more than one thing. Answer again in at most three sentences, react to the "
    "content only, and give at most one self-repair clue. No praise."
)

_TERMINATORS = frozenset(".!?…")
_CLOSERS = frozenset("\"')]”’»")
_ABBREVIATIONS = frozenset(
    {"a.m", "approx", "dr", "e.g", "etc", "fig", "i.e", "mr", "mrs", "ms", "no", "p.m", "prof", "vs"}
)

_CURLY = str.maketrans({"\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"'})


class GuardError(ValueError):
    """A reply cannot be guarded (empty input or invalid policy)."""


@dataclass(frozen=True, slots=True)
class ReplyPolicy:
    """The enforceable part of ``tutor_core.txt`` (CORRECTION POLICY + ROLE)."""

    max_sentences: int = DEFAULT_MAX_SENTENCES
    praise_phrases: tuple[str, ...] = DEFAULT_PRAISE_PHRASES
    max_corrections: int = 1

    def __post_init__(self) -> None:
        if not 0 <= self.max_sentences <= DEFAULT_MAX_SENTENCES:
            raise GuardError(
                f"max_sentences must be within 0..{DEFAULT_MAX_SENTENCES}, got {self.max_sentences}"
            )
        if self.max_corrections < 0:
            raise GuardError("max_corrections cannot be negative")
        cleaned = tuple(phrase.strip().casefold() for phrase in self.praise_phrases if phrase.strip())
        object.__setattr__(self, "praise_phrases", cleaned)


@dataclass(frozen=True, slots=True)
class GuardedReply:
    """The reply after the post-checks, plus what was removed and why."""

    text: str
    raw_text: str
    violations: tuple[str, ...] = ()
    removed_praise: tuple[str, ...] = ()
    sentence_count: int = 0
    corrections: int = 0
    dropped_sentences: int = 0

    @property
    def needs_regeneration(self) -> bool:
        """True when the reply praised the learner (the service may retry once)."""
        return "praise" in self.violations

    def as_dict(self) -> dict[str, object]:
        return {
            "text": self.text,
            "violations": list(self.violations),
            "removed_praise": list(self.removed_praise),
            "sentence_count": self.sentence_count,
            "corrections": self.corrections,
            "dropped_sentences": self.dropped_sentences,
        }


def praise_phrases_from_env() -> tuple[str, ...]:
    """Default blocklist plus ``EP_TUTOR_PRAISE_BLOCKLIST`` (comma-separated)."""
    extra = os.environ.get("EP_TUTOR_PRAISE_BLOCKLIST", "")
    additions = tuple(part.strip() for part in extra.split(",") if part.strip())
    if not additions:
        return DEFAULT_PRAISE_PHRASES
    seen: dict[str, None] = {}
    for phrase in (*DEFAULT_PRAISE_PHRASES, *additions):
        seen.setdefault(phrase.casefold(), None)
    return tuple(seen)


def default_policy() -> ReplyPolicy:
    """Policy used when the caller does not provide one (env-configurable list)."""
    return ReplyPolicy(praise_phrases=praise_phrases_from_env())


def policy_for(persona: Persona, *, praise_phrases: tuple[str, ...] | None = None) -> ReplyPolicy:
    """Policy of one persona: its ``max_reply_sentences`` and the blocklist."""
    return ReplyPolicy(
        max_sentences=min(persona.max_reply_sentences, DEFAULT_MAX_SENTENCES),
        praise_phrases=praise_phrases if praise_phrases is not None else praise_phrases_from_env(),
    )


def split_sentences(text: str) -> list[str]:
    """Split a reply into sentences, keeping the terminator.

    Deterministic and abbreviation-aware (no ``nltk``): ``3.5``, ``e.g.``,
    ``p.m.`` and a bare ``.`` inside a word are not sentence boundaries, and a
    closing quote/bracket after the terminator stays with its sentence.
    """
    normalized = " ".join(str(text or "").split())
    if not normalized:
        return []
    sentences: list[str] = []
    buffer: list[str] = []
    index = 0
    length = len(normalized)
    while index < length:
        char = normalized[index]
        buffer.append(char)
        index += 1
        if char not in _TERMINATORS:
            continue
        following = normalized[index] if index < length else ""
        if char == "." and following.isdigit():
            continue
        if following and following not in " " and following not in _CLOSERS:
            continue
        if char == ".":
            token = "".join(buffer).strip().rstrip(".").rsplit(" ", 1)[-1].casefold()
            if token in _ABBREVIATIONS:
                continue
        while index < length and normalized[index] in _CLOSERS:
            buffer.append(normalized[index])
            index += 1
        sentence = "".join(buffer).strip()
        if sentence:
            sentences.append(sentence)
        buffer = []
    remainder = "".join(buffer).strip()
    if remainder:
        sentences.append(remainder)
    return sentences


def find_praise(text: str, phrases: tuple[str, ...] | None = None) -> tuple[str, ...]:
    """Return every blocked phrase found in ``text`` (case and quote insensitive)."""
    haystack = str(text or "").translate(_CURLY).casefold()
    candidates = phrases if phrases is not None else DEFAULT_PRAISE_PHRASES
    found: list[str] = []
    for phrase in candidates:
        needle = phrase.translate(_CURLY).casefold()
        if needle and needle in haystack:
            found.append(phrase)
    return tuple(found)


def is_correction(sentence: str) -> bool:
    """True when a sentence carries a self-repair / correction cue."""
    return any(cue.search(sentence) for cue in CORRECTION_CUES)


def count_corrections(text: str) -> int:
    """How many correcting sentences the reply contains."""
    return sum(1 for sentence in split_sentences(text) if is_correction(sentence))


def enforce_reply_policy(
    text: str,
    policy: ReplyPolicy | None = None,
    *,
    sentence_cap: bool = True,
) -> GuardedReply:
    """Apply the three rules to one reply and report what was removed.

    ``sentence_cap=False`` is used for the ENDING report (Appendix A.1 asks for
    three patterns, three collocations and one note — a list, not three
    sentences); the praise ban still applies.
    """
    active = policy or default_policy()
    raw = str(text or "").strip()
    if not raw:
        raise GuardError("cannot guard an empty reply")
    sentences = split_sentences(raw)
    removed_praise = find_praise(raw, active.praise_phrases)
    violations: list[str] = []
    if removed_praise:
        violations.append("praise")

    kept: list[str] = []
    for sentence in sentences:
        if find_praise(sentence, active.praise_phrases):
            continue
        kept.append(sentence)

    corrections = 0
    selected: list[str] = []
    for sentence in kept:
        if is_correction(sentence):
            if corrections >= active.max_corrections:
                if "multiple_corrections" not in violations:
                    violations.append("multiple_corrections")
                continue
            corrections += 1
        selected.append(sentence)

    if sentence_cap and active.max_sentences and len(selected) > active.max_sentences:
        selected = selected[: active.max_sentences]
        violations.append("too_many_sentences")

    guarded = " ".join(selected).strip()
    if not guarded:
        guarded = FALLBACK_REPAIR_PROMPT
        violations.append("empty_after_guard")
    return GuardedReply(
        text=guarded,
        raw_text=raw,
        violations=tuple(violations),
        removed_praise=removed_praise,
        sentence_count=len(selected),
        corrections=corrections,
        dropped_sentences=max(len(sentences) - len(selected), 0),
    )


__all__ = [
    "CORRECTION_CUES",
    "DEFAULT_MAX_SENTENCES",
    "DEFAULT_PRAISE_PHRASES",
    "FALLBACK_REPAIR_PROMPT",
    "REGENERATION_NUDGE",
    "GuardError",
    "GuardedReply",
    "ReplyPolicy",
    "count_corrections",
    "default_policy",
    "enforce_reply_policy",
    "find_praise",
    "is_correction",
    "policy_for",
    "praise_phrases_from_env",
    "split_sentences",
]

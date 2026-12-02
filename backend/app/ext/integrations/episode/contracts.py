"""Script contract of the daily episode (ROADMAP §7 T7.4).

The LLM produces one small JSON document — a **dialogue script** — validated
twice:

* the JSON Schema below is sent as ``response_format=json_schema`` by the
  ``llm_router`` profile, so a provider that cannot honour it never answers;
* the Pydantic model is the last word, and :mod:`app.ext.integrations.episode.script`
  then checks *grounding*: every cited card id exists in the input, every due
  card's target sentence appears in the dialogue, the pragmatic chunk appears
  verbatim and every note quote is a substring of the note it cites.

Nothing in the script may be invented: the cards, the chunk and the notes are the
only content the model is allowed to weave (the evidence rule of §7.2, rules 9
and 10).  The schema lives in code, not in ``content/``: canonical prompt/schema
files are generated from the ROADMAP and this task cannot edit them; the
paste-ready blocks are proposed in ``.work/roadmap/T7.4.md``.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.ext.integrations.episode.config import CHARS_PER_SECOND

#: Increment when the stored manifest shape changes.
MANIFEST_VERSION = 1

#: ``episode.json`` status values.
STATUS_READY = "ready"
STATUS_SKIPPED = "skipped"

#: How the script was produced.
SOURCE_LLM = "llm"
SOURCE_FALLBACK = "fallback"

#: Longest single line of the dialogue (one audio clip); keeps a bad answer cheap.
MAX_SEGMENT_CHARS = 600

#: Longest pause after a line: enough to repeat a sentence twice.
MAX_PAUSE_MS = 20_000

#: Speakers of the dialogue (``A`` opens, ``B`` answers).
SPEAKERS: tuple[str, ...] = ("A", "B")


class ScriptSegment(BaseModel):
    """One spoken line of the episode."""

    model_config = ConfigDict(extra="forbid")

    speaker: Literal["A", "B"]
    text: str = Field(min_length=1, max_length=MAX_SEGMENT_CHARS)
    pause_after_ms: int = Field(default=0, ge=0, le=MAX_PAUSE_MS)
    cards: list[str] = Field(default_factory=list, max_length=20)
    chunk: bool = False


class NoteReference(BaseModel):
    """A verbatim quote of one "notas do dia" entry the script weaves in."""

    model_config = ConfigDict(extra="forbid")

    index: int = Field(ge=0, le=50)
    quote: str = Field(min_length=1, max_length=200)


class EpisodeScript(BaseModel):
    """The validated output of the script call."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=120)
    segments: list[ScriptSegment] = Field(min_length=1, max_length=80)
    notes: list[NoteReference] = Field(default_factory=list, max_length=10)


#: JSON Schema sent to the provider (``structured()`` / ``response_format``).
SCRIPT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["title", "segments"],
    "properties": {
        "title": {"type": "string", "minLength": 1, "maxLength": 120},
        "segments": {
            "type": "array",
            "minItems": 1,
            "maxItems": 80,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["speaker", "text"],
                "properties": {
                    "speaker": {"type": "string", "enum": ["A", "B"]},
                    "text": {"type": "string", "minLength": 1, "maxLength": MAX_SEGMENT_CHARS},
                    "pause_after_ms": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": MAX_PAUSE_MS,
                    },
                    "cards": {
                        "type": "array",
                        "maxItems": 20,
                        "items": {"type": "string"},
                    },
                    "chunk": {"type": "boolean"},
                },
            },
        },
        "notes": {
            "type": "array",
            "maxItems": 10,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["index", "quote"],
                "properties": {
                    "index": {"type": "integer", "minimum": 0, "maximum": 50},
                    "quote": {"type": "string", "minLength": 1, "maxLength": 200},
                },
            },
        },
    },
}


@dataclass(frozen=True, slots=True)
class CardRef:
    """One due spoken card the script has to weave in."""

    card_id: str
    prompt_cue: str
    target_sentence: str
    register_native: str | None = None


@dataclass(frozen=True, slots=True)
class NoteRef:
    """One "notas do dia" entry (learner-written, Portuguese)."""

    index: int
    text: str
    day: str


@dataclass(frozen=True, slots=True)
class ChunkRef:
    """One pragmatic chunk of the week (``content/scenarios/pragmatics.yaml``)."""

    text: str
    function_pt: str
    register: str
    scenario_id: str
    speech_act: str
    scenario_title_pt: str = ""


@dataclass(frozen=True, slots=True)
class ScriptContext:
    """Everything the script call may use — and the only content it may quote."""

    user_id: int
    day: str
    target_seconds: int
    pause_ms: int
    cards: tuple[CardRef, ...] = ()
    notes: tuple[NoteRef, ...] = ()
    chunk: ChunkRef | None = None
    notes_day: str | None = None

    @property
    def has_content(self) -> bool:
        """False when there is nothing to weave (the job skips cleanly)."""
        return bool(self.cards or self.notes or self.chunk)

    @property
    def card_ids(self) -> tuple[str, ...]:
        return tuple(card.card_id for card in self.cards)

    def card(self, card_id: str) -> CardRef | None:
        return next((card for card in self.cards if card.card_id == card_id), None)


@dataclass(frozen=True, slots=True)
class GroundingReport:
    """What the validator found: empty problems means the script is grounded."""

    problems: tuple[str, ...] = ()
    unknown_cards: tuple[str, ...] = ()
    missing_cards: tuple[str, ...] = ()
    missing_chunk: bool = False
    invalid_notes: tuple[int, ...] = ()
    missing_notes: bool = False
    estimated_seconds: float = 0.0
    chars: int = 0

    @property
    def ok(self) -> bool:
        return not self.problems


@dataclass(frozen=True, slots=True)
class ScriptOutcome:
    """A grounded script plus the provenance the manifest stores."""

    script: EpisodeScript
    source: str
    model: str = ""
    profile: str = ""
    attempts: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    fallback_reason: str | None = None
    diagnostics: tuple[str, ...] = field(default_factory=tuple)
    #: Raw ``llm_router.Usage`` objects of every attempt (telemetry, never stored).
    usages: tuple[Any, ...] = field(default_factory=tuple)

    @property
    def chars(self) -> int:
        return script_chars(self.script)

    @property
    def estimated_seconds(self) -> float:
        return estimate_seconds(self.script)


def normalise_text(text: str) -> str:
    """Case/punctuation/whitespace-insensitive form used by the grounding check."""
    decomposed = unicodedata.normalize("NFKD", text).casefold()
    stripped = "".join(
        character if character.isalnum() or character.isspace() else " "
        for character in decomposed
    )
    return " ".join(stripped.split())


def script_text(script: EpisodeScript) -> str:
    """All spoken lines as one string (the grounding search space)."""
    return "\n".join(segment.text for segment in script.segments)


def script_chars(script: EpisodeScript) -> int:
    """Characters the TTS providers will read (pauses excluded)."""
    return sum(len(segment.text) for segment in script.segments)


def estimate_seconds(script: EpisodeScript) -> float:
    """Estimated duration: reading time at :data:`CHARS_PER_SECOND` plus pauses."""
    spoken = script_chars(script) / CHARS_PER_SECOND
    pauses = sum(segment.pause_after_ms for segment in script.segments) / 1000.0
    return round(spoken + pauses, 3)


__all__ = [
    "MANIFEST_VERSION",
    "MAX_PAUSE_MS",
    "MAX_SEGMENT_CHARS",
    "SCRIPT_SCHEMA",
    "SOURCE_FALLBACK",
    "SOURCE_LLM",
    "SPEAKERS",
    "STATUS_READY",
    "STATUS_SKIPPED",
    "CardRef",
    "ChunkRef",
    "EpisodeScript",
    "GroundingReport",
    "NoteRef",
    "NoteReference",
    "ScriptContext",
    "ScriptOutcome",
    "ScriptSegment",
    "estimate_seconds",
    "normalise_text",
    "script_chars",
    "script_text",
]

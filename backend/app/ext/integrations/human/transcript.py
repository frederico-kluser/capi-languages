"""Form and transcript payloads of a human conversation (ROADMAP §7 T7.5).

Two of the three ways a human conversation enters the loop need no provider at all:

* **post-session form** — "o que travou" and "correções recebidas".  The form is
  composed into one text-only learner turn (tagged as notes, not as speech) and the
  normal T6.3 pipeline synthesizes cards/activities from it;
* **transcript** — the learner pastes the conversation they had (with speaker
  labels).  Learner turns become ``ep.utterances`` rows of the ``human_upload``
  session with their literal transcript; the other speaker's turns are context.

Both paths are validated here, before any row is written, so a malformed payload is
a 422 and never a half-ingested session.  The transcript is user-provided evidence:
the synthesizer may quote it, but no acoustic measurement is invented from it (P3).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from app.ext.core.settings import ExtSettings, get_settings
from app.ext.integrations.human.errors import HumanPayloadError

#: Marker of the composed form text (so the tutor knows it is a report, not speech).
FORM_HEADER = "[Notas da sessão humana — registro do próprio aluno]"

#: Why the form exists at all: the learner writes what blocked and what was corrected.
FORM_BLOCKED = "O que travou"
FORM_CORRECTIONS = "Correções recebidas"
FORM_CONTEXT = "Contexto"

#: A single turn cannot be longer than this (the DB column is free text).
MAX_TURN_CHARS = 4_000

#: A single free-text field of the form.
MAX_FIELD_CHARS = 2_000

#: Accepted speaker spellings of the learner and of the human partner.
LEARNER_ALIASES: frozenset[str] = frozenset({"learner", "me", "self", "i", "student"})
OTHER_ALIASES: frozenset[str] = frozenset(
    {"other", "tutor", "partner", "human", "teacher", "conversation_partner", "them"}
)

SPEAKER_LEARNER = "learner"
SPEAKER_OTHER = "other"


@dataclass(frozen=True, slots=True)
class TranscriptTurn:
    """One speaker turn of a human conversation (provided by the learner)."""

    speaker: str
    text: str
    start_ms: float | None = None
    end_ms: float | None = None

    @property
    def duration_ms(self) -> int | None:
        """Turn duration when both timestamps are present and consistent."""
        if self.start_ms is None or self.end_ms is None:
            return None
        span = float(self.end_ms) - float(self.start_ms)
        return int(round(span)) if span > 0 else None


def normalise_speaker(value: object) -> str | None:
    """Map a transcript speaker spelling to ``learner``/``other`` (or ``None``)."""
    text = str(value or "").strip().casefold()
    if text in LEARNER_ALIASES:
        return SPEAKER_LEARNER
    if text in OTHER_ALIASES:
        return SPEAKER_OTHER
    return None


def _limit(settings: ExtSettings | None = None) -> tuple[int, int]:
    resolved = settings or get_settings()
    return int(resolved.EP_HUMAN_MAX_TURNS), int(resolved.EP_HUMAN_MAX_TEXT_CHARS)


def parse_transcript(
    payload: object,
    *,
    settings: ExtSettings | None = None,
) -> tuple[TranscriptTurn, ...]:
    """Validate the pasted transcript into ordered speaker turns.

    Accepts the JSON shape ``[{"speaker": "...", "text": "...", ...}]`` (also a
    ``{"turns": [...]}`` object).  A transcript with no learner turn is rejected:
    the pipeline needs the learner's own words to produce evidence.
    """
    data = payload
    if isinstance(data, str):
        import json

        text = data.strip()
        if not text:
            raise HumanPayloadError("the transcript payload is empty")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as error:
            raise HumanPayloadError(
                "the transcript must be a JSON array of {speaker, text} turns "
                f"(could not parse it: {error})"
            ) from error
    if isinstance(data, Mapping):
        data = data.get("turns")
    if not isinstance(data, list) or not data:
        raise HumanPayloadError("the transcript needs a non-empty list of {speaker, text} turns")
    max_turns, max_chars = _limit(settings)
    if len(data) > max_turns:
        raise HumanPayloadError(
            f"the transcript has {len(data)} turns; the limit is {max_turns} (EP_HUMAN_MAX_TURNS)"
        )
    turns: list[TranscriptTurn] = []
    total_chars = 0
    for index, raw in enumerate(data):
        if not isinstance(raw, Mapping):
            raise HumanPayloadError(f"transcript turn {index} is not an object")
        speaker = normalise_speaker(raw.get("speaker"))
        if speaker is None:
            raise HumanPayloadError(
                f"transcript turn {index} has speaker {raw.get('speaker')!r}; "
                "use 'learner'/'me' or 'other'/'partner'"
            )
        text = str(raw.get("text") or "").strip()
        if not text:
            raise HumanPayloadError(f"transcript turn {index} has no text")
        if len(text) > MAX_TURN_CHARS:
            raise HumanPayloadError(
                f"transcript turn {index} has {len(text)} characters; the limit is {MAX_TURN_CHARS}"
            )
        total_chars += len(text)
        if total_chars > max_chars:
            raise HumanPayloadError(
                f"the transcript has more than {max_chars} characters (EP_HUMAN_MAX_TEXT_CHARS)"
            )
        start_ms = raw.get("start_ms")
        end_ms = raw.get("end_ms")
        turns.append(
            TranscriptTurn(
                speaker=speaker,
                text=text,
                start_ms=float(start_ms) if isinstance(start_ms, (int, float)) else None,
                end_ms=float(end_ms) if isinstance(end_ms, (int, float)) else None,
            )
        )
    if not any(turn.speaker == SPEAKER_LEARNER for turn in turns):
        raise HumanPayloadError(
            "the transcript has no learner turn; label your own lines as 'learner' or 'me'"
        )
    return tuple(turns)


@dataclass(frozen=True, slots=True)
class FormNotes:
    """The post-session form ("o que travou", corrections, context)."""

    blocked: str
    corrections: str = ""
    context: str = ""

    def as_text(self) -> str:
        """The composed learner turn: one literal, quoteable note document."""
        parts = [FORM_HEADER, f"{FORM_BLOCKED}: {self.blocked}"]
        if self.corrections:
            parts.append(f"{FORM_CORRECTIONS}: {self.corrections}")
        if self.context:
            parts.append(f"{FORM_CONTEXT}: {self.context}")
        return "\n".join(parts)


def parse_form_notes(
    payload: object,
    *,
    settings: ExtSettings | None = None,
) -> FormNotes:
    """Validate the post-session form (JSON object or already-parsed mapping)."""
    data = payload
    if isinstance(data, str):
        import json

        text = data.strip()
        if not text:
            raise HumanPayloadError("the form payload is empty")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as error:
            raise HumanPayloadError(
                f"the form must be a JSON object with 'blocked' (and optionally "
                f"'corrections'/'context'): {error}"
            ) from error
    if not isinstance(data, Mapping):
        raise HumanPayloadError("the form must be a JSON object")
    max_turns, max_chars = _limit(settings)
    del max_turns  # the form is a single learner turn; the text cap is what matters
    blocked = str(data.get("blocked") or "").strip()
    corrections = str(data.get("corrections") or "").strip()
    context = str(data.get("context") or "").strip()
    if not blocked:
        raise HumanPayloadError(
            "the form needs 'blocked': what stopped you in the human conversation"
        )
    for name, value in (
        ("blocked", blocked),
        ("corrections", corrections),
        ("context", context),
    ):
        if len(value) > MAX_FIELD_CHARS:
            raise HumanPayloadError(
                f"the form field {name!r} has {len(value)} characters; "
                f"the limit is {MAX_FIELD_CHARS}"
            )
    notes = FormNotes(blocked=blocked, corrections=corrections, context=context)
    if len(notes.as_text()) > max_chars:
        raise HumanPayloadError(
            f"the form has more than {max_chars} characters (EP_HUMAN_MAX_TEXT_CHARS)"
        )
    return notes


def optional_label(value: object, *, field: str, limit: int = 64) -> str | None:
    """A short provenance label (e.g. the tool: italki, Toastmasters, Episoden)."""
    text = str(value or "").strip()
    if not text:
        return None
    if len(text) > limit:
        raise HumanPayloadError(f"{field} is longer than {limit} characters")
    return text


__all__ = [
    "FORM_BLOCKED",
    "FORM_CONTEXT",
    "FORM_CORRECTIONS",
    "FORM_HEADER",
    "MAX_FIELD_CHARS",
    "MAX_TURN_CHARS",
    "OTHER_ALIASES",
    "LEARNER_ALIASES",
    "SPEAKER_LEARNER",
    "SPEAKER_OTHER",
    "FormNotes",
    "TranscriptTurn",
    "normalise_speaker",
    "optional_label",
    "parse_form_notes",
    "parse_transcript",
]

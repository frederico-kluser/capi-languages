"""Note type and field mapping of the Anki mirror (ROADMAP §7 T7.3).

The bridge owns a dedicated note type instead of reusing ``Basic``:

* **front** — the situational cue in Portuguese only, so the card is answered by
  speaking the target sentence before the answer is revealed (the same rule as
  the review queue of T4.3);
* **back** — the target sentence, the three registers, the IPA, the PB trap tip
  and the reference audio stored by :meth:`AnkiConnectClient.store_media_file`.

``CardId`` is a hidden field carrying ``ep.spoken_cards.id``.  It makes the
mapping note → row explicit in both directions: the review import reads it back
and the exporter writes it, so a note does not depend on a mutable tag to be
recognised.

Tags are the other half of the mapping: every exported note carries
``ep::spoken`` (the mirror marker), ``ep::card::<uuid>`` and, when the card is
linked to an error node, ``ep::taxonomy::<taxonomy>`` and
``ep::pattern::<pattern_key>``.  The pattern tag is what lets the learner filter
the mirror by the PB→EN trap it repairs.
"""

from __future__ import annotations

import html
import re
import uuid
from collections.abc import Mapping, Sequence
from typing import Final

from app.ext.db.models import SpokenCard

#: Name of the dedicated note type (overridable through ``EP_ANKI_NOTE_TYPE``).
NOTE_TYPE_NAME: Final = "EP Spoken Card"

#: Field names, in order (``createModel.inOrderFields``).
FIELD_PROMPT_CUE: Final = "PromptCue"
FIELD_TARGET_SENTENCE: Final = "TargetSentence"
FIELD_REGISTERS: Final = "Registers"
FIELD_IPA: Final = "IPA"
FIELD_PB_TRAP_TIP: Final = "PBTrapTip"
FIELD_AUDIO: Final = "Audio"
FIELD_CARD_ID: Final = "CardId"

NOTE_TYPE_FIELDS: Final[tuple[str, ...]] = (
    FIELD_PROMPT_CUE,
    FIELD_TARGET_SENTENCE,
    FIELD_REGISTERS,
    FIELD_IPA,
    FIELD_PB_TRAP_TIP,
    FIELD_AUDIO,
    FIELD_CARD_ID,
)

#: Card templates of the note type: cue on the front, everything on the back.
NOTE_TYPE_TEMPLATES: Final[tuple[Mapping[str, str], ...]] = (
    {
        "Name": "Spoken card",
        "Front": "{{PromptCue}}",
        "Back": (
            "{{FrontSide}}<hr id=answer>"
            "<div class=sentence>{{TargetSentence}}</div>"
            "<div class=registers>{{Registers}}</div>"
            "<div class=ipa>{{IPA}}</div>"
            "<div class=trap>{{PBTrapTip}}</div>"
            "<div class=audio>{{Audio}}</div>"
        ),
    },
)

NOTE_TYPE_CSS: Final = (
    ".card { font-family: -apple-system, Segoe UI, sans-serif; font-size: 20px; "
    "text-align: left; color: #1f2933; background: #ffffff; padding: 16px; } "
    ".sentence { font-size: 24px; font-weight: 600; margin: 8px 0; } "
    ".registers, .ipa, .trap { font-size: 16px; color: #52606d; margin: 4px 0; } "
    ".ipa { font-family: ui-monospace, monospace; }"
)

#: Tag every mirror note carries (the Anki query anchor of the bridge).
MIRROR_TAG: Final = "ep::spoken"

#: Prefix of the per-card tag (``ep::card::<uuid>``).
CARD_TAG_PREFIX: Final = "ep::card::"

#: Prefix of the error-node taxonomy tag.
TAXONOMY_TAG_PREFIX: Final = "ep::taxonomy::"

#: Prefix of the error-node pattern tag.
PATTERN_TAG_PREFIX: Final = "ep::pattern::"

#: Prefix of the card source tag (``ep::source::mining``).
SOURCE_TAG_PREFIX: Final = "ep::source::"

#: Characters allowed in a generated tag: safe inside an Anki search query.
_TAG_CLEAN = re.compile(r"[^A-Za-z0-9_:-]+")
_MAX_TAG_LENGTH = 64

#: Caps the tag list of a note (the bridge never needs dozens of tags).
MAX_TAGS = 40

#: Caps a card tag copied from ``ep.spoken_cards.tags``.
MAX_CARD_TAG_LENGTH = 32


def sanitise_tag(value: str, *, limit: int = _MAX_TAG_LENGTH) -> str:
    """Turn arbitrary text into one tag Anki accepts.

    Anki tags cannot contain whitespace, and ``"``/``*``/``_`` change the meaning
    of a ``tag:`` search.  Generated tags therefore keep only letters, digits,
    ``_``, ``-`` and the ``::`` hierarchy separator:

    >>> sanitise_tag("push back on")
    'push-back-on'
    """
    text = _TAG_CLEAN.sub("-", str(value).strip()).strip("-:")
    return text[:limit]


def card_tag(card_id: uuid.UUID | str) -> str:
    """The per-card tag (``ep::card::<uuid>``)."""
    return f"{CARD_TAG_PREFIX}{sanitise_tag(str(card_id))}"


def mirror_query() -> str:
    """Anki query selecting every mirror note (used by the health check)."""
    return f'tag:"{MIRROR_TAG}"'


def deck_query(deck: str) -> str:
    """Anki query selecting one deck.

    Deck names are generated config, so a literal ``"`` is removed instead of
    guessed at: the name in ``config/flags.yaml`` comes from ROADMAP §3.6 and
    uses ``::`` as the hierarchy separator.
    """
    safe = str(deck).replace('"', "").strip()
    return f'deck:"{safe}"'


def audio_marker(filename: str | None) -> str:
    """The Anki sound marker of a stored MP3 (``[sound:name.mp3]``)."""
    return "" if not filename else f"[sound:{filename}]"


def registers_html(card: SpokenCard) -> str:
    """The three registers of a card, one escaped line each (empty when absent)."""
    lines: list[str] = []
    for label, value in (
        ("casual", card.register_casual),
        ("native", card.register_native),
        ("formal", card.register_formal),
    ):
        text = (value or "").strip()
        if text:
            lines.append(f"<div><b>{label}</b>: {html.escape(text, quote=False)}</div>")
    return "".join(lines)


def note_fields(card: SpokenCard, *, audio_filename: str | None = None) -> dict[str, str]:
    """Map one ``ep.spoken_cards`` row onto the note-type fields.

    Everything the learner needs to review the card offline is here: the cue in
    Portuguese (front), the sentence, the three registers, the IPA, the PB trap
    tip and the reference MP3 stored through ``storeMediaFile`` (back).
    """
    return {
        FIELD_PROMPT_CUE: html.escape(card.prompt_cue or "", quote=False),
        FIELD_TARGET_SENTENCE: html.escape(card.target_sentence or "", quote=False),
        FIELD_REGISTERS: registers_html(card),
        FIELD_IPA: html.escape(card.target_ipa or "", quote=False),
        FIELD_PB_TRAP_TIP: html.escape(card.pb_trap_tip or "", quote=False),
        FIELD_AUDIO: audio_marker(audio_filename),
        FIELD_CARD_ID: str(card.id),
    }


def tags_for_card(
    card: SpokenCard,
    *,
    taxonomy: str | None = None,
    pattern_key: str | None = None,
) -> list[str]:
    """The mirror tags of one card: marker, id, source, card tags and error node."""
    tags: list[str] = [MIRROR_TAG, card_tag(card.id)]
    source = sanitise_tag(card.source or "")
    if source:
        tags.append(f"{SOURCE_TAG_PREFIX}{source}")
    if taxonomy:
        tags.append(f"{TAXONOMY_TAG_PREFIX}{sanitise_tag(taxonomy)}")
    if pattern_key:
        tags.append(f"{PATTERN_TAG_PREFIX}{sanitise_tag(pattern_key)}")
    for raw in card.tags or []:
        tag = sanitise_tag(str(raw), limit=MAX_CARD_TAG_LENGTH)
        if tag and tag not in tags:
            tags.append(tag)
    unique: list[str] = []
    for tag in tags:
        if tag not in unique:
            unique.append(tag)
    return unique[:MAX_TAGS]


def card_uuid_from_note(fields: Mapping[str, str]) -> uuid.UUID | None:
    """Parse the hidden ``CardId`` field, or ``None`` when it is absent/invalid."""
    raw = (fields.get(FIELD_CARD_ID) or "").strip()
    if not raw:
        return None
    try:
        return uuid.UUID(raw)
    except (TypeError, ValueError):
        return None


def is_mirror_note(tags: Sequence[str], fields: Mapping[str, str] | None = None) -> bool:
    """True when a note came from this bridge (mirror tag or ``CardId`` field)."""
    if MIRROR_TAG in tuple(tags or ()):
        return True
    return bool(fields) and card_uuid_from_note(fields or {}) is not None


def note_payload(
    card: SpokenCard,
    *,
    deck: str,
    model_name: str,
    audio_filename: str | None = None,
    taxonomy: str | None = None,
    pattern_key: str | None = None,
) -> dict[str, object]:
    """The ``addNote.note`` object of one card (idempotency is the service's)."""
    return {
        "deckName": deck,
        "modelName": model_name,
        "fields": note_fields(card, audio_filename=audio_filename),
        "tags": tags_for_card(card, taxonomy=taxonomy, pattern_key=pattern_key),
        "options": {"allowDuplicate": False, "duplicateScope": "deck"},
    }


__all__ = [
    "CARD_TAG_PREFIX",
    "FIELD_AUDIO",
    "FIELD_CARD_ID",
    "FIELD_IPA",
    "FIELD_PB_TRAP_TIP",
    "FIELD_PROMPT_CUE",
    "FIELD_REGISTERS",
    "FIELD_TARGET_SENTENCE",
    "MAX_CARD_TAG_LENGTH",
    "MAX_TAGS",
    "MIRROR_TAG",
    "NOTE_TYPE_CSS",
    "NOTE_TYPE_FIELDS",
    "NOTE_TYPE_NAME",
    "NOTE_TYPE_TEMPLATES",
    "PATTERN_TAG_PREFIX",
    "SOURCE_TAG_PREFIX",
    "TAXONOMY_TAG_PREFIX",
    "audio_marker",
    "card_tag",
    "card_uuid_from_note",
    "deck_query",
    "is_mirror_note",
    "mirror_query",
    "note_fields",
    "note_payload",
    "registers_html",
    "sanitise_tag",
    "tags_for_card",
]

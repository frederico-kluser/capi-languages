"""asbplayer / Yomitan sentence-mining adapter (ROADMAP §7 T7.3).

asbplayer does not have a single export format: it talks to AnkiConnect and lets
the learner choose the deck, the note type and the field mapping (its
``Ctrl+Shift+X`` card dialog renders templates such as ``{sentence}``,
``{translation}``, ``{word}``, ``{audio}``).  This module is therefore a
**straightforward adapter**, not a reimplementation of asbplayer:

* :func:`sentence_from_note` / :func:`word_from_note` read an Anki note back into
  :class:`MiningSentence` / :class:`MiningWord` through configurable field
  aliases, so a Yomitan note (``Word``/``Sentence``/``Translation``) and an
  asbplayer note with renamed fields both work;
* :func:`parse_mining_payload` accepts the portable JSON/TSV interchange format
  this project documents (so a mined file can be imported without Anki), and
  :func:`export_json` / :func:`export_tsv` produce it;
* :func:`to_anki_fields` renders the asbplayer field-template style, which is
  what a learner pastes into asbplayer's field mapping.

HTML is stripped with the standard library (Anki fields are HTML) and the
``[sound:…]``/``[image:…]`` markers asbplayer writes are dropped: a mined
sentence is the text a learner heard, not the markup around it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from html.parser import HTMLParser

from app.ext.integrations.anki.client import AnkiNoteInfo
from app.ext.integrations.anki.errors import MiningPayloadError

#: The canonical keys of the portable sentence-mining interchange format.
JSON_KEYS: tuple[str, ...] = ("sentence", "translation", "word", "source", "timestamp", "tags")

#: Field-name aliases of the common Anki note types (asbplayer, Yomitan, Migaku).
DEFAULT_SENTENCE_FIELDS: tuple[str, ...] = ("Sentence", "Expression", "Front", "Text", "Example")
DEFAULT_TRANSLATION_FIELDS: tuple[str, ...] = (
    "Translation",
    "Back",
    "Meaning",
    "Definition",
    "Translation PT",
)
DEFAULT_WORD_FIELDS: tuple[str, ...] = ("Word", "Vocabulary", "Term", "Expression")
DEFAULT_POS_FIELDS: tuple[str, ...] = ("PartOfSpeech", "POS", "Part of Speech")
DEFAULT_SOURCE_FIELDS: tuple[str, ...] = ("Source", "URL", "Url", "Video")
DEFAULT_TIMESTAMP_FIELDS: tuple[str, ...] = ("Timestamp", "Time")

#: Placeholders accepted by the asbplayer-style field templates.
TEMPLATE_KEYS: tuple[str, ...] = ("sentence", "translation", "word", "source", "timestamp")

#: A ready-to-paste asbplayer field mapping for the bridge's own mined export.
DEFAULT_ANKI_FIELD_MAP: Mapping[str, str] = {
    "Sentence": "{sentence}",
    "Translation": "{translation}",
    "Word": "{word}",
    "Source": "{source}",
    "Timestamp": "{timestamp}",
}

_SOUND_MARKERS = re.compile(r"\[(?:sound|image|audio):[^\]]*\]", re.IGNORECASE)
_WHITESPACE = re.compile(r"[ \t]+")
_TAG_SEPARATORS = re.compile(r"[,;]")


@dataclass(frozen=True, slots=True)
class MiningFieldMap:
    """Field aliases used to read a mined Anki note back into a sentence."""

    sentence: tuple[str, ...] = DEFAULT_SENTENCE_FIELDS
    translation: tuple[str, ...] = DEFAULT_TRANSLATION_FIELDS
    word: tuple[str, ...] = DEFAULT_WORD_FIELDS
    pos: tuple[str, ...] = DEFAULT_POS_FIELDS
    source: tuple[str, ...] = DEFAULT_SOURCE_FIELDS
    timestamp: tuple[str, ...] = DEFAULT_TIMESTAMP_FIELDS


@dataclass(frozen=True, slots=True)
class MiningSentence:
    """One mined sentence: what the learner almost understood."""

    sentence: str
    translation: str | None = None
    word: str | None = None
    source: str | None = None
    timestamp: str | None = None
    tags: tuple[str, ...] = ()
    note_id: int | None = None

    def __post_init__(self) -> None:
        text = plain_text(self.sentence)
        if not text:
            raise MiningPayloadError("a mined sentence needs a non-empty 'sentence'")
        object.__setattr__(self, "sentence", text)

    def as_dict(self) -> dict[str, object]:
        """JSON-serialisable form of the interchange format."""
        return {
            "sentence": self.sentence,
            "translation": self.translation,
            "word": self.word,
            "source": self.source,
            "timestamp": self.timestamp,
            "tags": list(self.tags),
            "note_id": self.note_id,
        }


@dataclass(frozen=True, slots=True)
class MiningWord:
    """One mined vocabulary item (the ``Word`` field of asbplayer/Yomitan)."""

    term: str
    translation: str | None = None
    pos: str | None = None
    source: str | None = None
    note_id: int | None = None

    def __post_init__(self) -> None:
        term = plain_text(self.term)
        if not term:
            raise MiningPayloadError("a mined word needs a non-empty 'word'")
        object.__setattr__(self, "term", term)


class _TextExtractor(HTMLParser):
    """Turn an Anki field into text: block tags become line breaks."""

    _BREAKS = frozenset({"br", "div", "p", "li", "tr", "hr"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.failed = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._BREAKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._BREAKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def plain_text(value: object) -> str:
    """Plain text of an Anki field (HTML and media markers removed).

    >>> plain_text("I'd <b>push back</b> on that.<br>[sound:abc.mp3]")
    "I'd push back on that."
    """
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    text = _SOUND_MARKERS.sub(" ", value)
    extractor = _TextExtractor()
    try:
        extractor.feed(text)
        extractor.close()
        pieces = extractor.parts
    except Exception:  # noqa: BLE001 - malformed HTML falls back to a tag strip
        return _fallback_strip(text)
    lines = []
    for line in "".join(pieces).splitlines():
        cleaned = _WHITESPACE.sub(" ", line).strip()
        if cleaned:
            lines.append(cleaned)
    return "\n".join(lines).strip()


def _fallback_strip(text: str) -> str:
    without_tags = re.sub(r"<[^>]+>", " ", text)
    return _WHITESPACE.sub(" ", without_tags).strip()


def _field_index(fields: Mapping[str, str]) -> dict[str, str]:
    """Field lookup that ignores case and surrounding whitespace."""
    return {
        str(name).strip().casefold(): value
        for name, value in fields.items()
        if isinstance(value, str)
    }


def first_field(
    fields: Mapping[str, str], names: Sequence[str], *, plain: bool = True
) -> str | None:
    """First non-empty value among ``names`` (case-insensitive), or ``None``."""
    index = _field_index(fields)
    for name in names:
        raw = index.get(str(name).strip().casefold())
        if not raw:
            continue
        text = plain_text(raw) if plain else raw
        if text:
            return text
    return None


def sentence_from_note(
    note: AnkiNoteInfo, *, field_map: MiningFieldMap | None = None
) -> MiningSentence | None:
    """Read one Anki note as a :class:`MiningSentence`, or ``None`` if unusable."""
    mapping = field_map or MiningFieldMap()
    sentence = first_field(note.fields, mapping.sentence)
    if not sentence:
        return None
    return MiningSentence(
        sentence=sentence,
        translation=first_field(note.fields, mapping.translation),
        word=first_field(note.fields, mapping.word),
        source=first_field(note.fields, mapping.source),
        timestamp=first_field(note.fields, mapping.timestamp),
        tags=tuple(note.tags),
        note_id=note.note_id,
    )


def word_from_note(
    note: AnkiNoteInfo, *, field_map: MiningFieldMap | None = None
) -> MiningWord | None:
    """Read one vocabulary note as a :class:`MiningWord`, or ``None``."""
    mapping = field_map or MiningFieldMap()
    term = first_field(note.fields, mapping.word)
    if not term:
        return None
    return MiningWord(
        term=term,
        translation=first_field(note.fields, mapping.translation),
        pos=first_field(note.fields, mapping.pos),
        source=first_field(note.fields, mapping.source),
        note_id=note.note_id,
    )


# --------------------------------------------------------------------------- #
# Portable JSON/TSV interchange format
# --------------------------------------------------------------------------- #
def _as_list(payload: object) -> list[object]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, Mapping):
        for key in ("sentences", "cards", "items"):
            value = payload.get(key)
            if isinstance(value, list):
                return list(value)
        return [payload]
    raise MiningPayloadError(
        "the sentence-mining JSON must be a list of objects, or an object with a "
        "'sentences' list; got " + type(payload).__name__
    )


def _pick(raw: Mapping[str, object], keys: Sequence[str]) -> str | None:
    index = {str(key).casefold(): value for key, value in raw.items()}
    for key in keys:
        value = index.get(key.casefold())
        if isinstance(value, str) and plain_text(value):
            return plain_text(value)
    return None


def _tags_of(raw: object) -> tuple[str, ...]:
    if isinstance(raw, str):
        return tuple(tag.strip() for tag in _TAG_SEPARATORS.split(raw) if tag.strip())
    if isinstance(raw, list):
        return tuple(str(tag).strip() for tag in raw if str(tag).strip())
    return ()


def parse_mining_json(text: str) -> list[MiningSentence]:
    """Parse the portable JSON payload into mined sentences."""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as error:
        raise MiningPayloadError(
            f"the sentence-mining payload is not valid JSON ({error}); export it as "
            "UTF-8 JSON or TSV (README of the bridge / ROADMAP §R6)"
        ) from error
    sentences: list[MiningSentence] = []
    for item in _as_list(payload):
        if not isinstance(item, Mapping):
            continue
        raw_sentence = _pick(item, ("sentence", "text", "expression"))
        if raw_sentence is None:
            continue
        sentences.append(
            MiningSentence(
                sentence=raw_sentence,
                translation=_pick(item, ("translation", "meaning", "definition")),
                word=_pick(item, ("word", "term")),
                source=_pick(item, ("source", "url", "video")),
                timestamp=_pick(item, ("timestamp", "time")),
                tags=_tags_of(item.get("tags")),
                note_id=int(item["note_id"]) if isinstance(item.get("note_id"), int) else None,
            )
        )
    if not sentences:
        raise MiningPayloadError(
            "the sentence-mining JSON has no usable entry: each object needs a "
            "'sentence' (or 'text') key"
        )
    return sentences


def parse_mining_tsv(text: str) -> list[MiningSentence]:
    """Parse a TSV payload (header optional) into mined sentences."""
    rows = [
        line.split("\t")
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if not rows:
        raise MiningPayloadError("the sentence-mining TSV is empty")
    positional = ["sentence", "translation", "word", "source", "timestamp", "tags"]
    header = [cell.strip().casefold() for cell in rows[0]]
    has_header = "sentence" in header
    indexes = {name: header.index(name) for name in positional if name in header}
    if has_header:
        body = rows[1:]
    else:
        indexes = {name: index for index, name in enumerate(positional)}
        body = rows
    sentences: list[MiningSentence] = []
    for row in body:
        raw_sentence = _cell(row, indexes, "sentence")
        if not raw_sentence:
            continue
        sentences.append(
            MiningSentence(
                sentence=raw_sentence,
                translation=_cell(row, indexes, "translation"),
                word=_cell(row, indexes, "word"),
                source=_cell(row, indexes, "source"),
                timestamp=_cell(row, indexes, "timestamp"),
                tags=_tags_of(_cell(row, indexes, "tags") or ""),
            )
        )
    if not sentences:
        raise MiningPayloadError(
            "the sentence-mining TSV has no usable row: the first column must be the "
            "sentence (or the header must name a 'sentence' column)"
        )
    return sentences


def _cell(row: Sequence[str], indexes: Mapping[str, int], name: str) -> str | None:
    """One cell of a TSV row by column name (``None`` when absent or empty)."""
    index = indexes.get(name)
    if index is None or index >= len(row):
        return None
    return row[index].strip() or None


def parse_mining_payload(text: str, *, fmt: str = "auto") -> list[MiningSentence]:
    """Parse JSON or TSV (``fmt`` = ``auto``/``json``/``tsv``) into sentences."""
    stripped = (text or "").lstrip()
    if not stripped:
        raise MiningPayloadError("the sentence-mining payload is empty")
    kind = fmt.strip().lower() or "auto"
    if kind not in {"auto", "json", "tsv"}:
        raise MiningPayloadError(f"unknown payload format {fmt!r}; use auto, json or tsv")
    if kind == "auto":
        kind = "json" if stripped[0] in "[{" else "tsv"
    return parse_mining_json(text) if kind == "json" else parse_mining_tsv(text)


def export_json(sentences: Iterable[MiningSentence]) -> str:
    """Serialise mined sentences to the portable JSON format."""
    payload = [
        {
            "sentence": item.sentence,
            "translation": item.translation,
            "word": item.word,
            "source": item.source,
            "timestamp": item.timestamp,
            "tags": list(item.tags),
        }
        for item in sentences
    ]
    return json.dumps(payload, ensure_ascii=False, indent=2)


def export_tsv(sentences: Iterable[MiningSentence]) -> str:
    """Serialise mined sentences to the portable TSV format."""
    lines = ["\t".join(JSON_KEYS)]
    for item in sentences:
        row = [
            _cell_text(item.sentence),
            _cell_text(item.translation),
            _cell_text(item.word),
            _cell_text(item.source),
            _cell_text(item.timestamp),
            ",".join(item.tags),
        ]
        lines.append("\t".join(row))
    return "\n".join(lines) + "\n"


def _cell_text(value: str | None) -> str:
    """One TSV cell: no tab, no line break (the interchange format is flat)."""
    if not value:
        return ""
    return _WHITESPACE.sub(" ", str(value).replace("\n", " ")).strip()


# --------------------------------------------------------------------------- #
# asbplayer field templates
# --------------------------------------------------------------------------- #
class _SafeValues(dict[str, str]):
    """``format_map`` helper: an unknown placeholder renders as empty."""

    def __missing__(self, key: str) -> str:
        return ""


def to_anki_fields(
    sentence: MiningSentence,
    field_map: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Render the asbplayer-style field templates of one mined sentence.

    ``field_map`` is the mapping the learner configures in asbplayer (Anki field
    name → template); the default renders the bridge's own interchange keys.
    """
    mapping = field_map or DEFAULT_ANKI_FIELD_MAP
    values = _SafeValues(
        {
            "sentence": sentence.sentence,
            "translation": sentence.translation or "",
            "word": sentence.word or "",
            "source": sentence.source or "",
            "timestamp": sentence.timestamp or "",
        }
    )
    rendered: dict[str, str] = {}
    for field_name, template in mapping.items():
        try:
            rendered[str(field_name)] = str(template).format_map(values)
        except (KeyError, IndexError, ValueError) as error:
            raise MiningPayloadError(
                f"invalid asbplayer field template {template!r} for field {field_name!r}: "
                f"{error}; use {{{'|'.join(TEMPLATE_KEYS)}}}"
            ) from error
    return rendered


def note_from_sentence(
    sentence: MiningSentence,
    *,
    deck: str,
    model_name: str,
    field_map: Mapping[str, str] | None = None,
    tags: Sequence[str] = (),
) -> dict[str, object]:
    """An ``addNote.note`` object for a mined sentence (the asbplayer seam)."""
    merged = [*sentence.tags, *tags]
    unique: list[str] = []
    for tag in merged:
        text = str(tag).strip()
        if text and text not in unique:
            unique.append(text)
    return {
        "deckName": deck,
        "modelName": model_name,
        "fields": to_anki_fields(sentence, field_map),
        "tags": unique,
    }


__all__ = [
    "DEFAULT_ANKI_FIELD_MAP",
    "DEFAULT_POS_FIELDS",
    "DEFAULT_SENTENCE_FIELDS",
    "DEFAULT_SOURCE_FIELDS",
    "DEFAULT_TIMESTAMP_FIELDS",
    "DEFAULT_TRANSLATION_FIELDS",
    "DEFAULT_WORD_FIELDS",
    "JSON_KEYS",
    "TEMPLATE_KEYS",
    "MiningFieldMap",
    "MiningSentence",
    "MiningWord",
    "export_json",
    "export_tsv",
    "first_field",
    "note_from_sentence",
    "parse_mining_json",
    "parse_mining_payload",
    "parse_mining_tsv",
    "plain_text",
    "sentence_from_note",
    "to_anki_fields",
    "word_from_note",
]

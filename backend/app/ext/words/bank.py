"""Vocabulary bank: create, list, edit, suspend and archive words (ROADMAP T3.6).

Implements the storage side of ROADMAP §4.5 over the canonical ``ep.words`` table
(§3.5):

* :func:`term_norm` — the deduplication key: lowercase, trimmed, single spaces,
  trailing punctuation removed (``"Hello, "`` → ``"hello"``);
* :func:`create_word` — **idempotent**: the same ``(user_id, term_norm)`` never
  creates a second row, even under a concurrent insert (the unique constraint is
  the source of truth and the insert runs inside a savepoint);
* the **status machine** of ``ep.words.status``: a word starts ``enriching`` and
  can only move along :data:`ALLOWED_TRANSITIONS` (``enriching → ready |
  needs_review | error``, ``ready ↔ suspended``, ``* → archived``);
* every creation publishes ``word.created`` (``packages/contracts/events.yaml``),
  which is what wakes the enrichment worker up.

The service never commits on its own: the caller (the API route or a worker)
owns the transaction, so a failure in the caller rolls everything back.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.db.models import Word
from app.ext.events.bus import get_bus

logger = logging.getLogger(__name__)

#: Longest term accepted (the learner types a word or a short expression).
MAX_TERM_LENGTH: Final = 120

#: Characters removed from the end of the normalised term (dedup key only).
TRAILING_PUNCTUATION: Final = ".,;:!?…。、\'\"”’»"

#: ``ep.words.status`` values (ROADMAP §3.5).
STATUS_ENRICHING: Final = "enriching"
STATUS_READY: Final = "ready"
STATUS_NEEDS_REVIEW: Final = "needs_review"
STATUS_ERROR: Final = "error"
STATUS_SUSPENDED: Final = "suspended"
STATUS_ARCHIVED: Final = "archived"

STATUSES: Final[frozenset[str]] = frozenset(
    {
        STATUS_ENRICHING,
        STATUS_READY,
        STATUS_NEEDS_REVIEW,
        STATUS_ERROR,
        STATUS_SUSPENDED,
        STATUS_ARCHIVED,
    }
)

#: Where a word comes from (``ep.words.source``, §3.5).
SOURCES: Final[frozenset[str]] = frozenset({"manual", "insight", "mining", "import"})

#: The status machine of T3.6. ``archived`` is terminal: words are never deleted.
ALLOWED_TRANSITIONS: Final[dict[str, frozenset[str]]] = {
    # A word can be archived at any point: the learner may change their mind while
    # the enrichment is still running, and the row must stay for the logs (§3.5).
    STATUS_ENRICHING: frozenset(
        {STATUS_READY, STATUS_NEEDS_REVIEW, STATUS_ERROR, STATUS_ARCHIVED}
    ),
    STATUS_NEEDS_REVIEW: frozenset({STATUS_READY, STATUS_ENRICHING, STATUS_SUSPENDED, STATUS_ARCHIVED}),
    STATUS_READY: frozenset({STATUS_ENRICHING, STATUS_SUSPENDED, STATUS_ARCHIVED}),
    STATUS_ERROR: frozenset({STATUS_ENRICHING, STATUS_NEEDS_REVIEW, STATUS_ARCHIVED}),
    STATUS_SUSPENDED: frozenset({STATUS_READY, STATUS_ENRICHING, STATUS_ARCHIVED}),
    STATUS_ARCHIVED: frozenset(),
}

_SPACES = re.compile(r"\s+")
_APOSTROPHES = str.maketrans({"’": "'", "‘": "'", "`": "'"})


class WordBankError(ValueError):
    """Base class for vocabulary-bank errors."""


class WordNotFoundError(WordBankError):
    """No word with that id belongs to the user."""


class InvalidWordError(WordBankError):
    """The request cannot produce a valid ``ep.words`` row."""


class InvalidTransitionError(WordBankError):
    """The requested status change is not in :data:`ALLOWED_TRANSITIONS`."""


def term_norm(term: str) -> str:
    """The deduplication key of a term (ROADMAP T3.6: normalisation).

    Lowercase, trimmed, internal whitespace collapsed to one space, straight
    apostrophes, and trailing punctuation removed:

    >>> term_norm("  The   Sea, ")
    'the sea'
    >>> term_norm("Don’t!")
    "don't"
    """
    text = term.translate(_APOSTROPHES).casefold()
    text = _SPACES.sub(" ", text).strip()
    text = text.rstrip(TRAILING_PUNCTUATION).strip()
    if len(text) > MAX_TERM_LENGTH:
        raise InvalidWordError(f"term is longer than {MAX_TERM_LENGTH} characters")
    if not text:
        raise InvalidWordError("term is empty")
    if not re.search(r"[a-z0-9]", text):
        raise InvalidWordError(f"term {term!r} has no letters or digits")
    return text


def display_term(term: str) -> str:
    """The term as the learner typed it, cleaned but keeping the original case."""
    text = term.translate(_APOSTROPHES)
    text = _SPACES.sub(" ", text).strip()
    if len(text) > MAX_TERM_LENGTH:
        raise InvalidWordError(f"term is longer than {MAX_TERM_LENGTH} characters")
    return text


def can_transition(current: str, new: str) -> bool:
    """True when ``current → new`` is allowed by the status machine."""
    if current == new:
        return True
    return new in ALLOWED_TRANSITIONS.get(current, frozenset())


def check_transition(current: str, new: str) -> str:
    """Validate a status change and return the new status."""
    if new not in STATUSES:
        raise InvalidWordError(f"unknown word status {new!r}; expected one of {sorted(STATUSES)}")
    if not can_transition(current, new):
        raise InvalidTransitionError(
            f"cannot move a word from {current!r} to {new!r} "
            f"(allowed: {sorted(ALLOWED_TRANSITIONS.get(current, frozenset()))})"
        )
    return new


@dataclass(frozen=True, slots=True)
class CreatedWord:
    """Result of :func:`create_word`: the row and whether it was really new."""

    word: Word
    created: bool

    @property
    def word_id(self) -> uuid.UUID:
        return self.word.id


async def find_by_term(
    session: AsyncSession, user_id: int, term: str
) -> Word | None:
    """The user's word with the same normalised term, if it exists."""
    normalised = term_norm(term)
    result = await session.execute(
        select(Word).where(Word.user_id == user_id, Word.term_norm == normalised)
    )
    return result.scalar_one_or_none()


async def get_word(
    session: AsyncSession, word_id: uuid.UUID | str, *, user_id: int | None = None
) -> Word | None:
    """One word by id; when ``user_id`` is given it must own the row."""
    try:
        identifier = word_id if isinstance(word_id, uuid.UUID) else uuid.UUID(str(word_id))
    except (TypeError, ValueError):
        return None
    word = await session.get(Word, identifier)
    if word is None or (user_id is not None and word.user_id != user_id):
        return None
    return word


async def require_word(
    session: AsyncSession, word_id: uuid.UUID | str, *, user_id: int | None = None
) -> Word:
    """Like :func:`get_word`, but raises :class:`WordNotFoundError`."""
    word = await get_word(session, word_id, user_id=user_id)
    if word is None:
        raise WordNotFoundError(f"word {word_id!r} not found")
    return word


async def create_word(
    session: AsyncSession,
    user_id: int,
    term: str,
    *,
    pos: str | None = None,
    translation_main: str | None = None,
    source: str = "manual",
    source_ref: str | None = None,
    status: str = STATUS_ENRICHING,
    publish: bool = True,
) -> CreatedWord:
    """Add a word to the bank idempotently and publish ``word.created``.

    Returns the existing row (``created=False``) when the user already has that
    ``term_norm``. A concurrent insert that wins the race is caught through the
    ``words_term_unique`` constraint: the savepoint is rolled back and the winner
    is returned, so the caller always sees exactly one row per normalised term
    (T3.6 acceptance criterion).
    """
    if source not in SOURCES:
        raise InvalidWordError(f"unknown source {source!r}; expected one of {sorted(SOURCES)}")
    display = display_term(term)
    normalised = term_norm(display)
    check_transition(STATUS_ENRICHING, status)

    existing = await find_by_term(session, user_id, normalised)
    if existing is not None:
        return CreatedWord(existing, False)

    word = Word(
        user_id=user_id,
        term=display,
        term_norm=normalised,
        pos=pos,
        translation_main=translation_main,
        source=source,
        source_ref=source_ref,
        status=status,
    )
    try:
        async with session.begin_nested():
            session.add(word)
            await session.flush()
    except IntegrityError:
        existing = await find_by_term(session, user_id, normalised)
        if existing is None:  # pragma: no cover - only a non-unique IntegrityError
            raise
        return CreatedWord(existing, False)

    if publish:
        await publish_word_created(word)
    return CreatedWord(word, True)


async def update_word(
    session: AsyncSession,
    word_id: uuid.UUID | str,
    *,
    user_id: int | None = None,
    term: str | None = None,
    pos: str | None = None,
    translation_main: str | None = None,
    translations_accepted: Iterable[str] | None = None,
    homophones: Iterable[str] | None = None,
    example_en: str | None = None,
    example_pt: str | None = None,
    false_friend_note: str | None = None,
    status: str | None = None,
) -> Word:
    """Edit a word (``PATCH /words/{id}``).

    Only the arguments that are not ``None`` change; passing ``term`` moves the
    word back to ``enriching`` when it actually changed, because its translations,
    IPA and examples no longer describe it: the derived columns are cleared and
    the next enrichment refills them. Distractor rows are replaced when the word
    is enriched again (``word.enriched`` → ``word_distractors``).
    """
    word = await require_word(session, word_id, user_id=user_id)

    if term is not None:
        display = display_term(term)
        normalised = term_norm(display)
        if normalised != word.term_norm:
            clash = await find_by_term(session, word.user_id, normalised)
            if clash is not None and clash.id != word.id:
                raise InvalidWordError(f"the bank already has {clash.term!r}")
            word.term = display
            word.term_norm = normalised
            _clear_enrichment(word)
            if status is None:
                status = STATUS_ENRICHING
    if pos is not None:
        word.pos = pos
    if translation_main is not None:
        word.translation_main = translation_main
    if translations_accepted is not None:
        word.translations_accepted = _clean_list(translations_accepted)
    if homophones is not None:
        word.homophones = _clean_list(homophones)
    if example_en is not None:
        word.example_en = example_en
    if example_pt is not None:
        word.example_pt = example_pt
    if false_friend_note is not None:
        word.false_friend_note = false_friend_note
    if status is not None:
        check_transition(word.status, status)
        word.status = status
    await session.flush()
    return word


async def set_status(
    session: AsyncSession,
    word_id: uuid.UUID | str,
    status: str,
    *,
    user_id: int | None = None,
) -> Word:
    """Move a word along the status machine (fails on an illegal transition)."""
    word = await require_word(session, word_id, user_id=user_id)
    check_transition(word.status, status)
    word.status = status
    await session.flush()
    return word


async def suspend_word(
    session: AsyncSession, word_id: uuid.UUID | str, *, user_id: int | None = None
) -> Word:
    """Suspend a word: it keeps its history but leaves the game queue (§4.5)."""
    return await set_status(session, word_id, STATUS_SUSPENDED, user_id=user_id)


async def archive_word(
    session: AsyncSession, word_id: uuid.UUID | str, *, user_id: int | None = None
) -> Word:
    """Archive a word: terminal status, the row and its review logs are kept."""
    return await set_status(session, word_id, STATUS_ARCHIVED, user_id=user_id)


async def resume_word(
    session: AsyncSession, word_id: uuid.UUID | str, *, user_id: int | None = None
) -> Word:
    """Bring a suspended word back into the queue."""
    return await set_status(session, word_id, STATUS_READY, user_id=user_id)


async def list_words(
    session: AsyncSession,
    user_id: int,
    *,
    status: str | None = None,
    statuses: Iterable[str] | None = None,
    query: str | None = None,
    limit: int = 100,
    offset: int = 0,
    include_archived: bool = False,
) -> list[Word]:
    """The user's bank, newest first (``GET /words``).

    ``include_archived`` defaults to false so the list the learner sees is the
    active bank; passing ``status``/``statuses`` narrows it explicitly.
    """
    if limit < 1 or limit > 500:
        raise InvalidWordError("limit must be between 1 and 500")
    if offset < 0:
        raise InvalidWordError("offset cannot be negative")

    statement = select(Word).where(Word.user_id == user_id)
    wanted: set[str] = set()
    if status is not None:
        if status not in STATUSES:
            raise InvalidWordError(f"unknown word status {status!r}")
        wanted.add(status)
    if statuses is not None:
        requested = set(statuses)
        unknown = requested - STATUSES
        if unknown:
            raise InvalidWordError(f"unknown word statuses {sorted(unknown)}")
        wanted |= requested
    if wanted:
        statement = statement.where(Word.status.in_(sorted(wanted)))
    elif not include_archived:
        statement = statement.where(Word.status != STATUS_ARCHIVED)
    if query:
        statement = statement.where(Word.term_norm.contains(term_norm(query)))
    statement = statement.order_by(Word.created_at.desc(), Word.term_norm).limit(limit).offset(offset)
    result = await session.execute(statement)
    return list(result.scalars().all())


async def bank_words(
    session: AsyncSession, user_id: int, *, status: str = STATUS_READY, limit: int = 500
) -> list[Word]:
    """The words whose distractors may come from the learner's own bank (§4.5)."""
    if status not in STATUSES:
        raise InvalidWordError(f"unknown word status {status!r}")
    result = await session.execute(
        select(Word)
        .where(Word.user_id == user_id, Word.status == status)
        .order_by(Word.created_at.desc())
        .limit(limit)
    )
    return list(result.scalars().all())


# -- events ----------------------------------------------------------------
async def _publish(event: str, word: Word, **extra: Any) -> None:
    """Publish a word event; a broken bus must never lose the bank write."""
    payload: dict[str, Any] = {"word_id": str(word.id), **extra}
    try:
        await get_bus().publish(event, str(word.id), payload)
    except Exception:  # noqa: BLE001 - the bank keeps working when the bus is down
        logger.warning("could not publish %s for word %s", event, word.id, exc_info=True)


async def publish_word_created(word: Word) -> None:
    """``word.created`` (producer: ``/api/ext/words``; consumer: word_enrichment)."""
    await _publish("word.created", word)


async def publish_word_enriched(word: Word) -> None:
    """``word.enriched`` (consumer: word_distractors, and later words_audio)."""
    await _publish("word.enriched", word)


async def publish_word_ready(word: Word) -> None:
    """``word.ready`` — both validated distractor pools exist (consumer: SSE)."""
    await _publish("word.ready", word)


def _clean_list(values: Iterable[str]) -> list[str]:
    """Deduplicate a text list, keeping order and dropping empties."""
    cleaned: list[str] = []
    for value in values:
        text = str(value).strip()
        if text and text not in cleaned:
            cleaned.append(text)
    return cleaned


def _clear_enrichment(word: Word) -> None:
    """Drop everything that described the old spelling (a new term starts over)."""
    word.pos = None
    word.ipa = None
    word.translation_main = None
    word.translations_accepted = []
    word.homophones = []
    word.example_en = None
    word.example_pt = None
    word.false_friend_note = None
    word.audio_json = None


__all__ = [
    "ALLOWED_TRANSITIONS",
    "CreatedWord",
    "InvalidTransitionError",
    "InvalidWordError",
    "MAX_TERM_LENGTH",
    "SOURCES",
    "STATUSES",
    "STATUS_ARCHIVED",
    "STATUS_ENRICHING",
    "STATUS_ERROR",
    "STATUS_NEEDS_REVIEW",
    "STATUS_READY",
    "STATUS_SUSPENDED",
    "WordBankError",
    "WordNotFoundError",
    "archive_word",
    "bank_words",
    "can_transition",
    "check_transition",
    "create_word",
    "display_term",
    "find_by_term",
    "get_word",
    "list_words",
    "publish_word_created",
    "publish_word_enriched",
    "publish_word_ready",
    "require_word",
    "resume_word",
    "set_status",
    "suspend_word",
    "term_norm",
    "update_word",
]

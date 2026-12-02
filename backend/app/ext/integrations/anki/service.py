"""Export, import and sync between ``ep`` and Anki (ROADMAP §7 T7.3, ADR-005).

The architecture follows ADR-005: **the app is the source of truth of the
schedule**, the Anki deck is a mirror.

* **Export** — an ``active`` ``ep.spoken_cards`` row becomes one note of the
  bridge's own note type, with the reference MP3 stored through
  ``storeMediaFile``.  ``anki_note_id`` is the idempotency key: a card that
  already has one is never added twice (if the note disappeared from Anki it is
  recreated and the column updated; if AnkiConnect refuses a duplicate, the
  existing note found by the per-card tag is adopted).
* **Mining import** — the notes of the configured asbplayer deck become
  ``spoken_cards`` with ``source = 'mining'`` and ``status = 'proposed'`` (the
  learner accepts them in T4.4, exactly like a synthesized card), and the notes
  of the vocabulary deck enter the word bank through the T3.6 service, which
  deduplicates by ``term_norm``.  Idempotency is the Anki note id plus the
  normalised sentence.
* **Review import** — the reviews made in Anki come back as append-only
  ``mode = 'anki_mobile'`` rows (``getReviewsOfCards``).  Three guards keep the
  FSRS fold honest and avoid counting anything twice:

  1. only the reviews **newer** than the card's last logged review are applied,
     in chronological order — an old Anki review can never move the schedule
     backwards;
  2. only a graded recall is imported (revlog ``type`` 0/1/2 with ``ease``
     1–4); filtered/cram/manual events are not a rating and are skipped;
  3. only cards of the **mirror** are considered (``source != 'mining'``): the
     mining deck has its own Anki schedule and replaying it would be the double
     scheduling T7.3 forbids.

The service never commits: the API route (or the worker) owns the transaction,
and publishes the events after the commit so a consumer never sees a row that
was rolled back.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.db.models import ErrorNode, SpokenCard, SpokenReviewLog, Word
from app.ext.integrations.anki import asbplayer, notes
from app.ext.integrations.anki.client import (
    AnkiConnectClient,
    AnkiNoteInfo,
    AnkiReviewRecord,
)
from app.ext.integrations.anki.config import MIN_API_VERSION, NOTE_INFO_CHUNK, AnkiConfig
from app.ext.integrations.anki.errors import (
    AnkiActionError,
    AnkiCardNotExportableError,
    AnkiCardNotFoundError,
    AnkiConnectionError,
    AnkiError,
    AnkiProtocolError,
)
from app.ext.srs import service as srs_service
from app.ext.srs.cards import as_utc
from app.ext.srs.errors import CardNotReviewableError
from app.ext.srs.queue import FROZEN_STATUSES, ReviewOutcome, publish_review_logged
from app.ext.srs.queue import review as queue_review
from app.ext.srs.scheduler import load_srs_config
from app.ext.tts.cache import TTSStore, build_store, card_audio_key
from app.ext.words import bank

logger = logging.getLogger(__name__)

#: ``ep.spoken_review_logs.mode`` of an imported Anki review (§3.5).
ANKI_MODE: Final = "anki_mobile"

#: ``ep.spoken_cards.status`` an export requires (§7 T7.3 "only active cards").
EXPORTABLE_STATUS: Final = "active"

#: ``ep.spoken_cards.source`` of a mined candidate; never mirrored back.
MINED_SOURCE: Final = "mining"

#: How many pending cards one export call mirrors when the caller does not say.
DEFAULT_EXPORT_LIMIT: Final = 25

#: §3.9 layout of the reference clip the bridge stores in Anki's media folder.
TARGET_AUDIO_VARIANT: Final = "target"
TARGET_AUDIO_SPEED: Final = 1.0

#: Timeout of the fallback download of the signed reference URL.
AUDIO_FETCH_TIMEOUT_S: Final = 15.0

#: Caps a card tag list copied from Anki (T4.4 accepts at most 8).
MAX_MINED_TAGS: Final = 8

#: Prefix of the provisional Portuguese cue of a mined candidate.
MINED_CUE_WITH_TRANSLATION: Final = "Mineração: como se diz “{translation}” em inglês?"
MINED_CUE_WITHOUT_TRANSLATION: Final = (
    "Mineração: repita a frase que você marcou como quase entendida no vídeo."
)

AudioLoader = Callable[[SpokenCard], Awaitable[bytes | None]]


# --------------------------------------------------------------------------- #
# Reports (plain data: the API layer projects them onto its response models)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class ExportItem:
    """One card mirrored to Anki."""

    card_id: uuid.UUID
    note_id: int
    created: bool
    audio: bool


@dataclass(frozen=True, slots=True)
class ExportFailure:
    """One card AnkiConnect refused; the batch keeps going."""

    card_id: uuid.UUID | None
    error: str


@dataclass(frozen=True, slots=True)
class ExportReport:
    """Outcome of an export call."""

    exported: int = 0
    failed: tuple[ExportFailure, ...] = ()
    items: tuple[ExportItem, ...] = ()
    pending_remaining: int = 0


@dataclass(frozen=True, slots=True)
class MiningReport:
    """Outcome of a mining import (from Anki or from an asbplayer payload)."""

    notes_scanned: int = 0
    cards_created: int = 0
    cards_skipped: int = 0
    words_created: int = 0
    words_skipped: int = 0
    created_card_ids: tuple[uuid.UUID, ...] = ()
    created_words: tuple[Word, ...] = ()


@dataclass(frozen=True, slots=True)
class ReviewReport:
    """Outcome of a review import."""

    cards_scanned: int = 0
    logs_imported: int = 0
    skipped_old: int = 0
    skipped_duplicate: int = 0
    skipped_unsupported: int = 0
    skipped_frozen: int = 0
    outcomes: tuple[ReviewOutcome, ...] = ()


@dataclass(frozen=True, slots=True)
class SyncReport:
    """The three legs of ``POST /api/ext/anki/sync``."""

    export: ExportReport
    mining: MiningReport
    reviews: ReviewReport


@dataclass(frozen=True, slots=True)
class AnkiStatus:
    """Health of the bridge: configuration, AnkiConnect and mirror counters."""

    enabled: bool
    reachable: bool
    base_url: str
    note_type: str
    deck: str
    mining_deck: str
    vocab_deck: str
    api_version: int | None = None
    deck_ready: bool = False
    model_ready: bool = False
    pending_export: int = 0
    exported: int = 0
    error: str | None = None


# --------------------------------------------------------------------------- #
# Audio seam (the T3.4 store; injectable so no test touches MinIO)
# --------------------------------------------------------------------------- #
_audio_store: TTSStore | None = None


def get_audio_store() -> TTSStore:
    """Process-wide object store of the reference clips (T3.4 layout)."""
    global _audio_store
    if _audio_store is None:
        _audio_store = build_store()
    return _audio_store


def set_audio_store(store: TTSStore | None) -> None:
    """Install an object store (tests, or a worker with an injected one)."""
    global _audio_store
    _audio_store = store


async def load_reference_audio(card: SpokenCard) -> bytes | None:
    """MP3 bytes of the card's reference reading (1.0x), or ``None``.

    The §3.9 object is the primary source.  The signed ``reference_audio_url`` is
    the fallback for a card whose clip was generated but whose object the store
    no longer serves; a missing clip is not an export failure — the note is
    created without audio and the learner can still read the back.
    """
    key = card_audio_key(str(card.id), TARGET_AUDIO_VARIANT, TARGET_AUDIO_SPEED)
    try:
        data = await get_audio_store().get(key)
        if data:
            return data
    except Exception as error:  # noqa: BLE001 - a missing clip must not fail the export
        logger.debug("reference clip %s is not readable: %s", key, error)
    url = (card.reference_audio_url or "").strip()
    if url.startswith(("http://", "https://")):
        try:
            async with httpx.AsyncClient(
                timeout=AUDIO_FETCH_TIMEOUT_S, follow_redirects=True
            ) as client:
                response = await client.get(url)
        except httpx.HTTPError as error:
            logger.warning("could not download the reference clip of card %s: %s", card.id, error)
            return None
        if response.status_code == 200 and response.content:
            return response.content
        logger.warning(
            "the reference clip of card %s answered HTTP %s",
            card.id,
            response.status_code,
        )
    return None


# --------------------------------------------------------------------------- #
# Client seam
# --------------------------------------------------------------------------- #
_client: AnkiConnectClient | None = None


def get_client(config: AnkiConfig | None = None) -> AnkiConnectClient:
    """Process-wide AnkiConnect client (one HTTP pool for the whole process)."""
    global _client
    if _client is None:
        from app.ext.integrations.anki.config import load_config

        _client = AnkiConnectClient(config or load_config())
    return _client


def set_client(client: AnkiConnectClient | None) -> None:
    """Install a client (tests, or a worker with an injected one)."""
    global _client
    _client = client


async def close_client() -> None:
    """Release the process-wide HTTP pool (shutdown hook, tests)."""
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def sentence_key(value: str) -> str:
    """Case/space-insensitive identity of a sentence (mining deduplication)."""
    return " ".join(str(value or "").casefold().split())


def mined_prompt_cue(sentence: asbplayer.MiningSentence) -> str:
    """Provisional Portuguese cue of a mined candidate (editable in T4.4).

    There is no LLM call in the bridge on purpose: a mined sentence has no
    evidence-based situation yet, so the cue states the task instead of inventing
    one.  When the note carries a translation, the cue asks for it in English.
    """
    translation = (sentence.translation or "").strip()
    if translation:
        return MINED_CUE_WITH_TRANSLATION.format(translation=translation[:200])
    return MINED_CUE_WITHOUT_TRANSLATION


def mined_tags(sentence: asbplayer.MiningSentence) -> list[str]:
    """Tags of a mined card: the marker plus the sanitised Anki note tags."""
    tags = ["mining"]
    for raw in sentence.tags:
        tag = notes.sanitise_tag(str(raw), limit=notes.MAX_CARD_TAG_LENGTH)
        if tag and tag not in tags:
            tags.append(tag)
    return tags[:MAX_MINED_TAGS]


def _mined_card(
    user_id: int,
    sentence: asbplayer.MiningSentence,
    *,
    anki_note_id: int | None,
    desired_retention: float,
) -> SpokenCard:
    """One ``spoken_cards`` candidate produced by the mining import."""
    return SpokenCard(
        user_id=user_id,
        source=MINED_SOURCE,
        prompt_cue=mined_prompt_cue(sentence),
        target_sentence=sentence.sentence,
        tags=mined_tags(sentence),
        status="proposed",
        anki_note_id=anki_note_id,
        desired_retention=desired_retention,
    )


async def _mined_card_key_sets(
    session: AsyncSession, user_id: int
) -> tuple[set[int], set[str]]:
    """Anki note ids and normalised sentences the learner already has."""
    statement = select(SpokenCard.anki_note_id, SpokenCard.target_sentence).where(
        SpokenCard.user_id == user_id
    )
    note_ids: set[int] = set()
    sentences: set[str] = set()
    for note_id, sentence in (await session.execute(statement)).all():
        if note_id is not None:
            note_ids.add(int(note_id))
        sentences.add(sentence_key(str(sentence)))
    return note_ids, sentences


async def _error_node_coordinates(
    session: AsyncSession, card: SpokenCard
) -> tuple[str | None, str | None]:
    """The ``(taxonomy, pattern_key)`` of the card's error node, when it has one."""
    if card.error_node_id is None:
        return None, None
    node = await session.get(ErrorNode, card.error_node_id)
    if node is None or node.user_id != card.user_id:
        return None, None
    return str(node.taxonomy), str(node.pattern_key)


async def _notes_for_query(client: AnkiConnectClient, query: str) -> list[AnkiNoteInfo]:
    """``findNotes`` + paginated ``notesInfo`` for one Anki query."""
    return await _fetch_notes(client, await client.find_notes(query))


async def count_pending(session: AsyncSession, user_id: int) -> int:
    """Active cards without ``anki_note_id`` — the export queue."""
    statement = (
        select(func.count())
        .select_from(SpokenCard)
        .where(
            SpokenCard.user_id == user_id,
            SpokenCard.status == EXPORTABLE_STATUS,
            SpokenCard.anki_note_id.is_(None),
        )
    )
    return int((await session.execute(statement)).scalar_one())


async def count_exported(session: AsyncSession, user_id: int) -> int:
    """Cards already present in Anki (``anki_note_id`` set)."""
    statement = (
        select(func.count())
        .select_from(SpokenCard)
        .where(SpokenCard.user_id == user_id, SpokenCard.anki_note_id.is_not(None))
    )
    return int((await session.execute(statement)).scalar_one())


# --------------------------------------------------------------------------- #
# Export
# --------------------------------------------------------------------------- #
async def ensure_mirror_setup(
    client: AnkiConnectClient, config: AnkiConfig
) -> tuple[bool, bool]:
    """Create the configured deck and note type when Anki does not have them.

    Returns ``(deck_created, model_created)``.  Both calls are idempotent from
    the caller's point of view: the names are checked first, so an existing
    collection is never touched.
    """
    deck_created = False
    if config.deck not in await client.deck_names():
        await client.create_deck(config.deck)
        deck_created = True
        logger.info("created the Anki deck %r", config.deck)
    model_created = False
    if config.note_type not in await client.model_names():
        await client.create_model(
            model_name=config.note_type,
            in_order_fields=notes.NOTE_TYPE_FIELDS,
            css=notes.NOTE_TYPE_CSS,
            card_templates=notes.NOTE_TYPE_TEMPLATES,
        )
        model_created = True
        logger.info("created the Anki note type %r", config.note_type)
    return deck_created, model_created


async def _mirror_one(
    session: AsyncSession,
    client: AnkiConnectClient,
    config: AnkiConfig,
    card: SpokenCard,
    *,
    audio_loader: AudioLoader,
) -> ExportItem:
    """Mirror one card, idempotently keyed on ``ep.spoken_cards.anki_note_id``."""
    if card.anki_note_id is not None:
        existing = await client.notes_info([int(card.anki_note_id)])
        if existing:
            return ExportItem(
                card_id=card.id, note_id=int(card.anki_note_id), created=False, audio=False
            )
        logger.info(
            "note %s of card %s disappeared from Anki; recreating it",
            card.anki_note_id,
            card.id,
        )

    audio = await audio_loader(card)
    audio_filename: str | None = None
    if audio:
        filename = f"ep_spoken_{card.id.hex}.mp3"
        stored = await client.store_media_file(filename, audio)
        if stored is None:
            raise AnkiActionError(
                f"AnkiConnect did not store the media file {filename!r} of card {card.id}"
            )
        audio_filename = stored

    taxonomy, pattern_key = await _error_node_coordinates(session, card)
    payload = notes.note_payload(
        card,
        deck=config.deck,
        model_name=config.note_type,
        audio_filename=audio_filename,
        taxonomy=taxonomy,
        pattern_key=pattern_key,
    )
    note_id = await client.add_note(payload)
    created = True
    if note_id is None:
        # AnkiConnect refuses a duplicate: adopt the note our tag points at, so a
        # retry after a failed transaction is still idempotent.
        found = await client.find_notes(f'tag:"{notes.card_tag(card.id)}"')
        if not found:
            raise AnkiActionError(
                f"AnkiConnect refused the note of card {card.id} without reporting a "
                "duplicate; check the deck and note type of the mirror"
            )
        note_id = int(found[0])
        created = False
    card.anki_note_id = int(note_id)
    await session.flush()
    return ExportItem(
        card_id=card.id,
        note_id=int(note_id),
        created=created,
        audio=audio_filename is not None,
    )


async def export_card(
    session: AsyncSession,
    client: AnkiConnectClient,
    config: AnkiConfig,
    user_id: int,
    card_id: uuid.UUID | str,
    *,
    audio_loader: AudioLoader | None = None,
) -> ExportItem:
    """Mirror one ``active`` card (``POST /anki/export/{card_id}``)."""
    config.require_enabled()
    card = await srs_service.get_card(session, card_id)
    if card is None or card.user_id != user_id:
        raise AnkiCardNotFoundError(f"spoken card {card_id} not found")
    if card.status != EXPORTABLE_STATUS:
        raise AnkiCardNotExportableError(
            f"spoken card {card.id} is {card.status}; only an active card is mirrored"
        )
    await client.ensure_supported()
    await ensure_mirror_setup(client, config)
    return await _mirror_one(
        session, client, config, card, audio_loader=audio_loader or load_reference_audio
    )


async def export_pending(
    session: AsyncSession,
    client: AnkiConnectClient,
    config: AnkiConfig,
    user_id: int,
    *,
    limit: int = DEFAULT_EXPORT_LIMIT,
    audio_loader: AudioLoader | None = None,
) -> ExportReport:
    """Mirror every active card that has no ``anki_note_id`` yet."""
    config.require_enabled()
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError(f"limit must be a positive integer, got {limit!r}")
    await client.ensure_supported()
    await ensure_mirror_setup(client, config)
    statement = (
        select(SpokenCard)
        .where(
            SpokenCard.user_id == user_id,
            SpokenCard.status == EXPORTABLE_STATUS,
            SpokenCard.anki_note_id.is_(None),
        )
        .order_by(SpokenCard.created_at.asc(), SpokenCard.id.asc())
        .limit(limit)
    )
    rows = list((await session.execute(statement)).scalars().all())
    loader = audio_loader or load_reference_audio
    items: list[ExportItem] = []
    failures: list[ExportFailure] = []
    for card in rows:
        try:
            items.append(
                await _mirror_one(session, client, config, card, audio_loader=loader)
            )
        except (AnkiConnectionError, AnkiProtocolError):
            raise
        except AnkiError as error:
            logger.warning("card %s was not mirrored: %s", card.id, error)
            failures.append(ExportFailure(card_id=card.id, error=str(error)))
    pending = await count_pending(session, user_id)
    logger.info(
        "anki export: %d mirrored, %d failed, %d still pending",
        len(items),
        len(failures),
        pending,
    )
    return ExportReport(
        exported=len(items),
        failed=tuple(failures),
        items=tuple(items),
        pending_remaining=pending,
    )


# --------------------------------------------------------------------------- #
# Mining import
# --------------------------------------------------------------------------- #
async def import_mining(
    session: AsyncSession,
    client: AnkiConnectClient,
    config: AnkiConfig,
    user_id: int,
    *,
    sentences: bool = True,
    words: bool = True,
) -> MiningReport:
    """Import the configured mining and vocabulary decks (ROADMAP §7 T7.3)."""
    config.require_enabled()
    await client.ensure_supported()
    known_notes, known_sentences = await _mined_card_key_sets(session, user_id)
    desired_retention = load_srs_config().desired_retention
    scanned = created_cards = skipped_cards = 0
    created_words = skipped_words = 0
    card_ids: list[uuid.UUID] = []
    new_words: list[Word] = []

    if sentences and config.mining_deck:
        deck_notes = await _notes_for_query(client, notes.deck_query(config.mining_deck))
        scanned += len(deck_notes)
        for note in deck_notes:
            if notes.is_mirror_note(note.tags, note.fields):
                skipped_cards += 1
                continue
            mined = asbplayer.sentence_from_note(note)
            if mined is None:
                skipped_cards += 1
                continue
            key = sentence_key(mined.sentence)
            if (mined.note_id is not None and mined.note_id in known_notes) or (
                key in known_sentences
            ):
                skipped_cards += 1
                continue
            card = _mined_card(
                user_id,
                mined,
                anki_note_id=mined.note_id,
                desired_retention=desired_retention,
            )
            session.add(card)
            await session.flush()
            card_ids.append(card.id)
            if mined.note_id is not None:
                known_notes.add(int(mined.note_id))
            known_sentences.add(key)
            created_cards += 1

    if words and config.vocab_deck:
        deck_notes = await _notes_for_query(client, notes.deck_query(config.vocab_deck))
        scanned += len(deck_notes)
        for note in deck_notes:
            if notes.is_mirror_note(note.tags, note.fields):
                skipped_words += 1
                continue
            mined_word = asbplayer.word_from_note(note)
            if mined_word is None:
                skipped_words += 1
                continue
            try:
                created = await bank.create_word(
                    session,
                    user_id,
                    mined_word.term,
                    source=MINED_SOURCE,
                    source_ref=f"anki:{note.note_id}",
                    publish=False,
                )
            except bank.InvalidWordError as error:
                logger.debug("mined word %r skipped: %s", mined_word.term, error)
                skipped_words += 1
                continue
            if created.created:
                new_words.append(created.word)
                created_words += 1
            else:
                skipped_words += 1

    logger.info(
        "anki mining: %d cards, %d words (%d cards and %d words skipped)",
        created_cards,
        created_words,
        skipped_cards,
        skipped_words,
    )
    return MiningReport(
        notes_scanned=scanned,
        cards_created=created_cards,
        cards_skipped=skipped_cards,
        words_created=created_words,
        words_skipped=skipped_words,
        created_card_ids=tuple(card_ids),
        created_words=tuple(new_words),
    )


async def import_payload(
    session: AsyncSession,
    config: AnkiConfig,
    user_id: int,
    payload: str,
    *,
    fmt: str = "auto",
) -> MiningReport:
    """Import a portable asbplayer JSON/TSV payload without touching Anki."""
    config.require_enabled()
    mined_sentences = asbplayer.parse_mining_payload(payload, fmt=fmt)
    _, known_sentences = await _mined_card_key_sets(session, user_id)
    desired_retention = load_srs_config().desired_retention
    created_cards = 0
    created_words = 0
    skipped_cards = 0
    skipped_words = 0
    card_ids: list[uuid.UUID] = []
    new_words: list[Word] = []
    for mined in mined_sentences:
        key = sentence_key(mined.sentence)
        if key in known_sentences:
            skipped_cards += 1
        else:
            card = _mined_card(
                user_id, mined, anki_note_id=None, desired_retention=desired_retention
            )
            session.add(card)
            await session.flush()
            card_ids.append(card.id)
            known_sentences.add(key)
            created_cards += 1
        word = (mined.word or "").strip()
        if not word:
            continue
        try:
            created = await bank.create_word(
                session,
                user_id,
                word,
                source=MINED_SOURCE,
                source_ref="asbplayer",
                publish=False,
            )
        except bank.InvalidWordError:
            skipped_words += 1
            continue
        if created.created:
            new_words.append(created.word)
            created_words += 1
        else:
            skipped_words += 1
    logger.info(
        "asbplayer payload: %d cards and %d words imported",
        created_cards,
        created_words,
    )
    return MiningReport(
        notes_scanned=len(mined_sentences),
        cards_created=created_cards,
        cards_skipped=skipped_cards,
        words_created=created_words,
        words_skipped=skipped_words,
        created_card_ids=tuple(card_ids),
        created_words=tuple(new_words),
    )


# --------------------------------------------------------------------------- #
# Review import
# --------------------------------------------------------------------------- #
async def _last_review_instants(
    session: AsyncSession, user_id: int, card_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, datetime]:
    """Newest logged review instant of each card (any mode, any preset owner)."""
    if not card_ids:
        return {}
    statement = (
        select(SpokenReviewLog.card_id, func.max(SpokenReviewLog.review_datetime_utc))
        .where(
            SpokenReviewLog.user_id == user_id,
            SpokenReviewLog.card_id.in_(list(card_ids)),
        )
        .group_by(SpokenReviewLog.card_id)
    )
    instants: dict[uuid.UUID, datetime] = {}
    for card_id, instant in (await session.execute(statement)).all():
        if instant is not None:
            instants[card_id] = as_utc(instant)
    return instants


def _review_provenance(record: AnkiReviewRecord, anki_card_id: int) -> dict[str, object]:
    """The JSON written to ``semantic_json`` so an imported log is auditable."""
    return {
        "source": "anki",
        "anki_review_id": record.review_id,
        "anki_card_id": anki_card_id,
        "type": record.type,
        "interval": record.interval,
        "last_interval": record.last_interval,
        "time_ms": record.time_ms,
    }


async def import_reviews(
    session: AsyncSession,
    client: AnkiConnectClient,
    config: AnkiConfig,
    user_id: int,
) -> ReviewReport:
    """Bring the reviews made in Anki back as ``anki_mobile`` logs (ADR-005)."""
    config.require_enabled()
    if not config.import_reviews:
        return ReviewReport()
    await client.ensure_supported()
    statement = (
        select(SpokenCard)
        .where(
            SpokenCard.user_id == user_id,
            SpokenCard.anki_note_id.is_not(None),
            SpokenCard.source != MINED_SOURCE,
        )
        .order_by(SpokenCard.created_at.asc(), SpokenCard.id.asc())
    )
    cards = list((await session.execute(statement)).scalars().all())
    if not cards:
        return ReviewReport()
    mirror_note_ids = [
        int(card.anki_note_id) for card in cards if card.anki_note_id is not None
    ]
    infos = await _fetch_notes(client, mirror_note_ids)
    note_cards: dict[int, tuple[int, ...]] = {info.note_id: info.card_ids for info in infos}
    anki_card_ids = [card_id for ids in note_cards.values() for card_id in ids]
    reviews = (
        await client.get_reviews_of_cards(anki_card_ids) if anki_card_ids else {}
    )
    last = await _last_review_instants(session, user_id, [card.id for card in cards])

    imported = skipped_old = skipped_duplicate = 0
    skipped_unsupported = skipped_frozen = 0
    outcomes: list[ReviewOutcome] = []
    for card in cards:
        mirror_note_id = card.anki_note_id
        if mirror_note_id is None:  # pragma: no cover - excluded by the query
            continue
        if card.status in FROZEN_STATUSES:
            skipped_frozen += 1
            continue
        candidates: list[tuple[int, AnkiReviewRecord]] = []
        seen: set[int] = set()
        for anki_card_id in note_cards.get(int(mirror_note_id), ()):
            for record in reviews.get(str(anki_card_id), ()):
                if not record.is_importable:
                    skipped_unsupported += 1
                    continue
                if record.review_id in seen:
                    skipped_duplicate += 1
                    continue
                seen.add(record.review_id)
                candidates.append((anki_card_id, record))
        candidates.sort(key=lambda item: item[1].review_id)  # chronologic fold
        threshold = last.get(card.id)
        for anki_card_id, record in candidates:
            instant = record.instant
            if threshold is not None and instant <= threshold:
                skipped_old += 1
                continue
            try:
                outcome = await queue_review(
                    session,
                    card.id,
                    int(record.ease),
                    ANKI_MODE,
                    user_id=user_id,
                    semantic_json=_review_provenance(record, anki_card_id),
                    now=instant,
                    commit=False,
                )
            except CardNotReviewableError:
                skipped_frozen += 1
                continue
            outcomes.append(outcome)
            imported += 1
            threshold = instant

    logger.info(
        "anki reviews: %d imported, %d old, %d unsupported, %d frozen, %d duplicate",
        imported,
        skipped_old,
        skipped_unsupported,
        skipped_frozen,
        skipped_duplicate,
    )
    return ReviewReport(
        cards_scanned=len(cards),
        logs_imported=imported,
        skipped_old=skipped_old,
        skipped_duplicate=skipped_duplicate,
        skipped_unsupported=skipped_unsupported,
        skipped_frozen=skipped_frozen,
        outcomes=tuple(outcomes),
    )


async def _fetch_notes(
    client: AnkiConnectClient, note_ids: Sequence[int]
) -> list[AnkiNoteInfo]:
    """``notesInfo`` in chunks (AnkiConnect keeps one request small enough)."""
    found: list[AnkiNoteInfo] = []
    for start in range(0, len(note_ids), NOTE_INFO_CHUNK):
        found.extend(await client.notes_info(note_ids[start : start + NOTE_INFO_CHUNK]))
    return found


# --------------------------------------------------------------------------- #
# Health and sync
# --------------------------------------------------------------------------- #
async def status(
    session: AsyncSession,
    client: AnkiConnectClient,
    config: AnkiConfig,
    user_id: int,
) -> AnkiStatus:
    """Health of the bridge (``GET /anki/status``): never raises for Anki faults."""
    counters = await _counters(session, user_id)
    common: dict[str, Any] = {
        "enabled": config.enabled,
        "base_url": config.base_url,
        "note_type": config.note_type,
        "deck": config.deck,
        "mining_deck": config.mining_deck,
        "vocab_deck": config.vocab_deck,
        **counters,
    }
    if not config.enabled:
        return AnkiStatus(
            reachable=False,
            error=(
                "the Anki bridge is disabled: set EP_ANKI_ENABLED=true (or the "
                "config/flags.yaml['anki'].enabled flag)"
            ),
            **common,
        )
    try:
        api_version = await client.version()
        decks = await client.deck_names()
        models = await client.model_names()
    except AnkiError as error:
        return AnkiStatus(reachable=False, error=str(error), **common)
    if api_version < MIN_API_VERSION:
        return AnkiStatus(
            reachable=True,
            api_version=api_version,
            deck_ready=config.deck in decks,
            model_ready=config.note_type in models,
            error=(
                f"AnkiConnect API v{api_version} is older than v{MIN_API_VERSION}: update "
                "the add-on (Tools → Add-ons → AnkiConnect → Check for updates) or use the "
                "headless anki-connect-server"
            ),
            **common,
        )
    return AnkiStatus(
        reachable=True,
        api_version=api_version,
        deck_ready=config.deck in decks,
        model_ready=config.note_type in models,
        **common,
    )


async def _counters(session: AsyncSession, user_id: int) -> dict[str, int]:
    return {
        "pending_export": await count_pending(session, user_id),
        "exported": await count_exported(session, user_id),
    }


async def sync(
    session: AsyncSession,
    client: AnkiConnectClient,
    config: AnkiConfig,
    user_id: int,
    *,
    export: bool = True,
    mining: bool = True,
    words: bool = True,
    reviews: bool = True,
    limit: int = DEFAULT_EXPORT_LIMIT,
    audio_loader: AudioLoader | None = None,
) -> SyncReport:
    """The whole bidirectional sync (``POST /api/ext/anki/sync``, ROADMAP §3.7)."""
    config.require_enabled()
    export_report = (
        await export_pending(
            session, client, config, user_id, limit=limit, audio_loader=audio_loader
        )
        if export
        else ExportReport()
    )
    mining_report = (
        await import_mining(session, client, config, user_id, words=words)
        if mining
        else MiningReport()
    )
    review_report = (
        await import_reviews(session, client, config, user_id) if reviews else ReviewReport()
    )
    return SyncReport(export=export_report, mining=mining_report, reviews=review_report)


# --------------------------------------------------------------------------- #
# Events (published after the transaction commits)
# --------------------------------------------------------------------------- #
async def publish_mining(report: MiningReport) -> None:
    """Publish ``word.created`` and ``card.created`` for a committed import."""
    from app.ext.events.bus import get_bus

    for word in report.created_words:
        await bank.publish_word_created(word)
    bus = get_bus()
    for card_id in report.created_card_ids:
        try:
            await bus.publish("card.created", str(card_id), {"card_id": str(card_id)})
        except Exception:  # noqa: BLE001 - the rows are committed; the bus is best effort
            logger.warning("could not publish card.created for %s", card_id, exc_info=True)


async def publish_reviews(report: ReviewReport) -> None:
    """Publish ``review.logged`` for every review the import appended."""
    for outcome in report.outcomes:
        await publish_review_logged(outcome)


__all__ = [
    "ANKI_MODE",
    "AUDIO_FETCH_TIMEOUT_S",
    "DEFAULT_EXPORT_LIMIT",
    "EXPORTABLE_STATUS",
    "MINED_CUE_WITH_TRANSLATION",
    "MINED_CUE_WITHOUT_TRANSLATION",
    "MINED_SOURCE",
    "AnkiStatus",
    "AudioLoader",
    "ExportFailure",
    "ExportItem",
    "ExportReport",
    "MiningReport",
    "ReviewReport",
    "SyncReport",
    "close_client",
    "count_exported",
    "count_pending",
    "ensure_mirror_setup",
    "export_card",
    "export_pending",
    "get_audio_store",
    "get_client",
    "import_mining",
    "import_payload",
    "import_reviews",
    "load_reference_audio",
    "mined_prompt_cue",
    "mined_tags",
    "publish_mining",
    "publish_reviews",
    "sentence_key",
    "set_audio_store",
    "set_client",
    "status",
    "sync",
]

"""``/api/ext/anki`` — bidirectional Anki bridge (ROADMAP §3.7, §7 T7.3).

The routes stay thin: every rule (idempotent export, mining dedup, review
provenance and the single FSRS write path) lives in
:mod:`app.ext.integrations.anki.service`, which is unit-tested without HTTP.
This module only parses the bodies, opens one transaction, projects the service
reports onto typed responses and maps the typed errors of the bridge onto HTTP
statuses — the "erros acionáveis" contract of §6.3.

Authentication is the upstream JWT through :func:`app.ext.api.deps.current_user`
(the T3.3 seam; until it lands the dependency answers ``501``, which is why the
acceptance tests drive the routes with ``dependency_overrides``).

Routes:

* ``GET /anki/status`` — configuration, AnkiConnect health and mirror counters;
* ``POST /anki/export`` — mirror the pending active cards (``anki_note_id`` null);
* ``POST /anki/export/{card_id}`` — mirror one card (idempotent);
* ``POST /anki/import/mining`` — import the mining/vocabulary decks, or a
  portable asbplayer JSON/TSV payload;
* ``POST /anki/import/reviews`` — bring the Anki reviews back as ``anki_mobile``;
* ``POST /anki/sync`` — the three legs in one transaction.

Events (``word.created``, ``card.created``, ``review.logged``) are published
**after** the transaction commits, so a consumer never sees a row that a later
failure rolled back.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict
from typing import Annotated, Final, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from app.ext.api.deps import CurrentUser, current_user
from app.ext.db.session import session_scope
from app.ext.integrations.anki import service
from app.ext.integrations.anki.config import load_config
from app.ext.integrations.anki.errors import (
    AnkiActionError,
    AnkiCardNotExportableError,
    AnkiCardNotFoundError,
    AnkiConfigError,
    AnkiConnectionError,
    AnkiDisabledError,
    AnkiError,
    AnkiProtocolError,
    MiningPayloadError,
)
from app.ext.integrations.anki.service import DEFAULT_EXPORT_LIMIT

router = APIRouter(tags=["ext:anki"])

#: ``422`` — the constant was renamed in current Starlette; the literal is what
#: ``backend/constraints.txt`` pins (same seam as ``api/words.py``).
HTTP_422_UNPROCESSABLE: Final = int(getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422))


# --------------------------------------------------------------------------- #
# Bodies
# --------------------------------------------------------------------------- #
class ExportRequest(BaseModel):
    """Body of ``POST /anki/export`` (all optional: the defaults are the API)."""

    model_config = ConfigDict(extra="forbid")

    limit: int = Field(default=DEFAULT_EXPORT_LIMIT, ge=1, le=200)


class MiningRequest(BaseModel):
    """Body of ``POST /anki/import/mining``.

    With ``payload`` the portable asbplayer JSON/TSV is imported without touching
    Anki; without it the configured mining and vocabulary decks are read.
    """

    model_config = ConfigDict(extra="forbid")

    sentences: bool = True
    words: bool = True
    payload: str | None = Field(default=None, max_length=2_000_000)
    format: Literal["auto", "json", "tsv"] = "auto"


class SyncRequest(BaseModel):
    """Body of ``POST /anki/sync``: which legs run, and the export page size."""

    model_config = ConfigDict(extra="forbid")

    export: bool = True
    mining: bool = True
    words: bool = True
    reviews: bool = True
    limit: int = Field(default=DEFAULT_EXPORT_LIMIT, ge=1, le=200)


# --------------------------------------------------------------------------- #
# Responses
# --------------------------------------------------------------------------- #
class AnkiStatusOut(BaseModel):
    """``GET /anki/status``: configuration, health and mirror counters."""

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


class ExportItemOut(BaseModel):
    """One mirrored card: the note id persisted in ``ep.spoken_cards``."""

    card_id: uuid.UUID
    note_id: int
    created: bool
    audio: bool


class ExportFailureOut(BaseModel):
    """One card AnkiConnect refused; the batch kept going."""

    card_id: uuid.UUID | None = None
    error: str


class ExportOut(BaseModel):
    """``POST /anki/export`` and the ``export`` leg of ``POST /anki/sync``."""

    exported: int
    failed: list[ExportFailureOut] = Field(default_factory=list)
    items: list[ExportItemOut] = Field(default_factory=list)
    pending_remaining: int = 0


class MiningOut(BaseModel):
    """``POST /anki/import/mining``: what entered the cards and the word bank."""

    notes_scanned: int = 0
    cards_created: int = 0
    cards_skipped: int = 0
    words_created: int = 0
    words_skipped: int = 0


class ReviewsOut(BaseModel):
    """``POST /anki/import/reviews``: imported, and why the rest was skipped."""

    cards_scanned: int = 0
    logs_imported: int = 0
    skipped_old: int = 0
    skipped_duplicate: int = 0
    skipped_unsupported: int = 0
    skipped_frozen: int = 0


class SyncOut(BaseModel):
    """``POST /anki/sync``: the three legs in one answer."""

    export: ExportOut
    mining: MiningOut
    reviews: ReviewsOut


# --------------------------------------------------------------------------- #
# Projection helpers
# --------------------------------------------------------------------------- #
def status_out(report: service.AnkiStatus) -> AnkiStatusOut:
    """Project the status dataclass onto the wire model."""
    return AnkiStatusOut(**asdict(report))


def export_out(report: service.ExportReport) -> ExportOut:
    """Project an export report onto the wire model."""
    return ExportOut(
        exported=report.exported,
        failed=[
            ExportFailureOut(card_id=failure.card_id, error=failure.error)
            for failure in report.failed
        ],
        items=[
            ExportItemOut(
                card_id=item.card_id,
                note_id=item.note_id,
                created=item.created,
                audio=item.audio,
            )
            for item in report.items
        ],
        pending_remaining=report.pending_remaining,
    )


def mining_out(report: service.MiningReport) -> MiningOut:
    """Project a mining report onto the wire model."""
    return MiningOut(
        notes_scanned=report.notes_scanned,
        cards_created=report.cards_created,
        cards_skipped=report.cards_skipped,
        words_created=report.words_created,
        words_skipped=report.words_skipped,
    )


def reviews_out(report: service.ReviewReport) -> ReviewsOut:
    """Project a review-import report onto the wire model."""
    return ReviewsOut(
        cards_scanned=report.cards_scanned,
        logs_imported=report.logs_imported,
        skipped_old=report.skipped_old,
        skipped_duplicate=report.skipped_duplicate,
        skipped_unsupported=report.skipped_unsupported,
        skipped_frozen=report.skipped_frozen,
    )


def http_error(error: Exception) -> HTTPException:
    """Map the typed bridge errors onto the HTTP contract.

    ``503`` = Anki is not there (connection, disabled bridge); ``502`` = it
    answered but refused or broke the protocol; ``404``/``409`` = our domain;
    ``422`` = the payload cannot be parsed; ``500`` = the bridge is misconfigured.
    """
    if isinstance(error, (AnkiDisabledError, AnkiConnectionError)):
        return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(error))
    if isinstance(error, (AnkiProtocolError, AnkiActionError)):
        return HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(error))
    if isinstance(error, AnkiCardNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(error))
    if isinstance(error, AnkiCardNotExportableError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(error))
    if isinstance(error, MiningPayloadError):
        return HTTPException(status_code=HTTP_422_UNPROCESSABLE, detail=str(error))
    if isinstance(error, AnkiConfigError):
        return HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(error)
        )
    raise error


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
@router.get("/anki/status", response_model=AnkiStatusOut)
async def get_status(
    user: Annotated[CurrentUser, Depends(current_user)],
) -> AnkiStatusOut:
    """Configuration, AnkiConnect health and mirror counters (§3.7 T7.3)."""
    try:
        config = load_config()
        async with session_scope() as session:
            report = await service.status(
                session, service.get_client(config), config, user.id
            )
    except AnkiConfigError as error:
        raise http_error(error) from error
    return status_out(report)


@router.post("/anki/export", response_model=ExportOut)
async def export_pending(
    user: Annotated[CurrentUser, Depends(current_user)],
    body: ExportRequest | None = None,
) -> ExportOut:
    """Mirror every active card that has no ``anki_note_id`` yet."""
    request = body or ExportRequest()
    try:
        config = load_config()
        async with session_scope() as session:
            report = await service.export_pending(
                session,
                service.get_client(config),
                config,
                user.id,
                limit=request.limit,
            )
    except AnkiError as error:
        raise http_error(error) from error
    return export_out(report)


@router.post("/anki/export/{card_id}", response_model=ExportItemOut)
async def export_card(
    card_id: uuid.UUID,
    user: Annotated[CurrentUser, Depends(current_user)],
) -> ExportItemOut:
    """Mirror one card (idempotent: an already-mirrored card is not added twice)."""
    try:
        config = load_config()
        async with session_scope() as session:
            item = await service.export_card(
                session, service.get_client(config), config, user.id, card_id
            )
    except AnkiError as error:
        raise http_error(error) from error
    return ExportItemOut(
        card_id=item.card_id, note_id=item.note_id, created=item.created, audio=item.audio
    )


@router.post("/anki/import/mining", response_model=MiningOut)
async def import_mining(
    user: Annotated[CurrentUser, Depends(current_user)],
    body: MiningRequest | None = None,
) -> MiningOut:
    """Import mined sentences/words from Anki, or a portable asbplayer payload."""
    request = body or MiningRequest()
    try:
        config = load_config()
        async with session_scope() as session:
            if request.payload:
                report = await service.import_payload(
                    session, config, user.id, request.payload, fmt=request.format
                )
            else:
                report = await service.import_mining(
                    session,
                    service.get_client(config),
                    config,
                    user.id,
                    sentences=request.sentences,
                    words=request.words,
                )
    except AnkiError as error:
        raise http_error(error) from error
    await service.publish_mining(report)
    return mining_out(report)


@router.post("/anki/import/reviews", response_model=ReviewsOut)
async def import_reviews(
    user: Annotated[CurrentUser, Depends(current_user)],
) -> ReviewsOut:
    """Bring the reviews made in Anki back as ``anki_mobile`` logs (ADR-005)."""
    try:
        config = load_config()
        async with session_scope() as session:
            report = await service.import_reviews(
                session, service.get_client(config), config, user.id
            )
    except AnkiError as error:
        raise http_error(error) from error
    await service.publish_reviews(report)
    return reviews_out(report)


@router.post("/anki/sync", response_model=SyncOut)
async def sync(
    user: Annotated[CurrentUser, Depends(current_user)],
    body: SyncRequest | None = None,
) -> SyncOut:
    """Run the three legs of the bridge in one transaction (ROADMAP §3.7)."""
    request = body or SyncRequest()
    try:
        config = load_config()
        async with session_scope() as session:
            report = await service.sync(
                session,
                service.get_client(config),
                config,
                user.id,
                export=request.export,
                mining=request.mining,
                words=request.words,
                reviews=request.reviews,
                limit=request.limit,
            )
    except AnkiError as error:
        raise http_error(error) from error
    await service.publish_mining(report.mining)
    await service.publish_reviews(report.reviews)
    return SyncOut(
        export=export_out(report.export),
        mining=mining_out(report.mining),
        reviews=reviews_out(report.reviews),
    )


__all__ = ["router"]

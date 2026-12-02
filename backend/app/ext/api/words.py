"""``/api/ext/words`` — vocabulary bank CRUD (ROADMAP §3.7, §7 T3.6).

The routes stay thin: normalisation, the status machine, the idempotent insert and
the ``word.created`` event live in :mod:`app.ext.words.bank`, which is unit-tested
without HTTP. Authentication is the upstream JWT through
:func:`app.ext.api.deps.current_user`; a missing or invalid bearer token answers
``401`` (T3.3/issue #16), which is why the acceptance tests exercise the layer.

Endpoints (ROADMAP §3.7):

* ``POST /words`` — register a word or accept a suggestion (idempotent);
* ``GET /words`` — the learner's bank, filtered and paginated;
* ``PATCH /words/{id}`` — edit, suspend or archive a word.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Final, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field

from app.ext.api.deps import CurrentUser, current_user
from app.ext.db.models import Word
from app.ext.db.session import session_scope
from app.ext.words import bank

router = APIRouter(tags=["ext:words"])

#: ``422`` — ``status.HTTP_422_UNPROCESSABLE_CONTENT`` in current Starlette, the
#: literal in the version pinned by ``backend/constraints.txt`` (the constant was
#: renamed, and the old name warns).
HTTP_422_UNPROCESSABLE: Final = int(getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422))

Source = Literal["manual", "insight", "mining", "import"]
Status = Literal["enriching", "needs_review", "ready", "suspended", "archived", "error"]


class WordCreate(BaseModel):
    """Body of ``POST /words``."""

    model_config = ConfigDict(extra="forbid")

    term: str = Field(min_length=1, max_length=bank.MAX_TERM_LENGTH)
    pos: str | None = Field(default=None, max_length=40)
    translation_main: str | None = Field(default=None, max_length=200)
    source: Source = "manual"
    source_ref: str | None = Field(default=None, max_length=200)


class WordPatch(BaseModel):
    """Body of ``PATCH /words/{id}``: only the fields sent are changed."""

    model_config = ConfigDict(extra="forbid")

    term: str | None = Field(default=None, min_length=1, max_length=bank.MAX_TERM_LENGTH)
    pos: str | None = Field(default=None, max_length=40)
    translation_main: str | None = Field(default=None, max_length=200)
    translations_accepted: list[str] | None = Field(default=None, max_length=6)
    example_en: str | None = Field(default=None, max_length=220)
    example_pt: str | None = Field(default=None, max_length=240)
    false_friend_note: str | None = Field(default=None, max_length=240)
    status: Status | None = None


class WordOut(BaseModel):
    """One row of ``ep.words`` as the frontend sees it."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    term: str
    term_norm: str
    pos: str | None = None
    ipa: str | None = None
    translation_main: str | None = None
    translations_accepted: list[str] = Field(default_factory=list)
    homophones: list[str] = Field(default_factory=list)
    example_en: str | None = None
    example_pt: str | None = None
    false_friend_note: str | None = None
    status: str
    source: str
    created_at: datetime | None = None
    due_at: datetime | None = None

    @classmethod
    def from_word(cls, word: Word) -> WordOut:
        """Build the response from an ORM row (kept explicit on purpose)."""
        return cls(
            id=word.id,
            term=word.term,
            term_norm=word.term_norm,
            pos=word.pos,
            ipa=word.ipa,
            translation_main=word.translation_main,
            translations_accepted=list(word.translations_accepted or []),
            homophones=list(word.homophones or []),
            example_en=word.example_en,
            example_pt=word.example_pt,
            false_friend_note=word.false_friend_note,
            status=word.status,
            source=word.source,
            created_at=word.created_at,
            due_at=word.due_at,
        )


class WordCreatedOut(BaseModel):
    """``POST /words`` answer: the row plus whether it was really new."""

    word: WordOut
    created: bool


class WordListOut(BaseModel):
    """``GET /words`` answer."""

    items: list[WordOut]
    count: int
    limit: int
    offset: int


def _not_found(word_id: uuid.UUID) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND, detail=f"word {word_id} not found"
    )


@router.post("/words", response_model=WordCreatedOut, status_code=status.HTTP_201_CREATED)
async def create_word(
    body: WordCreate,
    user: Annotated[CurrentUser, Depends(current_user)],
) -> WordCreatedOut:
    """Register a word in the learner's bank, or accept a suggestion.

    Idempotent: the same normalised term returns the existing row with
    ``created: false``. A new word starts ``enriching`` and publishes
    ``word.created`` after the transaction commits.
    """
    try:
        async with session_scope() as session:
            created = await bank.create_word(
                session,
                user.id,
                body.term,
                pos=body.pos,
                translation_main=body.translation_main,
                source=body.source,
                source_ref=body.source_ref,
                publish=False,
            )
    except bank.InvalidWordError as error:
        raise HTTPException(
            status_code=HTTP_422_UNPROCESSABLE, detail=str(error)
        ) from error
    if created.created:
        await bank.publish_word_created(created.word)
    return WordCreatedOut(word=WordOut.from_word(created.word), created=created.created)


@router.get("/words", response_model=WordListOut)
async def list_words(
    user: Annotated[CurrentUser, Depends(current_user)],
    status_filter: Annotated[Status | None, Query(alias="status")] = None,
    query: Annotated[str | None, Query(max_length=80)] = None,
    include_archived: bool = False,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> WordListOut:
    """The learner's bank, newest first (``GET /words``)."""
    try:
        async with session_scope() as session:
            words = await bank.list_words(
                session,
                user.id,
                status=status_filter,
                query=query,
                include_archived=include_archived,
                limit=limit,
                offset=offset,
            )
    except bank.InvalidWordError as error:
        raise HTTPException(
            status_code=HTTP_422_UNPROCESSABLE, detail=str(error)
        ) from error
    items = [WordOut.from_word(word) for word in words]
    return WordListOut(items=items, count=len(items), limit=limit, offset=offset)


@router.patch("/words/{word_id}", response_model=WordOut)
async def patch_word(
    word_id: uuid.UUID,
    body: WordPatch,
    user: Annotated[CurrentUser, Depends(current_user)],
) -> WordOut:
    """Edit, suspend or archive one word (``PATCH /words/{id}``).

    Changing ``term`` moves the word back to ``enriching``: its IPA, translations
    and distractors described the old spelling.
    """
    try:
        async with session_scope() as session:
            word = await bank.update_word(
                session,
                word_id,
                user_id=user.id,
                term=body.term,
                pos=body.pos,
                translation_main=body.translation_main,
                translations_accepted=body.translations_accepted,
                example_en=body.example_en,
                example_pt=body.example_pt,
                false_friend_note=body.false_friend_note,
                status=body.status,
            )
    except bank.WordNotFoundError as error:
        raise _not_found(word_id) from error
    except bank.InvalidTransitionError as error:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(error)) from error
    except bank.InvalidWordError as error:
        raise HTTPException(
            status_code=HTTP_422_UNPROCESSABLE, detail=str(error)
        ) from error
    return WordOut.from_word(word)


__all__ = ["router"]

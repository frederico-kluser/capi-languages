"""``/api/ext/human-sessions`` — human conversations in the loop (ROADMAP §3.7, T7.5).

One canonical route creates a human session and one status route feeds the upload
screen's progress:

* ``POST /human-sessions`` — ``multipart/form-data`` with ``mode=form|transcript|audio``
  and the mandatory ``consent`` confirmation.  A form or a pasted transcript is
  ingested synchronously (no provider); a recording is stored and announced with
  ``session.ended``, and the ``human_ingest`` worker diarises it asynchronously.
  The route answers **201** with the session id and the status URL to poll;
* ``GET /human-sessions/{session_id}`` — committed progress (queued → processing →
  transcribing → analyzing → ready, or failed with a reason).

Consent is mandatory for every mode (a human conversation involves a third party)
and is recorded in the sidecar manifest of the session.  Authentication is the
upstream JWT (T3.3 seam), and another learner's session is a 404.
"""

from __future__ import annotations

import logging
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status

from app.ext.api.deps import CurrentUser, current_user
from app.ext.core.clock import utcnow
from app.ext.db.session import session_scope
from app.ext.events import get_bus
from app.ext.integrations.human import (
    HumanConsentError,
    HumanNotFoundError,
    HumanPayloadError,
    HumanProviderError,
    HumanSessionCreatedOut,
    HumanSessionOut,
    HumanSessionRecord,
    create_audio_session,
    create_form_session,
    create_transcript_session,
    get_manifest_store,
    load_status,
    parse_form_notes,
    parse_transcript,
)
from app.ext.integrations.human.transcript import optional_label
from app.ext.verbatim.errors import (
    VerbatimAudioError,
    VerbatimAudioTooLargeError,
    VerbatimStorageError,
)
from app.ext.verbatim.storage import get_audio_store

logger = logging.getLogger(__name__)

router = APIRouter(tags=["ext:human"])

#: ``422`` without depending on which Starlette alias is installed.
UNPROCESSABLE_STATUS = 422

#: Mode of the multipart payload (the three entry paths of T7.5).
HumanMode = Literal["form", "transcript", "audio"]

#: Status endpoint the upload form polls.
STATUS_PATH = "/api/ext/human-sessions/{session_id}"


class HumanApiError(HTTPException):
    """A human-session request failed in a way the caller can act on."""


def _http_error(error: Exception) -> HTTPException:
    """Map one human-session failure to an actionable HTTP answer."""
    if isinstance(error, HumanConsentError):
        return HTTPException(
            status_code=UNPROCESSABLE_STATUS,
            detail=(
                "consent is required: confirm that every participant agreed to the "
                "recording/transcript being processed (ROADMAP T7.5)"
            ),
        )
    if isinstance(error, HumanPayloadError):
        return HTTPException(status_code=UNPROCESSABLE_STATUS, detail=str(error))
    if isinstance(error, HumanNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(error))
    if isinstance(error, HumanProviderError):
        return HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(error))
    if isinstance(error, VerbatimAudioTooLargeError):
        return HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail=str(error))
    if isinstance(error, VerbatimAudioError):
        return HTTPException(status_code=UNPROCESSABLE_STATUS, detail=str(error))
    if isinstance(error, VerbatimStorageError):
        return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(error))
    logger.error("unexpected human-session failure", exc_info=error)
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=f"could not ingest the human conversation: {error}",
    )


async def _announce(record: HumanSessionRecord) -> None:
    """Publish the trigger of the chosen path after the transaction committed."""
    await get_bus().publish(record.event, str(record.session_id), record.payload)


def _created(record: HumanSessionRecord) -> HumanSessionCreatedOut:
    return HumanSessionCreatedOut(
        session_id=record.session_id,
        mode=record.mode,  # type: ignore[arg-type]
        status="queued" if record.mode == "audio" else "analyzing",
        consent=True,
        created_at=record.created_at.isoformat().replace("+00:00", "Z"),
        audit_status="pending" if record.mode == "audio" else "complete",
        status_url=STATUS_PATH.format(session_id=record.session_id),
    )


@router.post(
    "/human-sessions",
    response_model=HumanSessionCreatedOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_human_session(
    mode: Annotated[HumanMode, Form()],
    consent: Annotated[bool, Form()],
    file: Annotated[UploadFile | None, File()] = None,
    notes: Annotated[str | None, Form()] = None,
    turns: Annotated[str | None, Form()] = None,
    source: Annotated[str | None, Form()] = None,
    context: Annotated[str | None, Form()] = None,
    learner_speaker: Annotated[str | None, Form()] = None,
    user: CurrentUser = Depends(current_user),
) -> HumanSessionCreatedOut:
    """Create a human session from the form, a transcript or a recording (T7.5)."""
    if not consent:
        raise _http_error(HumanConsentError("consent is required"))
    manifests = get_manifest_store()
    now = utcnow()
    try:
        label_source = optional_label(source, field="source")
        label_context = optional_label(context, field="context", limit=1_000)
        if mode == "form":
            if not notes:
                raise HumanPayloadError("mode=form requires the 'notes' JSON field")
            parsed = parse_form_notes(notes)
            async with session_scope() as session:
                record = await create_form_session(
                    session,
                    user_id=user.id,
                    notes=parsed,
                    source=label_source,
                    context=label_context,
                    manifest_store=manifests,
                    now=now,
                )
        elif mode == "transcript":
            if not turns:
                raise HumanPayloadError("mode=transcript requires the 'turns' JSON field")
            parsed_turns = parse_transcript(turns)
            async with session_scope() as session:
                record = await create_transcript_session(
                    session,
                    user_id=user.id,
                    turns=parsed_turns,
                    source=label_source,
                    context=label_context,
                    manifest_store=manifests,
                    now=now,
                )
        else:
            if file is None:
                raise HumanPayloadError("mode=audio requires the recorded 'file' field")
            audio = await file.read()
            if not audio:
                raise HumanPayloadError("the uploaded recording is empty")
            async with session_scope() as session:
                record = await create_audio_session(
                    session,
                    user_id=user.id,
                    wav=audio,
                    original_filename=file.filename,
                    learner_speaker=learner_speaker,
                    source=label_source,
                    context=label_context,
                    manifest_store=manifests,
                    audio_store=get_audio_store(),
                    now=now,
                )
    except (
        HumanConsentError,
        HumanPayloadError,
        HumanNotFoundError,
        HumanProviderError,
        VerbatimAudioError,
        VerbatimAudioTooLargeError,
        VerbatimStorageError,
    ) as error:
        raise _http_error(error) from error
    # Only after the rows are committed: a consumer is another process (§3.7).
    await _announce(record)
    logger.info(
        "human session %s created (mode=%s, event=%s)", record.session_id, mode, record.event
    )
    return _created(record)


@router.get("/human-sessions/{session_id}", response_model=HumanSessionOut)
async def get_human_session(
    session_id: uuid.UUID,
    user: CurrentUser = Depends(current_user),
) -> HumanSessionOut:
    """Progress of one human session: the upload screen polls this route."""
    try:
        async with session_scope() as session:
            return await load_status(
                session,
                session_id=session_id,
                user_id=user.id,
                manifest_store=get_manifest_store(),
            )
    except HumanNotFoundError as error:
        raise _http_error(error) from error


__all__ = ["HumanApiError", "HumanMode", "STATUS_PATH", "UNPROCESSABLE_STATUS", "router"]

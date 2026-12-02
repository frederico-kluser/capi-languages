"""``/api/ext/episode`` — the daily audio episode (ROADMAP §3.7, §7 T7.4).

Routes stay thin: selection, script, audio assembly, idempotency and the cost
limit live in :mod:`app.ext.integrations.episode.service`; this module parses the
bodies, opens one transaction, signs the playback URLs and maps the typed errors
onto HTTP statuses.

* ``GET /episode/today`` — the "Hoje" payload: status, script, signed URLs of the
  joined MP3 and of each line, the notes field, cost and provenance.  A missing
  or skipped day answers ``200`` with the reason (the player shows it), never a
  fabricated episode;
* ``GET /episode/today/download`` — the MP3 itself (``Content-Disposition:
  attachment``) for listening in traffic; ``404`` when there is no ready audio;
* ``POST /episode/generate`` — regenerate on demand (idempotent unless
  ``force``; still bound by the daily cost limit);
* ``GET``/``PUT /episode/notes`` — the learner's "notas do dia" field of the day.

Authentication is the upstream JWT through :func:`app.ext.api.deps.current_user`
(the T3.3 seam; until it lands the dependency answers ``501``, which is why the
acceptance tests drive the routes with ``dependency_overrides``).
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from app.ext.api.deps import CurrentUser, current_user
from app.ext.db.session import session_scope
from app.ext.integrations.episode import errors as episode_errors
from app.ext.integrations.episode import service as episode_service
from app.ext.integrations.episode.config import EpisodeConfig, load_config

logger = logging.getLogger(__name__)

router = APIRouter(tags=["ext:episode"])

#: ``422`` — the constant was renamed in current Starlette; the literal is what
#: ``backend/constraints.txt`` pins (same seam as ``api/words.py``).
HTTP_422_UNPROCESSABLE: Final = int(getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422))


class GenerateRequest(BaseModel):
    """Body of ``POST /episode/generate``."""

    model_config = ConfigDict(extra="forbid")

    day: date | None = None
    force: bool = True


class NotesRequest(BaseModel):
    """Body of ``PUT /episode/notes`` (the "notas do dia" field)."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=8000)
    day: date | None = None


def http_error(error: episode_errors.EpisodeError) -> HTTPException:
    """Map the typed episode failures onto HTTP statuses (§6.3 "erros acionáveis")."""
    if isinstance(error, episode_errors.EpisodeDisabledError):
        return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(error))
    if isinstance(error, episode_errors.InvalidNotesError):
        return HTTPException(status_code=HTTP_422_UNPROCESSABLE, detail=str(error))
    if isinstance(error, episode_errors.EpisodeNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(error))
    if isinstance(error, episode_errors.EpisodeAudioError):
        return HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(error))
    if isinstance(error, episode_errors.EpisodeConfigError):
        return HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(error)
        )
    return HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(error))


def _config(runtime: episode_service.EpisodeRuntime) -> EpisodeConfig:
    return runtime.config or load_config()


@router.get("/episode/today")
async def get_today_episode(
    user: Annotated[CurrentUser, Depends(current_user)],
    day: Annotated[date | None, Query(description="Learner-local day (YYYY-MM-DD)")] = None,
) -> dict[str, Any]:
    """The player payload of one learner/day (``ready``, ``skipped`` or ``missing``)."""
    runtime = episode_service.get_runtime()
    try:
        config = _config(runtime)
        result = await episode_service.load_episode(
            user.id, day=day, config=config, tts=runtime.tts
        )
        payload = await episode_service.build_payload(
            result,
            user_id=user.id,
            tts=runtime.tts,
            notes_store=runtime.notes_store,
            config=config,
        )
    except episode_errors.EpisodeError as error:
        raise http_error(error) from error
    if result.status == "missing":
        payload["detail_pt"] = (
            "O episódio de hoje ainda não foi gerado; ele é criado pelo job das "
            "05:00 ou pelo botão de gerar agora."
        )
    return payload


@router.post("/episode/generate")
async def generate_today_episode(
    user: Annotated[CurrentUser, Depends(current_user)],
    body: GenerateRequest | None = None,
) -> dict[str, Any]:
    """Generate (or replay) today's episode on demand."""
    request = body or GenerateRequest()
    runtime = episode_service.get_runtime()
    try:
        config = _config(runtime)
        async with session_scope() as session:
            result = await episode_service.generate_episode(
                session,
                user.id,
                day=request.day,
                force=request.force,
                config=config,
                router=runtime.router,
                tts=runtime.tts,
                notes_store=runtime.notes_store,
                chunk_loader=runtime.chunk_loader,
            )
            await session.commit()
        payload = await episode_service.build_payload(
            result,
            user_id=user.id,
            tts=runtime.tts,
            notes_store=runtime.notes_store,
            config=config,
        )
    except episode_errors.EpisodeError as error:
        raise http_error(error) from error
    return payload


@router.get("/episode/today/download")
async def download_today_episode(
    user: Annotated[CurrentUser, Depends(current_user)],
    day: Annotated[date | None, Query(description="Learner-local day (YYYY-MM-DD)")] = None,
) -> Response:
    """The joined MP3 of the day, as an attachment (rota de download de T7.4)."""
    runtime = episode_service.get_runtime()
    try:
        config = _config(runtime)
        result = await episode_service.load_episode(
            user.id, day=day, config=config, tts=runtime.tts
        )
        if result.status != "ready" or result.manifest is None:
            raise episode_errors.EpisodeNotFoundError(
                f"no ready episode for {result.day.isoformat()}: "
                f"{result.reason or result.status}"
            )
        audio = result.manifest.get("audio") or {}
        key = str(audio.get("key") or "")
        if not key:
            raise episode_errors.EpisodeNotFoundError(
                f"the episode of {result.day.isoformat()} has no audio object"
            )
        tts = runtime.tts
        if tts is None:
            from app.ext.tts.service import get_service

            tts = get_service()
        body = await tts.load_bytes(key)
    except episode_errors.EpisodeError as error:
        raise http_error(error) from error
    filename = f"episode-{result.day.isoformat()}.mp3"
    return Response(
        content=body,
        media_type=str(audio.get("content_type") or "audio/mpeg"),
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, max-age=3600",
        },
    )


@router.get("/episode/notes")
async def get_day_notes(
    user: Annotated[CurrentUser, Depends(current_user)],
    day: Annotated[date | None, Query(description="Learner-local day (YYYY-MM-DD)")] = None,
) -> dict[str, Any]:
    """The "notas do dia" of the learner-local day (``notes: null`` when empty)."""
    runtime = episode_service.get_runtime()
    try:
        config = _config(runtime)
        notes = await episode_service.load_day_notes(
            user.id, day=day, config=config, notes_store=runtime.notes_store
        )
    except episode_errors.EpisodeError as error:
        raise http_error(error) from error
    return {
        "notes": (
            {
                "day": notes.day.isoformat(),
                "text": notes.text,
                "chars": len(notes.text),
                "updated_at": notes.updated_at.isoformat().replace("+00:00", "Z"),
            }
            if notes is not None
            else None
        )
    }


@router.put("/episode/notes")
async def put_day_notes(
    user: Annotated[CurrentUser, Depends(current_user)],
    body: NotesRequest,
) -> dict[str, Any]:
    """Save the "notas do dia" field (additive storage; no schema change)."""
    runtime = episode_service.get_runtime()
    try:
        config = _config(runtime)
        notes = await episode_service.save_day_notes(
            user.id,
            body.text,
            day=body.day,
            config=config,
            notes_store=runtime.notes_store,
        )
    except episode_errors.EpisodeError as error:
        raise http_error(error) from error
    return {
        "notes": {
            "day": notes.day.isoformat(),
            "text": notes.text,
            "chars": len(notes.text),
            "updated_at": notes.updated_at.isoformat().replace("+00:00", "Z"),
        }
    }


__all__ = [
    "GenerateRequest",
    "NotesRequest",
    "download_today_episode",
    "generate_today_episode",
    "get_day_notes",
    "get_today_episode",
    "http_error",
    "put_day_notes",
    "router",
]

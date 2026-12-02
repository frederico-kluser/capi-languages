"""``/api/ext/dossier`` — the human-tutor dossier (ROADMAP §3.7, §7 T7.5).

Routes:

* ``POST /dossier`` — generate (or reuse) the dossier of the period; this is the
  canonical ``POST /dossier`` of §3.7 and the "em 1 clique" of the acceptance
  criterion.  ``refresh=true`` bypasses the period cache;
* ``GET /dossier/{period_key}`` — read the cached generation without touching the
  evidence again (the screen's normal load);
* ``GET /dossier/{period_key}/export?format=markdown|text|json`` — download the
  artifact with a filename (Markdown/plain text for the human tutor, JSON for
  tooling).

The dossier is period-addressed (``2026-W49`` / ``2026-12``) and is only generated
from persisted evidence; the route never invents a finding and never calls a paid
provider.  Authentication is the upstream JWT (T3.3 seam), exactly like the rest of
``/api/ext``.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel

from app.ext.api.deps import CurrentUser, current_user
from app.ext.core import config as ext_config
from app.ext.db.session import session_scope
from app.ext.integrations.dossier import (
    DossierConfigError,
    DossierError,
    DossierEvidenceError,
    DossierNotFoundError,
    DossierResponse,
    export,
    generate,
    get_cached,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["ext:dossier"])

#: ``422`` without depending on which Starlette alias is installed.
UNPROCESSABLE_STATUS = 422

#: Formats of the export route (the same three the document is rendered to).
ExportFormat = Literal["markdown", "text", "json"]


class DossierRequest(BaseModel):
    """What the "gerar dossiê" action sends."""

    period: Literal["week", "month"] = "week"
    #: Any day inside the wanted window; omitted = the current week/month.
    reference_date: date | None = None
    #: Bypass the period cache and rebuild from the current evidence.
    refresh: bool = False


def _http_error(error: Exception) -> HTTPException:
    """Map one dossier failure to an actionable HTTP answer."""
    if isinstance(error, DossierNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(error))
    if isinstance(error, DossierEvidenceError):
        return HTTPException(status_code=UNPROCESSABLE_STATUS, detail=str(error))
    if isinstance(error, DossierConfigError):
        return HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(error))
    if isinstance(error, ext_config.ConfigError):
        return HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(error))
    logger.error("unexpected dossier failure", exc_info=error)
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=f"could not build the dossier: {error}",
    )


@router.post("/dossier", response_model=DossierResponse)
async def generate_dossier(
    payload: DossierRequest | None = None,
    user: CurrentUser = Depends(current_user),
) -> DossierResponse:
    """Generate the dossier of the period (idempotent unless ``refresh``)."""
    request = payload or DossierRequest()
    try:
        async with session_scope() as session:
            generated = await generate(
                session,
                user.id,
                period_kind=request.period,
                reference_date=request.reference_date,
                refresh=request.refresh,
            )
    except DossierError as error:
        raise _http_error(error) from error
    logger.info(
        "dossier %s for user %s (cache_hit=%s)",
        generated.period.key,
        user.id,
        generated.cache_hit,
    )
    return generated.response()


@router.get("/dossier/{period_key}/export")
async def export_dossier(
    period_key: str,
    format: Annotated[ExportFormat, Query()] = "markdown",
    user: CurrentUser = Depends(current_user),
) -> Response:
    """Download a cached dossier as Markdown, plain text or JSON."""
    try:
        content, media_type, _extension, filename = await export(user.id, period_key, fmt=format)
    except DossierError as error:
        raise _http_error(error) from error
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            # The export may contain signed audio URLs: never cache it in a proxy.
            "Cache-Control": "private, no-store",
        },
    )


@router.get("/dossier/{period_key}", response_model=DossierResponse)
async def read_dossier(
    period_key: str,
    user: CurrentUser = Depends(current_user),
) -> DossierResponse:
    """Read the cached generation of one period (no new collection)."""
    try:
        generated = await get_cached(user.id, period_key)
    except DossierError as error:
        raise _http_error(error) from error
    return generated.response()


__all__ = ["ExportFormat", "UNPROCESSABLE_STATUS", "DossierRequest", "router"]

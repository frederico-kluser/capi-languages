"""Generation service of the human-tutor dossier (ROADMAP §7 T7.5).

One call ties the whole task together:

    period ─► cached dossier? ─(no)─► evidence (reads the learner's memory)
        ─► deterministic document ─► period-addressed cache ─► Markdown/text/JSON

The service is the only place that composes the pieces, so the API routes stay thin
and the tests can drive one generation without HTTP.  ``refresh=True`` bypasses the
cache (the learner asked for a new snapshot); the default reuses the period's
generation, which is what makes the feature idempotent per period.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core.clock import utcnow
from app.ext.insights.evidence import LearnerProfile
from app.ext.integrations.dossier.builder import build_document
from app.ext.integrations.dossier.config import DossierConfig, load_config
from app.ext.integrations.dossier.errors import DossierNotFoundError
from app.ext.integrations.dossier.evidence import AudioUrlResolver, collect_evidence
from app.ext.integrations.dossier.period import DossierPeriod, PeriodKind, resolve_period
from app.ext.integrations.dossier.render import render, render_markdown, render_text
from app.ext.integrations.dossier.schemas import DossierOut, DossierResponse
from app.ext.integrations.dossier.store import (
    DossierCacheEntry,
    DossierStore,
    get_dossier_store,
)

logger = logging.getLogger(__name__)

#: Clock injection point of the service (tests freeze it).
Clock = Callable[[], datetime]


@dataclass(frozen=True, slots=True)
class GeneratedDossier:
    """One generation as the routes answer it."""

    period: DossierPeriod
    generated_at: str
    cache_hit: bool
    document: DossierOut

    def markdown(self) -> str:
        return render_markdown(self.document)

    def text(self) -> str:
        return render_text(self.document)

    def response(self) -> DossierResponse:
        return DossierResponse(
            period_key=self.period.key,
            generated_at=self.generated_at,
            cache_hit=self.cache_hit,
            dossier=self.document,
            markdown=self.markdown(),
            text=self.text(),
        )


def _generated_at(instant: datetime) -> str:
    return instant.isoformat().replace("+00:00", "Z")


async def get_cached(
    user_id: int,
    period_key: str,
    *,
    store: DossierStore | None = None,
) -> GeneratedDossier:
    """Read a previously generated dossier; 404 when the period was never generated."""
    period = DossierPeriod.from_key(period_key)
    cache = store or get_dossier_store()
    entry = await cache.get(user_id, period.key)
    if entry is None:
        raise DossierNotFoundError(
            f"no dossier was generated for period {period.key}; POST /dossier first"
        )
    return GeneratedDossier(
        period=period,
        generated_at=entry.generated_at,
        cache_hit=True,
        document=entry.document,
    )


async def generate(
    session: AsyncSession,
    user_id: int,
    *,
    period_kind: PeriodKind = "week",
    reference_date: date | None = None,
    refresh: bool = False,
    learner: LearnerProfile | None = None,
    config: DossierConfig | None = None,
    store: DossierStore | None = None,
    clock: Clock | None = None,
    audio_url: AudioUrlResolver | None = None,
) -> GeneratedDossier:
    """Generate (or reuse) the dossier of the period that contains ``reference_date``.

    The learner profile is the T4.4/T7.5 seam of the evidence module: the upstream
    ``users`` table has no domain/goal columns yet, so it defaults to
    :data:`~app.ext.insights.evidence.DEFAULT_PROFILE` and a caller may pass one.
    """
    moment = (clock or utcnow)()
    limits = config or load_config()
    period = resolve_period(period_kind, reference=reference_date, now=moment)
    cache = store or get_dossier_store()
    if not refresh:
        entry: DossierCacheEntry | None = await cache.get(user_id, period.key)
        if entry is not None:
            return GeneratedDossier(
                period=period,
                generated_at=entry.generated_at,
                cache_hit=True,
                document=entry.document,
            )
    evidence = await collect_evidence(
        session,
        user_id,
        period,
        config=limits,
        learner=learner,
        now=moment,
        audio_url=audio_url,
    )
    document = build_document(evidence, config=limits)
    generated_at = _generated_at(moment)
    await cache.put(
        user_id,
        DossierCacheEntry(period_key=period.key, generated_at=generated_at, document=document),
    )
    logger.info(
        "dossier %s generated for user %s: %d fossil pattern(s), %d clip(s), "
        "%d suggestion(s), %d question(s)",
        period.key,
        user_id,
        len(document.fossil_errors),
        len(document.audio_clips),
        len(document.practice_suggestions),
        len(document.questions_for_tutor),
    )
    return GeneratedDossier(
        period=period, generated_at=generated_at, cache_hit=False, document=document
    )


async def export(
    user_id: int,
    period_key: str,
    *,
    fmt: str = "markdown",
    store: DossierStore | None = None,
) -> tuple[str, str, str, str]:
    """``(content, media_type, extension, filename)`` of a cached dossier export."""
    generated = await get_cached(user_id, period_key, store=store)
    content, media_type, extension = render(generated.document, fmt=fmt)
    filename = f"dossie-{generated.period.key}.{extension}"
    return content, media_type, extension, filename


__all__ = ["Clock", "GeneratedDossier", "export", "generate", "get_cached"]

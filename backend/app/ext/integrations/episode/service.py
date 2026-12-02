"""Daily audio episode orchestration (ROADMAP §7 T7.4, §3.4 "Diário e semanal").

One learner/day, one artifact.  The morning job (and the on-demand route) call
:func:`generate_episode`, which:

1. resolves the learner-local day (``America/Sao_Paulo``, §3.4) and returns the
   **stored manifest** when the day was already generated — the job is
   idempotent per user/day and a rerun must not call a provider again;
2. reads the three ingredients with :mod:`app.ext.integrations.episode.selection`
   (due cards, "notas do dia", one pragmatic chunk).  A day with nothing to weave
   is *skipped* with a reason, and that reason is stored so "Hoje" can show it;
3. refuses to spend when the day's configured **cost limit** is already reached
   (pre-flight estimate, before any paid call — §7 T7.4 acceptance);
4. asks the LLM for the grounded script (:mod:`.script`, with a deterministic
   fallback so a provider hiccup does not lose the morning);
5. synthesises the two-voice audio with marked pauses through the T3.4 service
   (:mod:`.audio`) and persists the joined MP3, the per-line clips and the
   manifest in the object store;
6. writes the provenance of the artifact: one ``ep.voice_sessions`` row with
   ``kind = 'episode'`` and the LLM usage in ``ep.provider_usage`` (T2.3).

Everything is persisted **after** the audio exists: a failed TTS never leaves a
half episode behind, and the next run starts from the cache of the clips that did
succeed.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core.clock import utcnow
from app.ext.db.models import VoiceSession
from app.ext.integrations.episode.audio import (
    MANIFEST_CONTENT_TYPE,
    AudioBundle,
    episode_audio_key,
    load_manifest,
    store_manifest,
    synthesize_episode,
)
from app.ext.integrations.episode.calendar import (
    LOCAL_TIMEZONE_NAME,
    local_today,
    parse_day,
)
from app.ext.integrations.episode.config import CHARS_PER_SECOND, EpisodeConfig, load_config
from app.ext.integrations.episode.contracts import (
    MANIFEST_VERSION,
    STATUS_READY,
    STATUS_SKIPPED,
    ScriptContext,
    ScriptOutcome,
)
from app.ext.integrations.episode.errors import (
    EpisodeAudioError,
    EpisodeStorageError,
    InvalidNotesError,
)
from app.ext.integrations.episode.notes import (
    DayNotes,
    NotesStore,
    default_store,
    normalise_notes,
)
from app.ext.integrations.episode.script import generate_script
from app.ext.integrations.episode.selection import build_context
from app.ext.tts.providers import char_price_usd_per_million
from app.ext.tts.service import TTSService, get_service

logger = logging.getLogger(__name__)

#: Skip reason codes stored in the manifest and shown by "Hoje".
REASON_DISABLED = "episode_disabled"
REASON_NOTHING_TO_WEAVE = "nothing_to_weave"
REASON_DAILY_COST_LIMIT = "daily_cost_limit"
REASON_TTS_UNAVAILABLE = "tts_unavailable"

#: Factual Portuguese explanation of each skip reason (never generic praise).
REASON_DETAIL_PT: dict[str, str] = {
    REASON_DISABLED: (
        "O episódio diário está desligado: defina EP_EPISODE_ENABLED=true "
        "para gerar o áudio da manhã."
    ),
    REASON_NOTHING_TO_WEAVE: (
        "Nenhum card vencido e nenhuma nota do dia para costurar: "
        "o episódio de hoje foi pulado."
    ),
    REASON_DAILY_COST_LIMIT: (
        "O limite diário de custo do episódio já foi atingido: "
        "o áudio de hoje não foi gerado para não estourar o orçamento."
    ),
    REASON_TTS_UNAVAILABLE: (
        "O serviço de voz não conseguiu sintetizar o episódio de hoje; "
        "o áudio será gerado na próxima tentativa."
    ),
}

#: Route of the MP3 download (proposed canonical route in ``.work/roadmap/T7.4.md``).
DOWNLOAD_PATH = "/api/ext/episode/today/download"


@dataclass(frozen=True, slots=True)
class EpisodeRuntime:
    """Injected collaborators of the API/worker (tests install fakes here).

    ``tts``/``router``/``notes_store`` are the T3.4 service, the ``llm_router``
    and the "notas do dia" store; production leaves them ``None`` so the real
    singletons are built lazily.  ``chunk_loader`` swaps the canonical pragmatic
    content in tests.
    """

    tts: TTSService | None = None
    router: Any | None = None
    notes_store: NotesStore | None = None
    chunk_loader: Any | None = None
    config: EpisodeConfig | None = None


_runtime: EpisodeRuntime | None = None


def set_runtime(runtime: EpisodeRuntime | None) -> None:
    """Install the runtime used by the API/worker (tests call it with fakes)."""
    global _runtime
    _runtime = runtime


def get_runtime() -> EpisodeRuntime:
    """Current runtime (defaults to the production singletons)."""
    return _runtime or EpisodeRuntime()


@dataclass(frozen=True, slots=True)
class EpisodeResult:
    """Outcome of one generation attempt (ready, replayed or skipped)."""

    status: str
    day: date
    reason: str | None = None
    manifest: dict[str, Any] | None = None
    generated: bool = False
    cost_usd: float = 0.0
    cache_hits: int = 0

    @property
    def ready(self) -> bool:
        return self.status == STATUS_READY


def _iso(instant: datetime) -> str:
    resolved = instant if instant.tzinfo is not None else instant
    return resolved.isoformat().replace("+00:00", "Z")


def _existing_daily_spend(manifest: dict[str, Any] | None) -> float:
    if not manifest:
        return 0.0
    cost = manifest.get("cost")
    if not isinstance(cost, dict):
        return 0.0
    try:
        return float(cost.get("daily_usd") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _projected_cost(context: ScriptContext, config: EpisodeConfig) -> float:
    """Conservative estimate of one episode, before any paid call (§7 T7.4).

    The TTS price comes from ``providers.yaml`` (upper bound of the declared
    range); the LLM estimate uses the text of the facts document as input and the
    target duration as output (~4 characters per token).  A profile without a
    per-unit price contributes zero to the estimate instead of blocking the job;
    the manifest records the real cost after the call.
    """
    planned_chars = max(1, int(context.target_seconds * CHARS_PER_SECOND))
    projected = 0.0
    try:
        projected += planned_chars / 1_000_000.0 * char_price_usd_per_million(config.tts_profile)
    except Exception:  # noqa: BLE001 - pricing is telemetry, not a hard gate
        logger.debug("no TTS price for profile %r", config.tts_profile)
    try:
        from app.ext.telemetry.usage import estimate_cost_usd

        input_chars = planned_chars + 1_200  # facts document + system prompt
        tokens_in = input_chars / 4.0
        tokens_out = planned_chars / 4.0
        projected += float(estimate_cost_usd(config.script_profile, "tokens_in", tokens_in))
        projected += float(estimate_cost_usd(config.script_profile, "tokens_out", tokens_out))
    except Exception:  # noqa: BLE001 - a missing price must not cancel the job
        logger.debug("could not estimate the LLM cost of the episode")
    return round(projected, 9)


async def generate_episode(
    session: AsyncSession,
    user_id: int,
    *,
    day: date | None = None,
    now: datetime | None = None,
    force: bool = False,
    config: EpisodeConfig | None = None,
    router: Any | None = None,
    tts: TTSService | None = None,
    notes_store: NotesStore | None = None,
    chunk_loader: Any | None = None,
) -> EpisodeResult:
    """Generate (or replay) the episode of one learner/day."""
    resolved_config = config or load_config()
    instant = now if now is not None else utcnow()
    target_day = day if day is not None else local_today(instant, offset_hours=resolved_config.utc_offset_h)
    service = tts if tts is not None else get_service()
    existing = await load_manifest(user_id, target_day, service=service)
    if existing is not None and not force:
        status = str(existing.get("status") or STATUS_READY)
        return EpisodeResult(
            status=status,
            day=target_day,
            reason=existing.get("reason"),
            manifest=existing,
            generated=False,
            cost_usd=float((existing.get("cost") or {}).get("total_usd") or 0.0),
            cache_hits=int((existing.get("usage") or {}).get("cache_hits") or 0),
        )
    if not resolved_config.enabled:
        return _skipped(target_day, REASON_DISABLED)

    context = await build_context(
        session,
        user_id,
        target_day,
        resolved_config,
        notes_store=notes_store,
        chunk_loader=chunk_loader,
    )
    if not context.has_content:
        result = _skipped(target_day, REASON_NOTHING_TO_WEAVE)
        manifest = _skipped_manifest(user_id, target_day, REASON_NOTHING_TO_WEAVE, context)
        await store_manifest(manifest, user_id=user_id, day=target_day, service=service)
        return EpisodeResult(
            status=result.status, day=target_day, reason=result.reason, manifest=manifest
        )

    spent_today = _existing_daily_spend(existing)
    projected = _projected_cost(context, resolved_config)
    if spent_today + projected > resolved_config.daily_cost_limit_usd:
        reason = REASON_DAILY_COST_LIMIT
        if existing is not None:
            # Never replace a good episode: report why the refresh did not happen.
            return EpisodeResult(
                status=existing.get("status", STATUS_READY),
                day=target_day,
                reason=reason,
                manifest=existing,
                generated=False,
                cost_usd=_existing_daily_spend(existing),
            )
        manifest = _skipped_manifest(user_id, target_day, reason, context)
        manifest["cost"] = {
            "llm_usd": 0.0,
            "tts_usd": 0.0,
            "total_usd": 0.0,
            "daily_usd": round(spent_today, 9),
            "limit_usd": resolved_config.daily_cost_limit_usd,
            "projected_usd": projected,
        }
        await store_manifest(manifest, user_id=user_id, day=target_day, service=service)
        return EpisodeResult(
            status=STATUS_SKIPPED, day=target_day, reason=reason, manifest=manifest
        )

    outcome = await generate_script(context, config=resolved_config, router=router)
    session_row = await _create_session_row(session, user_id, instant)
    try:
        audio = await synthesize_episode(
            outcome.script,
            context,
            resolved_config,
            day=target_day,
            service=service,
        )
    except EpisodeAudioError as error:
        await _close_session_row(session, session_row, audit_status="timeout")
        logger.warning("episode audio failed for user %s on %s: %s", user_id, target_day, error)
        raise
    await _close_session_row(session, session_row, audit_status="complete")
    await _record_llm_usage(outcome, session, session_row.id)

    manifest = _ready_manifest(
        user_id=user_id,
        day=target_day,
        instant=instant,
        context=context,
        outcome=outcome,
        audio=audio,
        session_id=session_row.id,
        spent_today=spent_today,
        config=resolved_config,
    )
    await store_manifest(manifest, user_id=user_id, day=target_day, service=service)
    return EpisodeResult(
        status=STATUS_READY,
        day=target_day,
        manifest=manifest,
        generated=True,
        cost_usd=float(manifest["cost"]["total_usd"]),
        cache_hits=audio.cache_hits,
    )


async def load_episode(
    user_id: int,
    *,
    day: date | None = None,
    now: datetime | None = None,
    config: EpisodeConfig | None = None,
    tts: TTSService | None = None,
) -> EpisodeResult:
    """Read the stored episode of one learner/day without generating anything."""
    resolved_config = config or load_config()
    instant = now if now is not None else utcnow()
    target_day = day if day is not None else local_today(instant, offset_hours=resolved_config.utc_offset_h)
    service = tts if tts is not None else get_service()
    manifest = await load_manifest(user_id, target_day, service=service)
    if manifest is None:
        return EpisodeResult(status="missing", day=target_day)
    return EpisodeResult(
        status=str(manifest.get("status") or STATUS_READY),
        day=target_day,
        reason=manifest.get("reason"),
        manifest=manifest,
        cost_usd=float((manifest.get("cost") or {}).get("total_usd") or 0.0),
        cache_hits=int((manifest.get("usage") or {}).get("cache_hits") or 0),
    )


async def build_payload(
    result: EpisodeResult,
    *,
    user_id: int,
    tts: TTSService | None = None,
    notes_store: NotesStore | None = None,
    config: EpisodeConfig | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The player payload: status, script, signed URLs and the notes field.

    URLs are signed on read (``EP_SIGNED_URL_TTL_S``) and never stored, so a
    manifest generated yesterday still points at a valid object today.
    """
    resolved_config = config or load_config()
    service = tts if tts is not None else get_service()
    store = notes_store if notes_store is not None else default_store()
    instant = now if now is not None else utcnow()
    today = local_today(instant, offset_hours=resolved_config.utc_offset_h)
    today_notes = await _today_notes_payload(store, int(user_id), today)
    payload: dict[str, Any] = {
        "status": result.status,
        "day": result.day.isoformat(),
        "timezone": LOCAL_TIMEZONE_NAME,
        "reason": result.reason,
        "detail_pt": REASON_DETAIL_PT.get(str(result.reason)) if result.reason else None,
        "download_url": DOWNLOAD_PATH,
        "cost": {"total_usd": result.cost_usd},
        "notes_of_day": today_notes,
    }
    manifest = result.manifest
    if manifest is None or str(manifest.get("status")) != STATUS_READY:
        return payload
    audio = manifest.get("audio") or {}
    episode_key = str(audio.get("key") or "")
    episode_url = await service.signed_url_for(episode_key) if episode_key else ""
    lines: list[dict[str, Any]] = []
    for line in manifest.get("script") or []:
        entry = dict(line)
        key = str(entry.pop("key", ""))
        entry["audio_url"] = await service.signed_url_for(key) if key else ""
        lines.append(entry)
    payload.update(
        {
            "title": manifest.get("title"),
            "source": manifest.get("source"),
            "created_at": manifest.get("created_at"),
            "estimated_seconds": manifest.get("estimated_seconds"),
            "target_seconds": manifest.get("target_seconds"),
            "audio": {
                "url": episode_url,
                "key": episode_key,
                "content_type": audio.get("content_type", MANIFEST_CONTENT_TYPE),
                "bytes": audio.get("bytes", 0),
                "duration_estimate_s": audio.get("duration_estimate_s", 0),
            },
            "voices": audio.get("voices") or [],
            "segments": lines,
            "cards": manifest.get("cards") or [],
            "cards_total": manifest.get("cards_total", 0),
            "notes": manifest.get("notes") or [],
            "notes_day": manifest.get("notes_day"),
            "chunk": manifest.get("chunk"),
            "cost": manifest.get("cost") or {"total_usd": result.cost_usd},
            "usage": manifest.get("usage") or {},
            "session_id": manifest.get("session_id"),
            "short": bool(manifest.get("short")),
        }
    )
    return payload


async def save_day_notes(
    user_id: int,
    text: object,
    *,
    day: date | None = None,
    now: datetime | None = None,
    config: EpisodeConfig | None = None,
    notes_store: NotesStore | None = None,
) -> DayNotes:
    """Persist the learner's "notas do dia" (validated against the config limit)."""
    resolved_config = config or load_config()
    instant = now if now is not None else utcnow()
    target_day = day if day is not None else local_today(instant, offset_hours=resolved_config.utc_offset_h)
    cleaned = normalise_notes(text, max_chars=resolved_config.notes_max_chars)
    store = notes_store if notes_store is not None else default_store()
    try:
        return await store.save(user_id, target_day, cleaned)
    except InvalidNotesError:
        raise
    except Exception as error:  # noqa: BLE001 - storage backends raise anything
        raise EpisodeStorageError(f"could not save the day notes: {error}") from error


async def load_day_notes(
    user_id: int,
    *,
    day: date | None = None,
    now: datetime | None = None,
    config: EpisodeConfig | None = None,
    notes_store: NotesStore | None = None,
) -> DayNotes | None:
    """Read the notes of one learner-local day (``None`` when never written)."""
    resolved_config = config or load_config()
    instant = now if now is not None else utcnow()
    target_day = day if day is not None else local_today(instant, offset_hours=resolved_config.utc_offset_h)
    store = notes_store if notes_store is not None else default_store()
    return await store.load(user_id, target_day)


def parse_episode_day(value: object) -> date:
    """Parse an optional ``YYYY-MM-DD`` day from the API/worker payload."""
    return parse_day(value)


def _skipped(day: date, reason: str) -> EpisodeResult:
    return EpisodeResult(status=STATUS_SKIPPED, day=day, reason=reason)


def _skipped_manifest(
    user_id: int, day: date, reason: str, context: ScriptContext
) -> dict[str, Any]:
    instant = utcnow()
    return {
        "version": MANIFEST_VERSION,
        "status": STATUS_SKIPPED,
        "reason": reason,
        "detail_pt": REASON_DETAIL_PT.get(reason),
        "user_id": int(user_id),
        "day": day.isoformat(),
        "timezone": LOCAL_TIMEZONE_NAME,
        "created_at": _iso(instant),
        "updated_at": _iso(instant),
        "target_seconds": context.target_seconds,
        "cards_total": len(context.cards),
        "notes_total": len(context.notes),
        "cost": {
            "llm_usd": 0.0,
            "tts_usd": 0.0,
            "total_usd": 0.0,
            "daily_usd": 0.0,
            "limit_usd": None,
        },
    }


def _ready_manifest(
    *,
    user_id: int,
    day: date,
    instant: datetime,
    context: ScriptContext,
    outcome: ScriptOutcome,
    audio: AudioBundle,
    session_id: uuid.UUID,
    spent_today: float,
    config: EpisodeConfig,
) -> dict[str, Any]:
    total = round(outcome.cost_usd + audio.cost_usd, 9)
    daily = round(spent_today + total, 9)
    estimated = round(audio.duration_estimate_s, 3)
    return {
        "version": MANIFEST_VERSION,
        "status": STATUS_READY,
        "reason": None,
        "user_id": int(user_id),
        "day": day.isoformat(),
        "timezone": LOCAL_TIMEZONE_NAME,
        "created_at": _iso(instant),
        "updated_at": _iso(instant),
        "title": outcome.script.title,
        "source": outcome.source,
        "target_seconds": context.target_seconds,
        "estimated_seconds": estimated,
        "short": estimated < context.target_seconds * 0.55,
        "script_profile": config.script_profile,
        "tts_profile": config.tts_profile,
        "llm": {
            "model": outcome.model,
            "attempts": outcome.attempts,
            "tokens_in": outcome.tokens_in,
            "tokens_out": outcome.tokens_out,
            "fallback_reason": outcome.fallback_reason,
        },
        "cards": [
            {
                "card_id": card.card_id,
                "prompt_cue": card.prompt_cue,
                "target_sentence": card.target_sentence,
            }
            for card in context.cards
        ],
        "cards_total": len(context.cards),
        "notes": [
            {"index": note.index, "quote": note.quote} for note in outcome.script.notes
        ],
        "notes_total": len(context.notes),
        "notes_day": context.notes_day,
        "chunk": (
            {
                "text": context.chunk.text,
                "function_pt": context.chunk.function_pt,
                "register": context.chunk.register,
                "scenario_id": context.chunk.scenario_id,
                "speech_act": context.chunk.speech_act,
            }
            if context.chunk is not None
            else None
        ),
        "script": [
            {
                "index": line.index,
                "speaker": line.speaker,
                "text": line.text,
                "pause_after_ms": line.pause_after_ms,
                "cards": list(line.cards),
                "chunk": line.chunk,
                "key": line.key,
                "voice": line.voice,
                "bytes": line.bytes,
            }
            for line in audio.lines
        ],
        "audio": audio.as_manifest_audio(),
        "cost": {
            "llm_usd": round(outcome.cost_usd, 9),
            "tts_usd": round(audio.cost_usd, 9),
            "total_usd": total,
            "daily_usd": daily,
            "limit_usd": config.daily_cost_limit_usd,
            "over_limit": daily > config.daily_cost_limit_usd,
        },
        "usage": {
            "tokens_in": outcome.tokens_in,
            "tokens_out": outcome.tokens_out,
            "characters": audio.characters,
            "generated_characters": audio.generated_characters,
            "generated_clips": audio.generated,
            "cache_hits": audio.cache_hits,
            "tts_latency_ms": audio.latency_ms,
        },
        "session_id": str(session_id),
    }


async def _create_session_row(
    session: AsyncSession, user_id: int, instant: datetime
) -> VoiceSession:
    """Provenance of the artifact: one ``kind='episode'`` voice session (§3.5)."""
    row = VoiceSession(
        user_id=int(user_id),
        kind="episode",
        engine="text",
        started_at=instant,
        audit_status="pending",
    )
    session.add(row)
    await session.flush()
    return row


async def _close_session_row(
    session: AsyncSession, row: VoiceSession, *, audit_status: str
) -> None:
    row.ended_at = utcnow()
    row.audit_status = audit_status
    await session.flush()


async def _record_llm_usage(
    outcome: ScriptOutcome, session: AsyncSession, session_id: uuid.UUID
) -> None:
    """Write the script-call cost into ``ep.provider_usage`` (T2.3), best effort."""
    if not outcome.usages:
        return
    try:
        from app.ext.telemetry.usage import usage_from_completion

        for usage in outcome.usages:
            await usage_from_completion(
                usage,
                session_id=session_id,
                profile=outcome.profile,
                meta={
                    "episode": outcome.script.title[:120],
                    "source": outcome.source,
                    "attempt": outcome.attempts,
                },
                session=session,
            )
    except Exception:  # noqa: BLE001 - telemetry never breaks the episode
        logger.warning("could not record the episode LLM usage", exc_info=True)


async def _today_notes_payload(
    store: NotesStore, user_id: int, day: date
) -> dict[str, Any] | None:
    """Today's saved notes, for the editor in "Hoje" (``None`` when empty)."""
    notes = await store.load(int(user_id), day)
    if notes is None:
        return None
    return {
        "day": notes.day.isoformat(),
        "text": notes.text,
        "chars": len(notes.text),
        "updated_at": _iso(notes.updated_at),
    }


__all__ = [
    "DOWNLOAD_PATH",
    "REASON_DAILY_COST_LIMIT",
    "REASON_DISABLED",
    "REASON_DETAIL_PT",
    "REASON_NOTHING_TO_WEAVE",
    "EpisodeResult",
    "EpisodeRuntime",
    "build_payload",
    "episode_audio_key",
    "generate_episode",
    "get_runtime",
    "load_day_notes",
    "load_episode",
    "parse_episode_day",
    "save_day_notes",
    "set_runtime",
]

"""The ``verbatim`` worker: ``utterance.recorded`` → literal transcript + metrics (T4.2).

Track 2 of the ROADMAP (§3.4 step 5, §6.7) runs off the dialogue path:

    utterance.recorded ─► load the WAV ─► AssemblyAI (disfluencies kept)
        ─► UPDATE ep.utterances (transcript_verbatim, words_json, metrics)
        ─► utterance.verbatim_ready

Guarantees this module implements, and its tests assert:

* **No evidence without audio.**  Only ``transcript_verbatim`` is evidence; the
  dialogue STT (``transcript_stream``) is never read, copied or promoted here
  (principle P4).  A turn without audio is skipped with a log line — retrying
  would not create audio.
* **Idempotent.**  The update is conditional on
  ``transcript_verbatim IS NULL``, so the same event delivered twice (or by two
  consumers) writes one row, bills one call and announces the event again
  (the bus deduplicates identical payloads).
* **Retry-friendly.**  Provider failures propagate, so the bus retries (3
  attempts) and finally dead-letters the envelope; a missing row or missing audio
  is *not* retried because it cannot heal.
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any, cast

from sqlalchemy import update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core import config as ext_config
from app.ext.db.models import Utterance
from app.ext.db.session import session_scope
from app.ext.events import Envelope, get_bus
from app.ext.telemetry.usage import estimate_cost_usd, record_usage
from app.ext.verbatim.assemblyai import (
    VERBATIM_PROFILE,
    AssemblyAIClient,
    TranscriptResult,
    VerbatimTranscriber,
)
from app.ext.verbatim.errors import VerbatimConfigurationError, VerbatimError
from app.ext.verbatim.metrics import FluencyMetrics, compute_metrics, words_payload
from app.ext.verbatim.openai_transcribe import OpenAITranscriber
from app.ext.verbatim.storage import UtteranceAudioStore, get_audio_store

logger = logging.getLogger(__name__)

#: Worker group registered in ``app.ext.workers.__main__.GROUPS`` (§6.3 seam).
GROUP = "verbatim"

#: The single event this group consumes (§3.7).
EVENTS: tuple[str, ...] = ("utterance.recorded",)

#: The event this worker produces (§3.7: key ``utterance_id``).
READY_EVENT = "utterance.verbatim_ready"


@dataclass(frozen=True, slots=True)
class UtteranceSnapshot:
    """The fields of one turn the worker needs (read in its own transaction)."""

    utterance_id: uuid.UUID
    session_id: uuid.UUID
    user_id: int
    audio_s3_uri: str | None
    duration_ms: int | None

    @property
    def audio_duration_ms(self) -> float:
        return float(self.duration_ms or 0)


@dataclass(frozen=True, slots=True)
class VerbatimOutcome:
    """What one delivery of ``utterance.recorded`` produced."""

    utterance_id: str
    session_id: str
    updated: bool
    reason: str
    words: int = 0
    metrics: FluencyMetrics | None = None
    usage_ids: tuple[int, ...] = ()
    published: bool = False


def build_transcriber() -> VerbatimTranscriber:
    """The provider the ``stt_verbatim`` profile selects (§3.6), key included.

    The canonical profile routes to OpenAI (``gpt-transcribe``); the AssemblyAI
    client stays selectable for forks that restore that provider in the config.
    """
    spec = ext_config.profile(VERBATIM_PROFILE)
    provider = str(spec.get("provider", "")).strip().lower()
    if provider == "openai":
        return OpenAITranscriber.from_settings()
    if provider == "assemblyai":
        return AssemblyAIClient.from_settings()
    raise VerbatimConfigurationError(
        f"{VERBATIM_PROFILE} selects provider {provider!r}; expected 'openai' or "
        "'assemblyai' in config/providers.yaml (§3.6)"
    )


def _payload_ids(envelope: Envelope) -> tuple[uuid.UUID | None, str]:
    """Read ``utterance_id``/``session_id`` from the event payload (§3.7)."""
    payload = envelope.payload or {}
    raw_id = str(payload.get("utterance_id", "")).strip()
    session_id = str(payload.get("session_id", "")).strip()
    if not raw_id:
        return None, session_id
    try:
        return uuid.UUID(raw_id), session_id
    except ValueError:
        return None, session_id


async def load_snapshot(
    session: AsyncSession, utterance_id: uuid.UUID
) -> UtteranceSnapshot | None:
    """Read the turn in its own transaction (no provider call inside it)."""
    row = await session.get(Utterance, utterance_id)
    if row is None:
        return None
    return UtteranceSnapshot(
        utterance_id=row.id,
        session_id=row.session_id,
        user_id=row.user_id,
        audio_s3_uri=row.audio_s3_uri,
        duration_ms=row.duration_ms,
    )


async def already_transcribed(session: AsyncSession, utterance_id: uuid.UUID) -> bool:
    """True when a previous delivery (or an earlier crash) already wrote the verbatim."""
    row = await session.get(Utterance, utterance_id)
    return row is not None and row.transcript_verbatim is not None


async def transcribe_snapshot(
    snapshot: UtteranceSnapshot,
    *,
    transcriber: VerbatimTranscriber,
    store: UtteranceAudioStore,
) -> tuple[TranscriptResult, bytes]:
    """Fetch the WAV and transcribe it (the slow part, outside any transaction)."""
    if not snapshot.audio_s3_uri:
        raise VerbatimError(
            f"utterance {snapshot.utterance_id} has no audio: nothing to transcribe (T4.2)"
        )
    audio = await store.load_wav(snapshot.audio_s3_uri)
    started = time.monotonic()
    result = await transcriber.transcribe(audio)
    logger.info(
        "verbatim %s: %d words in %.0f ms (provider %s)",
        snapshot.utterance_id,
        len(result.words or ()),
        (time.monotonic() - started) * 1000.0,
        getattr(transcriber, "provider", "assemblyai"),
    )
    return result, audio


async def persist_verbatim(
    session: AsyncSession,
    snapshot: UtteranceSnapshot,
    result: TranscriptResult,
    metrics: FluencyMetrics,
    *,
    latency_ms: int | None = None,
    transcriber: VerbatimTranscriber | None = None,
) -> tuple[bool, tuple[int, ...]]:
    """Write the verbatim and its metrics **only if** the row has none yet.

    Returns ``(updated, usage_ids)``.  ``updated`` is ``False`` when another
    delivery won the race — then nothing is written and nothing is billed.
    """
    payload = words_payload(
        result.words,
        duration_ms=snapshot.audio_duration_ms or result.audio_duration_ms,
        metrics=metrics,
        provider=_provider_name(transcriber),
        model=result.model,
    )
    columns = metrics.as_columns()
    statement = (
        update(Utterance)
        .where(
            Utterance.id == snapshot.utterance_id,
            Utterance.transcript_verbatim.is_(None),
        )
        .values(
            transcript_verbatim=result.text or None,
            words_json=payload,
            filler_count=columns["filler_count"],
            wpm=columns["wpm"],
            articulation_rate=columns["articulation_rate"],
            mean_length_run=columns["mean_length_run"],
            long_pause_count=columns["long_pause_count"],
        )
    )
    outcome = cast(CursorResult[Any], await session.execute(statement))
    if outcome.rowcount != 1:
        logger.info(
            "utterance %s was transcribed by another delivery; nothing to write",
            snapshot.utterance_id,
        )
        return False, ()

    seconds = (snapshot.audio_duration_ms or result.audio_duration_ms) / 1000.0
    usage_ids: list[int] = []
    if seconds > 0:
        model = result.model or str(ext_config.profile(VERBATIM_PROFILE).get("model", ""))
        usage_ids.append(
            await record_usage(
                provider=_provider_name(transcriber),
                model=model,
                unit="audio_seconds",
                qty=seconds,
                cost_usd=estimate_cost_usd(VERBATIM_PROFILE, "audio_seconds", seconds),
                latency_ms=latency_ms,
                session_id=snapshot.session_id,
                profile=VERBATIM_PROFILE,
                meta={
                    "engine": "verbatim",
                    "word_count": metrics.words,
                    "long_pause_count": metrics.long_pause_count,
                },
                session=session,
            )
        )
    return True, tuple(usage_ids)


async def publish_verbatim_ready(utterance_id: uuid.UUID, session_id: uuid.UUID) -> bool:
    """Announce ``utterance.verbatim_ready`` after the row is committed (§3.7)."""
    await get_bus().publish(
        READY_EVENT,
        str(utterance_id),
        {"utterance_id": str(utterance_id), "session_id": str(session_id)},
    )
    return True


async def handle(
    envelope: Envelope,
    *,
    transcriber: VerbatimTranscriber | None = None,
    store: UtteranceAudioStore | None = None,
) -> VerbatimOutcome:
    """Consume one ``utterance.recorded`` (the group's handler, §6.3).

    The provider and the store are injectable so the suite never touches the
    network; the worker entrypoint calls it with ``envelope`` only.
    """
    utterance_id, wire_session_id = _payload_ids(envelope)
    if utterance_id is None:
        logger.error("utterance.recorded without a usable utterance_id: %s", envelope.payload)
        return VerbatimOutcome(
            utterance_id="", session_id=wire_session_id, updated=False, reason="bad_payload"
        )

    audio_store = store or get_audio_store()

    async with session_scope() as session:
        snapshot = await load_snapshot(session, utterance_id)
        if snapshot is None:
            logger.error(
                "utterance %s of event %s does not exist; nothing to transcribe",
                utterance_id,
                envelope.id,
            )
            return VerbatimOutcome(
                utterance_id=str(utterance_id),
                session_id=wire_session_id,
                updated=False,
                reason="missing",
            )
        if snapshot.audio_s3_uri is None:
            logger.warning(
                "utterance %s has no audio (only a dialogue transcript); the verbatim "
                "track has no evidence to produce (T4.2)",
                utterance_id,
            )
            return VerbatimOutcome(
                utterance_id=str(utterance_id),
                session_id=str(snapshot.session_id),
                updated=False,
                reason="no_audio",
            )
        done = await already_transcribed(session, utterance_id)

    if done:
        # The row is committed; re-announcing heals a delivery whose publish was lost.
        logger.info("utterance %s already has a verbatim; re-announcing", utterance_id)
        await publish_verbatim_ready(utterance_id, snapshot.session_id)
        return VerbatimOutcome(
            utterance_id=str(utterance_id),
            session_id=str(snapshot.session_id),
            updated=False,
            reason="already_done",
            published=True,
        )

    provider = transcriber or build_transcriber()
    started = time.monotonic()
    result, _audio = await transcribe_snapshot(snapshot, transcriber=provider, store=audio_store)
    latency_ms = int((time.monotonic() - started) * 1000.0)
    metrics = compute_metrics(
        result.words,
        duration_ms=snapshot.audio_duration_ms or result.audio_duration_ms,
        text=result.text,
    )

    updated = False
    usage_ids: tuple[int, ...] = ()
    async with session_scope() as session:
        updated, usage_ids = await persist_verbatim(
            session,
            snapshot,
            result,
            metrics,
            latency_ms=latency_ms,
            transcriber=provider,
        )
    await publish_verbatim_ready(utterance_id, snapshot.session_id)
    return VerbatimOutcome(
        utterance_id=str(utterance_id),
        session_id=str(snapshot.session_id),
        updated=updated,
        reason="transcribed" if updated else "raced",
        words=metrics.words,
        metrics=metrics,
        usage_ids=usage_ids,
        published=True,
    )


def _provider_name(transcriber: VerbatimTranscriber | None) -> str:
    """Provider id of the transcriber for the ledger (config, never a constant)."""
    if transcriber is not None:
        return str(getattr(transcriber, "provider", "") or "openai")
    try:
        return str(ext_config.profile(VERBATIM_PROFILE).get("provider") or "openai")
    except ext_config.ConfigError:
        return "openai"


__all__ = [
    "EVENTS",
    "GROUP",
    "READY_EVENT",
    "UtteranceSnapshot",
    "VerbatimOutcome",
    "already_transcribed",
    "build_transcriber",
    "handle",
    "load_snapshot",
    "persist_verbatim",
    "publish_verbatim_ready",
    "transcribe_snapshot",
]

"""Typed repositories/DAOs for the ``ep`` schema (ROADMAP §3.5, §7 T2.2).

One small function per query pattern, all of them taking the caller's
:class:`~sqlalchemy.ext.asyncio.AsyncSession` first and never opening their own
transaction: the caller owns the unit of work (``app.ext.db.session.session_scope`` for
workers, the request session for routers).  Later tasks import from here instead of
re-deriving the same ``select(...)``:

* ``T3.3`` — :func:`create_voice_session`, :func:`append_utterance`;
* ``T3.5`` — :func:`upsert_error_node`, :func:`create_spoken_card`,
  :func:`save_session_insight`, :func:`add_activity`;
* ``T3.6``/``T4.6`` — :func:`create_word`, :func:`add_word_distractors`,
  :func:`create_word_game_session`, :func:`append_word_game_answer`;
* ``T7.1``/``T7.2`` — :func:`upsert_daily_plan`, :func:`upsert_cefr_snapshot`.

Two rules are enforced here because they are contract-level, not caller-level:

* every timestamp is UTC — a naive ``datetime`` is interpreted *as* UTC and converted,
  never stored as local time (ADR-006, §3.5);
* ``rating`` on the review logs is ``1..4`` (the canonical ``CHECK``) and ``ewma_mastery``
  is ``0..1``; a caller error surfaces as :class:`RepoValidationError` instead of a raw
  driver error.

Append-only logs are *append-only*: this module exposes ``append_*`` helpers and no
update/delete path (the PostgreSQL trigger is the real guard, §3.5).
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, null, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core.clock import utcnow
from app.ext.db.models import (
    Activity,
    CefrSnapshot,
    DailyPlan,
    ErrorNode,
    FsrsParameters,
    ProviderUsage,
    SessionInsight,
    SpokenCard,
    SpokenReviewLog,
    Utterance,
    VoiceSession,
    Word,
    WordDistractor,
    WordGameAnswer,
    WordGameSession,
    WordReviewLog,
)
from app.ext.srs.scheduler import FSRS_PARAMETER_COUNT

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 20
MAX_LIMIT = 200


class RepoError(RuntimeError):
    """Raised when a repository invariant cannot be satisfied."""


class RepoValidationError(ValueError):
    """Raised when a value would violate the canonical schema contract."""


def _instant(value: datetime | None) -> datetime:
    """Return ``value`` as an aware UTC instant (``None`` means *now*)."""
    if value is None:
        return utcnow()
    if value.tzinfo is None:
        logger.debug("naive datetime %r interpreted as UTC (ADR-006)", value)
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _limit(value: int | None, *, default: int = DEFAULT_LIMIT) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise RepoValidationError(f"limit must be an integer, got {value!r}")
    if value < 1:
        raise RepoValidationError(f"limit must be >= 1, got {value}")
    return min(value, MAX_LIMIT)


def _insert_construct(session: AsyncSession, model: type[Any]) -> Any:
    """Dialect-specific ``INSERT`` so both support ``ON CONFLICT`` on the same columns."""
    dialect = session.get_bind().dialect.name
    if dialect == "sqlite":
        return sqlite_insert(model)
    if dialect == "postgresql":
        return postgres_insert(model)
    raise RepoError(f"no upsert support for dialect {dialect!r}")


async def _one(session: AsyncSession, statement: Any, *, refresh: bool = False) -> Any:
    """Run a single-row select; ``refresh`` re-reads a row the identity map still caches.

    An ``ON CONFLICT`` statement is Core SQL: SQLAlchemy does not know that the ORM
    instance already in the session was updated, so an upsert must re-read it or it
    would return the pre-upsert values.
    """
    if refresh:
        statement = statement.execution_options(populate_existing=True)
    return (await session.execute(statement)).scalar_one_or_none()


# -- voice sessions and utterances ------------------------------------------------
async def create_voice_session(
    session: AsyncSession,
    *,
    user_id: int,
    kind: str,
    engine: str = "cascade",
    persona: str | None = None,
    scenario: str | None = None,
    upstream_conversation_id: str | None = None,
    audit_status: str = "pending",
    started_at: datetime | None = None,
) -> VoiceSession:
    """Insert one ``ep.voice_sessions`` row and return it (T3.3 entry point)."""
    row = VoiceSession(
        user_id=user_id,
        kind=kind,
        engine=engine,
        persona=persona,
        scenario=scenario,
        upstream_conversation_id=upstream_conversation_id,
        audit_status=audit_status,
        started_at=_instant(started_at),
    )
    session.add(row)
    await session.flush()
    return row


async def get_voice_session(
    session: AsyncSession, session_id: UUID, *, user_id: int | None = None
) -> VoiceSession | None:
    """Fetch a session, optionally enforcing ownership (``user_id``)."""
    row = await session.get(VoiceSession, session_id)
    if row is None or (user_id is not None and row.user_id != user_id):
        return None
    return row


async def end_voice_session(
    session: AsyncSession,
    session_id: UUID,
    *,
    ended_at: datetime | None = None,
    audit_status: str = "pending",
) -> VoiceSession | None:
    """Close a session; returns ``None`` when the id does not exist."""
    row = await session.get(VoiceSession, session_id)
    if row is None:
        return None
    row.ended_at = _instant(ended_at)
    row.audit_status = audit_status
    await session.flush()
    return row


async def list_voice_sessions(
    session: AsyncSession,
    user_id: int,
    *,
    limit: int | None = DEFAULT_LIMIT,
    kind: str | None = None,
) -> list[VoiceSession]:
    """Most recent sessions of one learner, newest first."""
    statement = select(VoiceSession).where(VoiceSession.user_id == user_id)
    if kind is not None:
        statement = statement.where(VoiceSession.kind == kind)
    statement = statement.order_by(VoiceSession.started_at.desc(), VoiceSession.id).limit(
        _limit(limit)
    )
    return list((await session.execute(statement)).scalars().all())


async def append_utterance(
    session: AsyncSession,
    *,
    session_id: UUID,
    user_id: int,
    turn_index: int,
    speaker: str,
    audio_s3_uri: str | None = None,
    duration_ms: int | None = None,
    transcript_stream: str | None = None,
    transcript_verbatim: str | None = None,
    words_json: Mapping[str, Any] | None = None,
    filler_count: int | None = None,
    wpm: float | None = None,
    articulation_rate: float | None = None,
    mean_length_run: float | None = None,
    long_pause_count: int | None = None,
    azure_capt_json: Mapping[str, Any] | None = None,
    speechace_json: Mapping[str, Any] | None = None,
    local_capt_json: Mapping[str, Any] | None = None,
    created_at: datetime | None = None,
) -> Utterance:
    """Insert one turn.  ``transcript_stream`` is display-only, never evidence (§3.5)."""
    row = Utterance(
        session_id=session_id,
        user_id=user_id,
        turn_index=turn_index,
        speaker=speaker,
        audio_s3_uri=audio_s3_uri,
        duration_ms=duration_ms,
        transcript_stream=transcript_stream,
        transcript_verbatim=transcript_verbatim,
        words_json=dict(words_json) if words_json is not None else None,
        filler_count=filler_count,
        wpm=wpm,
        articulation_rate=articulation_rate,
        mean_length_run=mean_length_run,
        long_pause_count=long_pause_count,
        azure_capt_json=dict(azure_capt_json) if azure_capt_json is not None else None,
        speechace_json=dict(speechace_json) if speechace_json is not None else None,
        local_capt_json=dict(local_capt_json) if local_capt_json is not None else None,
        created_at=_instant(created_at),
    )
    session.add(row)
    await session.flush()
    return row


async def list_utterances(
    session: AsyncSession, session_id: UUID, *, limit: int | None = None
) -> list[Utterance]:
    """Turns of one session in conversation order."""
    statement = (
        select(Utterance)
        .where(Utterance.session_id == session_id)
        .order_by(Utterance.turn_index.asc(), Utterance.created_at.asc(), Utterance.id)
    )
    if limit is not None:
        statement = statement.limit(_limit(limit))
    return list((await session.execute(statement)).scalars().all())


# -- error graph ------------------------------------------------------------------
async def upsert_error_node(
    session: AsyncSession,
    *,
    user_id: int,
    taxonomy: str,
    pattern_key: str,
    description: str,
    example_wrong: str | None = None,
    example_right: str | None = None,
    embedding: Sequence[float] | None = None,
    seen_at: datetime | None = None,
) -> ErrorNode:
    """Insert or refresh one PB→EN node, keyed by ``(user_id, taxonomy, pattern_key)``.

    A repeat increments ``recurrence_count``, refreshes ``description``/examples when
    they are provided and keeps the previous embedding (or example) when the new value
    is ``NULL`` — the graph never loses evidence because a later insight was thinner
    (§4.1/§4.2).
    """
    instant = _instant(seen_at)
    statement = _insert_construct(session, ErrorNode).values(
        user_id=user_id,
        taxonomy=taxonomy,
        pattern_key=pattern_key,
        description=description,
        example_wrong=example_wrong,
        example_right=example_right,
        # `JSON` persists `None` as the JSON null literal, which would defeat the
        # COALESCE below; `null()` keeps the column SQL-NULL on both dialects.
        embedding=list(embedding) if embedding is not None else null(),
        recurrence_count=1,
        ewma_mastery=0.0,
        first_seen_at=instant,
        last_seen_at=instant,
    )
    statement = statement.on_conflict_do_update(
        index_elements=[ErrorNode.user_id, ErrorNode.taxonomy, ErrorNode.pattern_key],
        set_={
            "description": statement.excluded.description,
            "example_wrong": func.coalesce(
                statement.excluded.example_wrong, ErrorNode.example_wrong
            ),
            "example_right": func.coalesce(
                statement.excluded.example_right, ErrorNode.example_right
            ),
            "embedding": func.coalesce(statement.excluded.embedding, ErrorNode.embedding),
            "last_seen_at": statement.excluded.last_seen_at,
            "recurrence_count": ErrorNode.recurrence_count + 1,
        },
    )
    await session.execute(statement)
    node = await _one(session, _error_node_statement(user_id, taxonomy, pattern_key), refresh=True)
    if node is None:  # pragma: no cover - the upsert just wrote it
        raise RepoError("error node upsert did not persist a row")
    return node


def _error_node_statement(user_id: int, taxonomy: str, pattern_key: str) -> Any:
    return select(ErrorNode).where(
        ErrorNode.user_id == user_id,
        ErrorNode.taxonomy == taxonomy,
        ErrorNode.pattern_key == pattern_key,
    )


async def get_error_node(
    session: AsyncSession, user_id: int, taxonomy: str, pattern_key: str
) -> ErrorNode | None:
    """Fetch the node identified by the canonical unique key."""
    return await _one(session, _error_node_statement(user_id, taxonomy, pattern_key))


async def list_error_nodes(
    session: AsyncSession,
    user_id: int,
    *,
    taxonomy: str | None = None,
    limit: int | None = None,
) -> list[ErrorNode]:
    """Nodes of one learner, most recently seen first."""
    statement = select(ErrorNode).where(ErrorNode.user_id == user_id)
    if taxonomy is not None:
        statement = statement.where(ErrorNode.taxonomy == taxonomy)
    statement = statement.order_by(ErrorNode.last_seen_at.desc(), ErrorNode.id)
    if limit is not None:
        statement = statement.limit(_limit(limit))
    return list((await session.execute(statement)).scalars().all())


async def set_error_node_mastery(
    session: AsyncSession, node_id: UUID, *, ewma_mastery: float
) -> ErrorNode | None:
    """Store the EWMA mastery of one node (``0 = fraco``, ``1 = dominado``)."""
    value = float(ewma_mastery)
    if not 0.0 <= value <= 1.0:
        raise RepoValidationError(f"ewma_mastery must be within 0..1, got {value}")
    node = await session.get(ErrorNode, node_id)
    if node is None:
        return None
    node.ewma_mastery = value
    await session.flush()
    return node


# -- spoken cards and reviews -----------------------------------------------------
async def create_spoken_card(
    session: AsyncSession,
    *,
    user_id: int,
    source: str,
    prompt_cue: str,
    target_sentence: str,
    error_node_id: UUID | None = None,
    source_session_id: UUID | None = None,
    register_casual: str | None = None,
    register_native: str | None = None,
    register_formal: str | None = None,
    target_ipa: str | None = None,
    reference_audio_url: str | None = None,
    pb_trap_tip: str | None = None,
    tags: Sequence[str] = (),
    status: str = "proposed",
    fsrs_state_json: Mapping[str, Any] | None = None,
    due_at: datetime | None = None,
    desired_retention: float | None = None,
    anki_note_id: int | None = None,
    created_at: datetime | None = None,
) -> SpokenCard:
    """Insert one ``ep.spoken_cards`` row (T3.5 creates, T3.2 schedules)."""
    row = SpokenCard(
        user_id=user_id,
        source=source,
        prompt_cue=prompt_cue,
        target_sentence=target_sentence,
        error_node_id=error_node_id,
        source_session_id=source_session_id,
        register_casual=register_casual,
        register_native=register_native,
        register_formal=register_formal,
        target_ipa=target_ipa,
        reference_audio_url=reference_audio_url,
        pb_trap_tip=pb_trap_tip,
        tags=list(tags),
        status=status,
        fsrs_state_json=dict(fsrs_state_json) if fsrs_state_json is not None else None,
        due_at=_instant(due_at) if due_at is not None else None,
        desired_retention=desired_retention,
        anki_note_id=anki_note_id,
        created_at=_instant(created_at),
    )
    session.add(row)
    await session.flush()
    return row


async def get_spoken_card(session: AsyncSession, card_id: UUID) -> SpokenCard | None:
    """Fetch one spoken card by id."""
    return await session.get(SpokenCard, card_id)


async def update_spoken_card_schedule(
    session: AsyncSession,
    card_id: UUID,
    *,
    fsrs_state_json: Mapping[str, Any] | None = None,
    due_at: datetime | None = None,
    status: str | None = None,
    desired_retention: float | None = None,
) -> SpokenCard | None:
    """Persist a new FSRS state/due date without touching the card content."""
    card = await session.get(SpokenCard, card_id)
    if card is None:
        return None
    if fsrs_state_json is not None:
        card.fsrs_state_json = dict(fsrs_state_json)
    if due_at is not None:
        card.due_at = _instant(due_at)
    if status is not None:
        card.status = status
    if desired_retention is not None:
        card.desired_retention = desired_retention
    await session.flush()
    return card


async def list_due_spoken_cards(
    session: AsyncSession,
    user_id: int,
    *,
    at: datetime | None = None,
    limit: int | None = DEFAULT_LIMIT,
) -> list[SpokenCard]:
    """Active cards whose ``due_at`` is not after ``at`` (default: now)."""
    instant = _instant(at)
    statement = (
        select(SpokenCard)
        .where(
            SpokenCard.user_id == user_id,
            SpokenCard.status == "active",
            SpokenCard.due_at.is_not(None),
            SpokenCard.due_at <= instant,
        )
        .order_by(SpokenCard.due_at.asc(), SpokenCard.id)
        .limit(_limit(limit))
    )
    return list((await session.execute(statement)).scalars().all())


async def append_spoken_review_log(
    session: AsyncSession,
    *,
    card_id: UUID,
    user_id: int,
    rating: int,
    mode: str,
    review_datetime_utc: datetime | None = None,
    pron_score: float | None = None,
    prosody_score: float | None = None,
    fluency_score: float | None = None,
    recall_latency_ms: int | None = None,
    heard_ipa: str | None = None,
    semantic_json: Mapping[str, Any] | None = None,
    is_override: bool = False,
    utterance_id: UUID | None = None,
) -> SpokenReviewLog:
    """Append one review (the FSRS input).  ``rating`` is ``1..4`` (§3.5)."""
    if not 1 <= int(rating) <= 4:
        raise RepoValidationError(f"rating must be within 1..4, got {rating}")
    row = SpokenReviewLog(
        card_id=card_id,
        user_id=user_id,
        rating=int(rating),
        mode=mode,
        review_datetime_utc=_instant(review_datetime_utc),
        pron_score=pron_score,
        prosody_score=prosody_score,
        fluency_score=fluency_score,
        recall_latency_ms=recall_latency_ms,
        heard_ipa=heard_ipa,
        semantic_json=dict(semantic_json) if semantic_json is not None else None,
        is_override=is_override,
        utterance_id=utterance_id,
    )
    session.add(row)
    await session.flush()
    return row


async def list_spoken_review_logs(
    session: AsyncSession, card_id: UUID, *, limit: int | None = None
) -> list[SpokenReviewLog]:
    """Reviews of one card in chronological order (oldest first, for FSRS replay)."""
    statement = (
        select(SpokenReviewLog)
        .where(SpokenReviewLog.card_id == card_id)
        .order_by(SpokenReviewLog.review_datetime_utc.asc(), SpokenReviewLog.id)
    )
    if limit is not None:
        statement = statement.limit(_limit(limit))
    return list((await session.execute(statement)).scalars().all())


# -- insight synthesis ------------------------------------------------------------
async def save_session_insight(
    session: AsyncSession,
    *,
    session_id: UUID,
    version: int,
    model: str,
    insights_json: Mapping[str, Any],
    created_at: datetime | None = None,
) -> SessionInsight:
    """Store (or replace) the insight document of one schema version (T3.5/T6.3)."""
    instant = _instant(created_at)
    statement = _insert_construct(session, SessionInsight).values(
        session_id=session_id,
        version=version,
        model=model,
        insights_json=dict(insights_json),
        created_at=instant,
    )
    statement = statement.on_conflict_do_update(
        index_elements=[SessionInsight.session_id, SessionInsight.version],
        set_={"model": statement.excluded.model, "insights_json": statement.excluded.insights_json},
    )
    await session.execute(statement)
    row = await _one(
        session, _session_insight_statement(session_id, version=version), refresh=True
    )
    if row is None:  # pragma: no cover - the upsert just wrote it
        raise RepoError("session insight upsert did not persist a row")
    return row


def _session_insight_statement(session_id: UUID, *, version: int | None) -> Any:
    statement = select(SessionInsight).where(SessionInsight.session_id == session_id)
    if version is not None:
        statement = statement.where(SessionInsight.version == version)
    return statement.order_by(SessionInsight.version.desc()).limit(1)


async def get_session_insight(
    session: AsyncSession, session_id: UUID, *, version: int | None = None
) -> SessionInsight | None:
    """The insight of ``version`` or, by default, the newest stored version."""
    return await _one(session, _session_insight_statement(session_id, version=version))


# -- activities -------------------------------------------------------------------
async def add_activity(
    session: AsyncSession,
    *,
    user_id: int,
    type: str,
    strand: str,
    title: str,
    why_pt: str,
    payload_json: Mapping[str, Any] | None = None,
    error_node_id: UUID | None = None,
    source_session_id: UUID | None = None,
    estimated_minutes: int = 5,
    status: str = "pending",
    due_on: date | None = None,
) -> Activity:
    """Insert one activity produced by the insight synthesizer (§4.3)."""
    row = Activity(
        user_id=user_id,
        type=type,
        strand=strand,
        title=title,
        why_pt=why_pt,
        payload_json=dict(payload_json) if payload_json is not None else {},
        error_node_id=error_node_id,
        source_session_id=source_session_id,
        estimated_minutes=estimated_minutes,
        status=status,
        due_on=due_on,
    )
    session.add(row)
    await session.flush()
    return row


async def list_activities(
    session: AsyncSession,
    user_id: int,
    *,
    status: str | None = None,
    due_on: date | None = None,
    limit: int | None = DEFAULT_LIMIT,
) -> list[Activity]:
    """Activities of one learner filtered by status and/or due date."""
    statement = select(Activity).where(Activity.user_id == user_id)
    if status is not None:
        statement = statement.where(Activity.status == status)
    if due_on is not None:
        statement = statement.where(Activity.due_on == due_on)
    statement = statement.order_by(Activity.due_on.asc().nulls_last(), Activity.id).limit(
        _limit(limit)
    )
    return list((await session.execute(statement)).scalars().all())


async def complete_activity(
    session: AsyncSession,
    activity_id: UUID,
    *,
    completed_at: datetime | None = None,
    result_json: Mapping[str, Any] | None = None,
) -> Activity | None:
    """Mark an activity ``done`` and store the result payload (§4.3)."""
    row = await session.get(Activity, activity_id)
    if row is None:
        return None
    row.status = "done"
    row.completed_at = _instant(completed_at)
    row.result_json = dict(result_json) if result_json is not None else None
    await session.flush()
    return row


# -- daily plans and CEFR snapshots -----------------------------------------------
async def upsert_daily_plan(
    session: AsyncSession,
    *,
    user_id: int,
    day: date,
    plan_json: Mapping[str, Any],
    adherence_json: Mapping[str, Any] | None = None,
) -> DailyPlan:
    """Insert or replace the plan of one UTC day (PK ``user_id, day``, §4.4)."""
    statement = _insert_construct(session, DailyPlan).values(
        user_id=user_id,
        day=day,
        plan_json=dict(plan_json),
        adherence_json=dict(adherence_json) if adherence_json is not None else null(),
    )
    statement = statement.on_conflict_do_update(
        index_elements=[DailyPlan.user_id, DailyPlan.day],
        set_={
            "plan_json": statement.excluded.plan_json,
            "adherence_json": func.coalesce(
                statement.excluded.adherence_json, DailyPlan.adherence_json
            ),
        },
    )
    await session.execute(statement)
    row = await session.get(DailyPlan, (user_id, day), populate_existing=True)
    if row is None:  # pragma: no cover - the upsert just wrote it
        raise RepoError("daily plan upsert did not persist a row")
    return row


async def get_daily_plan(session: AsyncSession, user_id: int, day: date) -> DailyPlan | None:
    """The plan of one learner/day."""
    return await session.get(DailyPlan, (user_id, day))


async def set_daily_plan_adherence(
    session: AsyncSession,
    user_id: int,
    day: date,
    adherence_json: Mapping[str, Any],
) -> DailyPlan | None:
    """Record the actual minutes per strand (the adherence half of §4.4)."""
    row = await session.get(DailyPlan, (user_id, day))
    if row is None:
        return None
    row.adherence_json = dict(adherence_json)
    await session.flush()
    return row


async def upsert_cefr_snapshot(
    session: AsyncSession,
    *,
    user_id: int,
    week_start: date,
    source: str,
    cefr_pron: str | None = None,
    cefr_fluency: str | None = None,
    cefr_grammar: str | None = None,
    cefr_vocab: str | None = None,
    cefr_coherence: str | None = None,
    pb_interference_index: float | None = None,
    filler_rate_per_100w: float | None = None,
    wpm: float | None = None,
    mean_length_run: float | None = None,
    fusion_audit_md: str | None = None,
    created_at: datetime | None = None,
) -> CefrSnapshot:
    """Insert or refresh the snapshot of one ISO week (T7.2)."""
    statement = _insert_construct(session, CefrSnapshot).values(
        user_id=user_id,
        week_start=week_start,
        source=source,
        cefr_pron=cefr_pron,
        cefr_fluency=cefr_fluency,
        cefr_grammar=cefr_grammar,
        cefr_vocab=cefr_vocab,
        cefr_coherence=cefr_coherence,
        pb_interference_index=pb_interference_index,
        filler_rate_per_100w=filler_rate_per_100w,
        wpm=wpm,
        mean_length_run=mean_length_run,
        fusion_audit_md=fusion_audit_md,
        created_at=_instant(created_at),
    )
    statement = statement.on_conflict_do_update(
        index_elements=[CefrSnapshot.user_id, CefrSnapshot.week_start],
        set_={
            "source": statement.excluded.source,
            "cefr_pron": func.coalesce(statement.excluded.cefr_pron, CefrSnapshot.cefr_pron),
            "cefr_fluency": func.coalesce(
                statement.excluded.cefr_fluency, CefrSnapshot.cefr_fluency
            ),
            "cefr_grammar": func.coalesce(
                statement.excluded.cefr_grammar, CefrSnapshot.cefr_grammar
            ),
            "cefr_vocab": func.coalesce(statement.excluded.cefr_vocab, CefrSnapshot.cefr_vocab),
            "cefr_coherence": func.coalesce(
                statement.excluded.cefr_coherence, CefrSnapshot.cefr_coherence
            ),
            "pb_interference_index": func.coalesce(
                statement.excluded.pb_interference_index, CefrSnapshot.pb_interference_index
            ),
            "filler_rate_per_100w": func.coalesce(
                statement.excluded.filler_rate_per_100w, CefrSnapshot.filler_rate_per_100w
            ),
            "wpm": func.coalesce(statement.excluded.wpm, CefrSnapshot.wpm),
            "mean_length_run": func.coalesce(
                statement.excluded.mean_length_run, CefrSnapshot.mean_length_run
            ),
            "fusion_audit_md": func.coalesce(
                statement.excluded.fusion_audit_md, CefrSnapshot.fusion_audit_md
            ),
        },
    )
    await session.execute(statement)
    row = await _one(
        session, _cefr_snapshot_statement(user_id, week_start), refresh=True
    )
    if row is None:  # pragma: no cover - the upsert just wrote it
        raise RepoError("cefr snapshot upsert did not persist a row")
    return row


def _cefr_snapshot_statement(user_id: int, week_start: date) -> Any:
    return select(CefrSnapshot).where(
        CefrSnapshot.user_id == user_id, CefrSnapshot.week_start == week_start
    )


async def get_cefr_snapshot(
    session: AsyncSession, user_id: int, week_start: date
) -> CefrSnapshot | None:
    """The snapshot of one learner/week."""
    return await _one(session, _cefr_snapshot_statement(user_id, week_start))


async def list_cefr_snapshots(
    session: AsyncSession, user_id: int, *, limit: int | None = DEFAULT_LIMIT
) -> list[CefrSnapshot]:
    """Snapshots of one learner, newest week first."""
    statement = (
        select(CefrSnapshot)
        .where(CefrSnapshot.user_id == user_id)
        .order_by(CefrSnapshot.week_start.desc())
        .limit(_limit(limit))
    )
    return list((await session.execute(statement)).scalars().all())


# -- FSRS parameters --------------------------------------------------------------
def _fsrs_weights(values: object) -> list[float]:
    """Validate the canonical FSRS-6 array before it reaches the JSON column.

    ``ep.fsrs_parameters.params`` is the **21-weight array** of ROADMAP §3.5
    ("21 pesos FSRS-6"), the same shape :func:`app.ext.srs.scheduler.
    load_active_parameters` reads back; a mapping or a short/long list can never be
    persisted, so the round trip cannot drift (issue #19).
    """
    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
        raise RepoValidationError(
            f"params must be a list of {FSRS_PARAMETER_COUNT} FSRS-6 weights, got "
            f"{type(values).__name__}; ep.fsrs_parameters.params is a JSON array"
        )
    if len(values) != FSRS_PARAMETER_COUNT:
        raise RepoValidationError(
            f"params must hold {FSRS_PARAMETER_COUNT} weights (FSRS-6), got {len(values)}"
        )
    weights: list[float] = []
    for index, value in enumerate(values):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise RepoValidationError(f"params[{index}] is not a number: {value!r}")
        number = float(value)
        if not math.isfinite(number):
            raise RepoValidationError(f"params[{index}] is not finite: {value!r}")
        weights.append(number)
    return weights


async def save_fsrs_parameters(
    session: AsyncSession,
    *,
    user_id: int,
    params: Sequence[float],
    n_reviews: int,
    preset: str = "spoken",
    log_loss: float | None = None,
    is_active: bool = True,
    created_at: datetime | None = None,
) -> FsrsParameters:
    """Version the optimizer output and optionally activate it (T8.1).

    ``params`` is the canonical 21-weight FSRS-6 array, stored as a JSON **list**
    and read back by :func:`app.ext.srs.scheduler.load_active_parameters`; a
    mapping is refused instead of silently breaking the scheduling read path.
    """
    weights = _fsrs_weights(params)
    if is_active:
        previous = await get_active_fsrs_parameters(session, user_id, preset)
        if previous is not None:
            previous.is_active = False
            await session.flush()
    row = FsrsParameters(
        user_id=user_id,
        preset=preset,
        params=list(weights),
        log_loss=log_loss,
        n_reviews=n_reviews,
        is_active=is_active,
        created_at=_instant(created_at),
    )
    session.add(row)
    await session.flush()
    return row


async def get_active_fsrs_parameters(
    session: AsyncSession, user_id: int, preset: str = "spoken"
) -> FsrsParameters | None:
    """The active parameter set of one preset (``spoken`` or ``words``)."""
    statement = (
        select(FsrsParameters)
        .where(
            FsrsParameters.user_id == user_id,
            FsrsParameters.preset == preset,
            FsrsParameters.is_active.is_(True),
        )
        .order_by(FsrsParameters.created_at.desc(), FsrsParameters.id.desc())
        .limit(1)
    )
    return (await session.execute(statement)).scalar_one_or_none()


# -- word bank and word game ------------------------------------------------------
async def create_word(
    session: AsyncSession,
    *,
    user_id: int,
    term: str,
    term_norm: str,
    pos: str | None = None,
    ipa: str | None = None,
    translation_main: str | None = None,
    translations_accepted: Sequence[str] = (),
    homophones: Sequence[str] = (),
    example_en: str | None = None,
    example_pt: str | None = None,
    false_friend_note: str | None = None,
    audio_json: Sequence[Mapping[str, Any]] | None = None,
    source: str = "manual",
    source_ref: str | None = None,
    status: str = "enriching",
    fsrs_state_json: Mapping[str, Any] | None = None,
    due_at: datetime | None = None,
    created_at: datetime | None = None,
) -> Word:
    """Insert one vocabulary item; the unique key ``(user_id, term_norm)`` is the dedup."""
    row = Word(
        user_id=user_id,
        term=term,
        term_norm=term_norm,
        pos=pos,
        ipa=ipa,
        translation_main=translation_main,
        translations_accepted=list(translations_accepted),
        homophones=list(homophones),
        example_en=example_en,
        example_pt=example_pt,
        false_friend_note=false_friend_note,
        audio_json=[dict(entry) for entry in audio_json] if audio_json is not None else None,
        source=source,
        source_ref=source_ref,
        status=status,
        fsrs_state_json=dict(fsrs_state_json) if fsrs_state_json is not None else None,
        due_at=_instant(due_at) if due_at is not None else None,
        created_at=_instant(created_at),
    )
    session.add(row)
    await session.flush()
    return row


async def get_word(session: AsyncSession, word_id: UUID) -> Word | None:
    """Fetch one word by id."""
    return await session.get(Word, word_id)


async def get_word_by_norm(
    session: AsyncSession, user_id: int, term_norm: str
) -> Word | None:
    """Fetch the word of one learner by its normalised term (dedup key)."""
    statement = select(Word).where(Word.user_id == user_id, Word.term_norm == term_norm)
    return (await session.execute(statement)).scalar_one_or_none()


async def update_word(
    session: AsyncSession,
    word_id: UUID,
    **fields: Any,
) -> Word | None:
    """Update the enrichment fields of a word; unknown columns are rejected."""
    row = await session.get(Word, word_id)
    if row is None:
        return None
    allowed = {
        "term",
        "pos",
        "ipa",
        "translation_main",
        "translations_accepted",
        "homophones",
        "example_en",
        "example_pt",
        "false_friend_note",
        "audio_json",
        "source",
        "source_ref",
        "status",
        "fsrs_state_json",
        "due_at",
    }
    unknown = set(fields) - allowed
    if unknown:
        raise RepoValidationError(f"unknown word fields: {sorted(unknown)}")
    for name, value in fields.items():
        if name == "due_at" and value is not None:
            value = _instant(value)
        setattr(row, name, value)
    await session.flush()
    return row


async def list_due_words(
    session: AsyncSession,
    user_id: int,
    *,
    at: datetime | None = None,
    limit: int | None = DEFAULT_LIMIT,
) -> list[Word]:
    """Words due for review, status ``ready`` only (the game never shows drafts)."""
    instant = _instant(at)
    statement = (
        select(Word)
        .where(
            Word.user_id == user_id,
            Word.status == "ready",
            Word.due_at.is_not(None),
            Word.due_at <= instant,
        )
        .order_by(Word.due_at.asc(), Word.id)
        .limit(_limit(limit))
    )
    return list((await session.execute(statement)).scalars().all())


@dataclass(frozen=True, slots=True)
class DistractorInput:
    """One validated wrong option of the listening game (§4.5)."""

    step: str
    option_text: str
    kind: str
    similarity: float | None = None
    validated: bool = False


async def add_word_distractors(
    session: AsyncSession, word_id: UUID, options: Sequence[DistractorInput]
) -> list[WordDistractor]:
    """Insert the distractor set of one word (duplicates surface as ``IntegrityError``)."""
    rows = [
        WordDistractor(
            word_id=word_id,
            step=option.step,
            option_text=option.option_text,
            kind=option.kind,
            similarity=option.similarity,
            validated=option.validated,
        )
        for option in options
    ]
    session.add_all(rows)
    await session.flush()
    return rows


async def create_word_game_session(
    session: AsyncSession,
    *,
    user_id: int,
    mode: str,
    started_at: datetime | None = None,
) -> WordGameSession:
    """Open one run of the listening game (T4.6)."""
    row = WordGameSession(user_id=user_id, mode=mode, started_at=_instant(started_at))
    session.add(row)
    await session.flush()
    return row


async def finish_word_game_session(
    session: AsyncSession,
    session_id: UUID,
    *,
    words_seen: int,
    words_correct: int,
    best_streak: int,
    median_rt_ms: int | None = None,
    ended_at: datetime | None = None,
) -> WordGameSession | None:
    """Close a game session and store its aggregate counters."""
    row = await session.get(WordGameSession, session_id)
    if row is None:
        return None
    row.words_seen = words_seen
    row.words_correct = words_correct
    row.best_streak = best_streak
    row.median_rt_ms = median_rt_ms
    row.ended_at = _instant(ended_at)
    await session.flush()
    return row


async def append_word_game_answer(
    session: AsyncSession,
    *,
    session_id: UUID,
    word_id: UUID,
    step: str,
    options_json: Mapping[str, Any] | None = None,
    chosen: str | None = None,
    is_correct: bool | None = None,
    rt_ms: int | None = None,
    replays: int = 0,
    voice: str | None = None,
    audio_s3_uri: str | None = None,
    capt_json: Mapping[str, Any] | None = None,
    answered_at: datetime | None = None,
) -> WordGameAnswer:
    """Append one answered step (append-only table, §3.5)."""
    row = WordGameAnswer(
        session_id=session_id,
        word_id=word_id,
        step=step,
        options_json=dict(options_json) if options_json is not None else None,
        chosen=chosen,
        is_correct=is_correct,
        rt_ms=rt_ms,
        replays=replays,
        voice=voice,
        audio_s3_uri=audio_s3_uri,
        capt_json=dict(capt_json) if capt_json is not None else None,
        answered_at=_instant(answered_at),
    )
    session.add(row)
    await session.flush()
    return row


async def append_word_review_log(
    session: AsyncSession,
    *,
    word_id: UUID,
    user_id: int,
    rating: int,
    mode: str,
    review_datetime_utc: datetime | None = None,
    session_id: UUID | None = None,
) -> WordReviewLog:
    """Append one review of the ``words`` FSRS preset (append-only, §4.5)."""
    if not 1 <= int(rating) <= 4:
        raise RepoValidationError(f"rating must be within 1..4, got {rating}")
    row = WordReviewLog(
        word_id=word_id,
        user_id=user_id,
        rating=int(rating),
        mode=mode,
        session_id=session_id,
        review_datetime_utc=_instant(review_datetime_utc),
    )
    session.add(row)
    await session.flush()
    return row


# -- provider usage (read side; T2.3 owns the writer) -----------------------------
async def provider_usage_rows(
    session: AsyncSession,
    *,
    since: datetime,
    until: datetime,
    provider: str | None = None,
    session_id: UUID | None = None,
    limit: int | None = MAX_LIMIT,
) -> list[ProviderUsage]:
    """Usage rows of a UTC window, oldest first (writes belong to T2.3 telemetry)."""
    statement = select(ProviderUsage).where(
        ProviderUsage.ts >= _instant(since), ProviderUsage.ts <= _instant(until)
    )
    if provider is not None:
        statement = statement.where(ProviderUsage.provider == provider)
    if session_id is not None:
        statement = statement.where(ProviderUsage.session_id == session_id)
    statement = statement.order_by(ProviderUsage.ts.asc(), ProviderUsage.id).limit(_limit(limit))
    return list((await session.execute(statement)).scalars().all())


async def provider_usage_totals(
    session: AsyncSession, *, since: datetime, until: datetime
) -> dict[str, float]:
    """``unit -> quantity`` and ``cost_usd`` totals of a UTC window."""
    statement = (
        select(ProviderUsage.unit, func.sum(ProviderUsage.qty), func.sum(ProviderUsage.cost_usd))
        .where(ProviderUsage.ts >= _instant(since), ProviderUsage.ts <= _instant(until))
        .group_by(ProviderUsage.unit)
    )
    totals: dict[str, float] = {}
    cost = 0.0
    for unit, quantity, window_cost in (await session.execute(statement)).all():
        totals[str(unit)] = float(quantity or 0)
        cost += float(window_cost or 0)
    totals["cost_usd"] = cost
    return totals


__all__ = [
    "DEFAULT_LIMIT",
    "DistractorInput",
    "MAX_LIMIT",
    "RepoError",
    "RepoValidationError",
    "add_activity",
    "add_word_distractors",
    "append_spoken_review_log",
    "append_utterance",
    "append_word_game_answer",
    "append_word_review_log",
    "complete_activity",
    "create_spoken_card",
    "create_voice_session",
    "create_word",
    "create_word_game_session",
    "end_voice_session",
    "finish_word_game_session",
    "get_active_fsrs_parameters",
    "get_cefr_snapshot",
    "get_daily_plan",
    "get_error_node",
    "get_session_insight",
    "get_spoken_card",
    "get_voice_session",
    "get_word",
    "get_word_by_norm",
    "list_activities",
    "list_cefr_snapshots",
    "list_due_spoken_cards",
    "list_due_words",
    "list_error_nodes",
    "list_spoken_review_logs",
    "list_utterances",
    "list_voice_sessions",
    "provider_usage_rows",
    "provider_usage_totals",
    "save_fsrs_parameters",
    "save_session_insight",
    "set_daily_plan_adherence",
    "set_error_node_mastery",
    "update_spoken_card_schedule",
    "update_word",
    "upsert_cefr_snapshot",
    "upsert_daily_plan",
    "upsert_error_node",
]

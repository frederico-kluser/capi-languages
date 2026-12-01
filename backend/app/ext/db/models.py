"""SQLAlchemy models for the ``ep`` schema (ROADMAP §3.5, canonical SQL).

The canonical DDL in ``packages/contracts/sql/ep_schema.sql`` stays the source of
truth: the Alembic migration is generated from it (T2.2) and a test compares
``pg_dump --schema-only -n ep`` with that block (ADR-007).

Three PostgreSQL-only constructs are intentionally **not** modelled here:

* ``error_nodes.embedding`` HNSW index — created by the migration;
* ``error_nodes.fts`` generated ``tsvector`` — the hybrid search queries it with
  raw SQL so SQLite tests keep working;
* append-only triggers on the review logs — created by the migration.

The tables themselves are modelled with dialect-portable types so the whole
extension can be exercised on SQLite (see :mod:`app.ext.db.types`).
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.ext.db.types import (
    BigIntPK,
    EmbeddingType,
    JSONType,
    TextArray,
    TimestampTZ,
    UUIDType,
)

EP_SCHEMA = "ep"


class ExtBase(DeclarativeBase):
    """Declarative base for our tables (separate from the upstream ``Base``)."""


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUIDType, primary_key=True, default=uuid.uuid4)


class VoiceSession(ExtBase):
    """``ep.voice_sessions`` — one conversation/role-play/review/drill session."""

    __tablename__ = "voice_sessions"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('conversation','roleplay','four_three_two','review','drill',"
            "'human_upload','episode')",
            name="voice_sessions_kind_check",
        ),
        CheckConstraint(
            "engine IN ('cascade','realtime','text','none')",
            name="voice_sessions_engine_check",
        ),
        CheckConstraint(
            "audit_status IN ('pending','partial','complete','timeout')",
            name="voice_sessions_audit_status_check",
        ),
        {"schema": EP_SCHEMA},
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    upstream_conversation_id: Mapped[str | None] = mapped_column(String, nullable=True)
    kind: Mapped[str] = mapped_column(String, nullable=False)
    engine: Mapped[str] = mapped_column(String, nullable=False, default="cascade")
    persona: Mapped[str | None] = mapped_column(String, nullable=True)
    scenario: Mapped[str | None] = mapped_column(String, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        TimestampTZ, nullable=False, server_default=func.now()
    )
    ended_at: Mapped[datetime | None] = mapped_column(TimestampTZ, nullable=True)
    audit_status: Mapped[str] = mapped_column(String, nullable=False, default="pending")


class Utterance(ExtBase):
    """``ep.utterances`` — one turn; the *only* source of evidence for insights."""

    __tablename__ = "utterances"
    __table_args__ = (
        CheckConstraint(
            "speaker IN ('learner','tutor','other')", name="utterances_speaker_check"
        ),
        UniqueConstraint(
            "session_id", "turn_index", "speaker", name="utterances_turn_unique"
        ),
        {"schema": EP_SCHEMA},
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("ep.voice_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    turn_index: Mapped[int] = mapped_column(Integer, nullable=False)
    speaker: Mapped[str] = mapped_column(String, nullable=False)
    audio_s3_uri: Mapped[str | None] = mapped_column(String, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: Dialogue STT output — display only, never evidence (principle P4).
    transcript_stream: Mapped[str | None] = mapped_column(String, nullable=True)
    #: AssemblyAI verbatim (disfluencies kept) — the evidence (T4.2).
    transcript_verbatim: Mapped[str | None] = mapped_column(String, nullable=True)
    words_json: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    filler_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    wpm: Mapped[float | None] = mapped_column(Numeric(6, 2), nullable=True)
    articulation_rate: Mapped[float | None] = mapped_column(Numeric(6, 2), nullable=True)
    mean_length_run: Mapped[float | None] = mapped_column(Numeric(6, 2), nullable=True)
    long_pause_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    azure_capt_json: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    speechace_json: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    local_capt_json: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TimestampTZ, nullable=False, server_default=func.now()
    )


TAXONOMY_KEYS = (
    "pb_epenthesis",
    "pb_palatalization",
    "vowel_collapse",
    "stress_timing",
    "pro_drop_syntax",
    "passive_overlap",
    "collocation_gap",
    "pragmatic_hedging",
)


class ErrorNode(ExtBase):
    """``ep.error_nodes`` — the PB→EN error graph node."""

    __tablename__ = "error_nodes"
    __table_args__ = (
        CheckConstraint(
            "taxonomy IN ('pb_epenthesis','pb_palatalization','vowel_collapse','stress_timing',"
            "'pro_drop_syntax','passive_overlap','collocation_gap','pragmatic_hedging')",
            name="error_nodes_taxonomy_check",
        ),
        UniqueConstraint(
            "user_id", "taxonomy", "pattern_key", name="error_nodes_pattern_unique"
        ),
        {"schema": EP_SCHEMA},
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    taxonomy: Mapped[str] = mapped_column(String, nullable=False)
    pattern_key: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str] = mapped_column(String, nullable=False)
    example_wrong: Mapped[str | None] = mapped_column(String, nullable=True)
    example_right: Mapped[str | None] = mapped_column(String, nullable=True)
    recurrence_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    #: 0 = weak, 1 = mastered (updated by reviews and spontaneous use).
    ewma_mastery: Mapped[float] = mapped_column(Numeric(4, 3), nullable=False, default=0.0)
    embedding: Mapped[list[float] | None] = mapped_column(EmbeddingType, nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(
        TimestampTZ, nullable=False, server_default=func.now()
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        TimestampTZ, nullable=False, server_default=func.now()
    )


class SpokenCard(ExtBase):
    """``ep.spoken_cards`` — a spoken FSRS card (situational cue → target sentence)."""

    __tablename__ = "spoken_cards"
    __table_args__ = (
        CheckConstraint(
            "source IN ('insight','mining','manual','human_session')",
            name="spoken_cards_source_check",
        ),
        CheckConstraint(
            "status IN ('proposed','active','suspended','archived')",
            name="spoken_cards_status_check",
        ),
        Index("spoken_cards_due_idx", "user_id", "status", "due_at"),
        {"schema": EP_SCHEMA},
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    error_node_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("ep.error_nodes.id", ondelete="SET NULL"), nullable=True
    )
    source: Mapped[str] = mapped_column(String, nullable=False)
    source_session_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("ep.voice_sessions.id", ondelete="SET NULL"), nullable=True
    )
    prompt_cue: Mapped[str] = mapped_column(String, nullable=False)
    target_sentence: Mapped[str] = mapped_column(String, nullable=False)
    register_casual: Mapped[str | None] = mapped_column(String, nullable=True)
    register_native: Mapped[str | None] = mapped_column(String, nullable=True)
    register_formal: Mapped[str | None] = mapped_column(String, nullable=True)
    target_ipa: Mapped[str | None] = mapped_column(String, nullable=True)
    reference_audio_url: Mapped[str | None] = mapped_column(String, nullable=True)
    pb_trap_tip: Mapped[str | None] = mapped_column(String, nullable=True)
    tags: Mapped[list[str]] = mapped_column(TextArray, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String, nullable=False, default="proposed")
    fsrs_state_json: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    due_at: Mapped[datetime | None] = mapped_column(TimestampTZ, nullable=True)
    desired_retention: Mapped[float] = mapped_column(
        Numeric(4, 3), nullable=False, default=0.90
    )
    anki_note_id: Mapped[int | None] = mapped_column(BigIntPK, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TimestampTZ, nullable=False, server_default=func.now()
    )


class SpokenReviewLog(ExtBase):
    """``ep.spoken_review_logs`` — append-only FSRS review log for spoken cards."""

    __tablename__ = "spoken_review_logs"
    __table_args__ = (
        CheckConstraint("rating BETWEEN 1 AND 4", name="spoken_review_logs_rating_check"),
        CheckConstraint(
            "mode IN ('active_drill','shadowing_take','spontaneous_live','anki_mobile')",
            name="spoken_review_logs_mode_check",
        ),
        Index("spoken_review_logs_card_idx", "card_id", "review_datetime_utc"),
        {"schema": EP_SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigIntPK, Identity(), primary_key=True)
    card_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("ep.spoken_cards.id"), nullable=False
    )
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    rating: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    mode: Mapped[str] = mapped_column(String, nullable=False)
    pron_score: Mapped[float | None] = mapped_column(Numeric(6, 2), nullable=True)
    prosody_score: Mapped[float | None] = mapped_column(Numeric(6, 2), nullable=True)
    fluency_score: Mapped[float | None] = mapped_column(Numeric(6, 2), nullable=True)
    recall_latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    heard_ipa: Mapped[str | None] = mapped_column(String, nullable=True)
    semantic_json: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    is_override: Mapped[bool] = mapped_column(nullable=False, default=False)
    utterance_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("ep.utterances.id"), nullable=True
    )
    review_datetime_utc: Mapped[datetime] = mapped_column(TimestampTZ, nullable=False)


class SessionInsight(ExtBase):
    """``ep.session_insights`` — synthesizer output, one row per schema version."""

    __tablename__ = "session_insights"
    __table_args__ = (
        UniqueConstraint("session_id", "version", name="session_insights_version_unique"),
        {"schema": EP_SCHEMA},
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("ep.voice_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    version: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    model: Mapped[str] = mapped_column(String, nullable=False)
    insights_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TimestampTZ, nullable=False, server_default=func.now()
    )


class Activity(ExtBase):
    """``ep.activities`` — a concrete training activity inside one strand."""

    __tablename__ = "activities"
    __table_args__ = (
        CheckConstraint(
            "type IN ('minimal_pairs','shadowing','self_repair_drill','chunk_drill',"
            "'register_rewrite','pragmatics_roleplay','four_three_two','mining','word_game')",
            name="activities_type_check",
        ),
        CheckConstraint(
            "strand IN ('input','study','fluency','output')", name="activities_strand_check"
        ),
        CheckConstraint(
            "status IN ('pending','scheduled','done','skipped')",
            name="activities_status_check",
        ),
        {"schema": EP_SCHEMA},
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    type: Mapped[str] = mapped_column(String, nullable=False)
    strand: Mapped[str] = mapped_column(String, nullable=False)
    title: Mapped[str] = mapped_column(String, nullable=False)
    why_pt: Mapped[str] = mapped_column(String, nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, nullable=False, default=dict
    )
    error_node_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("ep.error_nodes.id", ondelete="SET NULL"), nullable=True
    )
    source_session_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("ep.voice_sessions.id", ondelete="SET NULL"), nullable=True
    )
    estimated_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    status: Mapped[str] = mapped_column(String, nullable=False, default="pending")
    due_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(TimestampTZ, nullable=True)
    result_json: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)


class DailyPlan(ExtBase):
    """``ep.daily_plans`` — the 60-minute Four Strands plan and its adherence."""

    __tablename__ = "daily_plans"
    __table_args__ = {"schema": EP_SCHEMA}

    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    plan_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    adherence_json: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)


class CefrSnapshot(ExtBase):
    """``ep.cefr_snapshots`` — weekly CEFR sub-scores and PB→EN interference."""

    __tablename__ = "cefr_snapshots"
    __table_args__ = (
        CheckConstraint(
            "source IN ('speechace','rubric')", name="cefr_snapshots_source_check"
        ),
        UniqueConstraint("user_id", "week_start", name="cefr_snapshots_week_unique"),
        {"schema": EP_SCHEMA},
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    week_start: Mapped[date] = mapped_column(Date, nullable=False)
    cefr_pron: Mapped[str | None] = mapped_column(String, nullable=True)
    cefr_fluency: Mapped[str | None] = mapped_column(String, nullable=True)
    cefr_grammar: Mapped[str | None] = mapped_column(String, nullable=True)
    cefr_vocab: Mapped[str | None] = mapped_column(String, nullable=True)
    cefr_coherence: Mapped[str | None] = mapped_column(String, nullable=True)
    pb_interference_index: Mapped[float | None] = mapped_column(Numeric(6, 4), nullable=True)
    filler_rate_per_100w: Mapped[float | None] = mapped_column(Numeric(6, 2), nullable=True)
    wpm: Mapped[float | None] = mapped_column(Numeric(6, 2), nullable=True)
    mean_length_run: Mapped[float | None] = mapped_column(Numeric(6, 2), nullable=True)
    source: Mapped[str] = mapped_column(String, nullable=False)
    fusion_audit_md: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TimestampTZ, nullable=False, server_default=func.now()
    )


class FsrsParameters(ExtBase):
    """``ep.fsrs_parameters`` — versioned FSRS-6 weights per preset (T8.1)."""

    __tablename__ = "fsrs_parameters"
    __table_args__ = (
        CheckConstraint("preset IN ('spoken','words')", name="fsrs_parameters_preset_check"),
        {"schema": EP_SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigIntPK, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    preset: Mapped[str] = mapped_column(String, nullable=False, default="spoken")
    params: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    log_loss: Mapped[float | None] = mapped_column(Numeric(8, 5), nullable=True)
    n_reviews: Mapped[int] = mapped_column(Integer, nullable=False)
    is_active: Mapped[bool] = mapped_column(nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        TimestampTZ, nullable=False, server_default=func.now()
    )


class Word(ExtBase):
    """``ep.words`` — one vocabulary item in the learner's bank (§4.5)."""

    __tablename__ = "words"
    __table_args__ = (
        CheckConstraint(
            "source IN ('manual','insight','mining','import')", name="words_source_check"
        ),
        CheckConstraint(
            "status IN ('enriching','needs_review','ready','suspended','archived','error')",
            name="words_status_check",
        ),
        UniqueConstraint("user_id", "term_norm", name="words_term_unique"),
        Index("words_due_idx", "user_id", "status", "due_at"),
        {"schema": EP_SCHEMA},
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    term: Mapped[str] = mapped_column(String, nullable=False)
    term_norm: Mapped[str] = mapped_column(String, nullable=False)
    pos: Mapped[str | None] = mapped_column(String, nullable=True)
    ipa: Mapped[str | None] = mapped_column(String, nullable=True)
    translation_main: Mapped[str | None] = mapped_column(String, nullable=True)
    translations_accepted: Mapped[list[str]] = mapped_column(
        TextArray, nullable=False, default=list
    )
    homophones: Mapped[list[str]] = mapped_column(TextArray, nullable=False, default=list)
    example_en: Mapped[str | None] = mapped_column(String, nullable=True)
    example_pt: Mapped[str | None] = mapped_column(String, nullable=True)
    false_friend_note: Mapped[str | None] = mapped_column(String, nullable=True)
    audio_json: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONType, nullable=True)
    source: Mapped[str] = mapped_column(String, nullable=False, default="manual")
    source_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    status: Mapped[str] = mapped_column(String, nullable=False, default="enriching")
    fsrs_state_json: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    due_at: Mapped[datetime | None] = mapped_column(TimestampTZ, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TimestampTZ, nullable=False, server_default=func.now()
    )


class WordDistractor(ExtBase):
    """``ep.word_distractors`` — validated wrong options for the listening game."""

    __tablename__ = "word_distractors"
    __table_args__ = (
        CheckConstraint("step IN ('listen','translate')", name="word_distractors_step_check"),
        CheckConstraint(
            "kind IN ('minimal_pair','phonetic_neighbor','orthographic_neighbor','user_bank',"
            "'false_friend','semantic_neighbor','distractor_translation')",
            name="word_distractors_kind_check",
        ),
        UniqueConstraint("word_id", "step", "option_text", name="word_distractors_unique"),
        {"schema": EP_SCHEMA},
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    word_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("ep.words.id", ondelete="CASCADE"), nullable=False
    )
    step: Mapped[str] = mapped_column(String, nullable=False)
    option_text: Mapped[str] = mapped_column(String, nullable=False)
    kind: Mapped[str] = mapped_column(String, nullable=False)
    similarity: Mapped[float | None] = mapped_column(Numeric(4, 3), nullable=True)
    validated: Mapped[bool] = mapped_column(nullable=False, default=False)
    reported_ambiguous: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class WordGameSession(ExtBase):
    """``ep.word_game_sessions`` — one run of the listening game."""

    __tablename__ = "word_game_sessions"
    __table_args__ = (
        CheckConstraint(
            "mode IN ('endless','time_attack_60','time_attack_120')",
            name="word_game_sessions_mode_check",
        ),
        {"schema": EP_SCHEMA},
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    mode: Mapped[str] = mapped_column(String, nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        TimestampTZ, nullable=False, server_default=func.now()
    )
    ended_at: Mapped[datetime | None] = mapped_column(TimestampTZ, nullable=True)
    words_seen: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    words_correct: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    best_streak: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    median_rt_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)


class WordGameAnswer(ExtBase):
    """``ep.word_game_answers`` — append-only row per answered step."""

    __tablename__ = "word_game_answers"
    __table_args__ = (
        CheckConstraint(
            "step IN ('listen','translate','pronounce')", name="word_game_answers_step_check"
        ),
        {"schema": EP_SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigIntPK, Identity(), primary_key=True)
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType,
        ForeignKey("ep.word_game_sessions.id"),
        nullable=False,
        index=True,
    )
    word_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("ep.words.id"), nullable=False
    )
    step: Mapped[str] = mapped_column(String, nullable=False)
    #: Options as displayed + index of the right one + seed (kept server-side).
    options_json: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    chosen: Mapped[str | None] = mapped_column(String, nullable=True)
    is_correct: Mapped[bool | None] = mapped_column(nullable=True)
    rt_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    replays: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    voice: Mapped[str | None] = mapped_column(String, nullable=True)
    audio_s3_uri: Mapped[str | None] = mapped_column(String, nullable=True)
    capt_json: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    answered_at: Mapped[datetime] = mapped_column(
        TimestampTZ, nullable=False, server_default=func.now()
    )


class WordReviewLog(ExtBase):
    """``ep.word_review_logs`` — append-only FSRS input for the ``words`` preset."""

    __tablename__ = "word_review_logs"
    __table_args__ = (
        CheckConstraint("rating BETWEEN 1 AND 4", name="word_review_logs_rating_check"),
        CheckConstraint(
            "mode IN ('game_due','game_new','game_free','spontaneous_live')",
            name="word_review_logs_mode_check",
        ),
        Index("word_review_logs_word_idx", "word_id", "review_datetime_utc"),
        {"schema": EP_SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigIntPK, Identity(), primary_key=True)
    word_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("ep.words.id"), nullable=False
    )
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    rating: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    mode: Mapped[str] = mapped_column(String, nullable=False)
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("ep.word_game_sessions.id"), nullable=True
    )
    review_datetime_utc: Mapped[datetime] = mapped_column(TimestampTZ, nullable=False)


class ProviderUsage(ExtBase):
    """``ep.provider_usage`` — one row per paid provider call (T2.3)."""

    __tablename__ = "provider_usage"
    __table_args__ = (Index("provider_usage_ts_idx", "ts"), {"schema": EP_SCHEMA})

    id: Mapped[int] = mapped_column(BigIntPK, Identity(), primary_key=True)
    ts: Mapped[datetime] = mapped_column(
        TimestampTZ, nullable=False, server_default=func.now(), index=True
    )
    provider: Mapped[str] = mapped_column(String, nullable=False)
    model: Mapped[str] = mapped_column(String, nullable=False)
    profile: Mapped[str] = mapped_column(String, nullable=False)
    #: tokens_in | tokens_out | audio_seconds | characters | units_15s
    unit: Mapped[str] = mapped_column(String, nullable=False)
    qty: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    session_id: Mapped[uuid.UUID | None] = mapped_column(UUIDType, nullable=True)
    meta: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)


__all__ = [
    "Activity",
    "CefrSnapshot",
    "DailyPlan",
    "EP_SCHEMA",
    "ErrorNode",
    "ExtBase",
    "FsrsParameters",
    "ProviderUsage",
    "SessionInsight",
    "SpokenCard",
    "SpokenReviewLog",
    "TAXONOMY_KEYS",
    "Utterance",
    "VoiceSession",
    "Word",
    "WordDistractor",
    "WordGameAnswer",
    "WordGameSession",
    "WordReviewLog",
]

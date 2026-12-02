"""Typed document of the human-tutor dossier (ROADMAP §7 T7.5).

The dossier is one JSON object backed exclusively by persisted evidence.  Every
claim carries an ``evidence`` list with the ``session_id``/``utterance_id`` (or
``error_node_id``/``card_id``) it comes from, which is what lets the Markdown/text
renderers cite instead of assert.  Pronunciation is only present when the platform
**measured** it (principle P3): an empty ``pronunciation.findings`` list means "not
measured", never "no problem".

These models double as the response models of ``api/dossier.py`` and as the cache
envelope of :mod:`app.ext.integrations.dossier.store`.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

#: Version of the document shape; a cached dossier of another version is ignored.
SCHEMA_VERSION = 1


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PeriodOut(_Base):
    kind: Literal["week", "month"]
    key: str
    start: str
    end: str


class EvidenceRefOut(_Base):
    """One literal anchor of a claim (the ``session``/``utterance`` pair)."""

    session_id: str
    utterance_id: str | None = None
    quote: str = ""
    session_started_at: str | None = None
    turn_index: int | None = None
    error_node_id: str | None = None
    card_id: str | None = None


class FossilErrorOut(_Base):
    """One persistent error of the graph (the ``5 erros fósseis`` of T7.5)."""

    rank: int = Field(ge=1)
    error_node_id: str
    taxonomy: str
    pattern_key: str
    description: str
    recurrence_count: int = Field(ge=0)
    ewma_mastery: float = Field(ge=0, le=1)
    first_seen_at: str | None = None
    last_seen_at: str | None = None
    persistence_days: int = Field(ge=0)
    score: float = Field(ge=0)
    example_right: str | None = None
    evidence: list[EvidenceRefOut] = Field(default_factory=list)


class AudioClipOut(_Base):
    """One **real** audio excerpt: an utterance of the learner with stored audio."""

    clip_id: int = Field(ge=1)
    session_id: str
    utterance_id: str
    quote: str
    duration_ms: int | None = None
    audio_url: str | None = None


class PronunciationFindingOut(_Base):
    """A measured deviation, copied from the CAPT evidence (never inferred)."""

    taxonomy: str
    word: str
    expected_ipa: str
    heard_ipa: str
    score: float = Field(ge=0, le=100)
    engine: str
    utterance_id: str
    session_id: str | None = None


class PronunciationOut(_Base):
    measured: bool = False
    engines: list[str] = Field(default_factory=list)
    measured_turns: int = Field(default=0, ge=0)
    findings: list[PronunciationFindingOut] = Field(default_factory=list)
    #: Median overall scores per measured key, per engine (``{"azure": {...}}``).
    overall: dict[str, dict[str, float]] = Field(default_factory=dict)


class FluencyPointOut(_Base):
    week_start: str
    wpm: float | None = None
    fillers_per_100w: float | None = None
    mean_length_run: float | None = None
    cefr_fluency: str | None = None


class FluencyWeekOut(_Base):
    sessions: int = Field(default=0, ge=0)
    learner_turns: int = Field(default=0, ge=0)
    words: int = Field(default=0, ge=0)
    wpm: float | None = None
    fillers_per_100w: float | None = None
    mean_length_run: float | None = None
    long_pauses: int | None = None


class FluencyOut(_Base):
    week: FluencyWeekOut = Field(default_factory=FluencyWeekOut)
    points: list[FluencyPointOut] = Field(default_factory=list)
    direction: Literal["improving", "stable", "worsening", "insufficient_data"] = (
        "insufficient_data"
    )
    #: First → last movement of the snapshots; empty when there are fewer than two.
    delta: dict[str, float] = Field(default_factory=dict)


class PragmaticTargetOut(_Base):
    taxonomy: str
    pattern_key: str
    target_pt: str
    error_node_id: str | None = None
    evidence: list[EvidenceRefOut] = Field(default_factory=list)


class PracticeSuggestionOut(_Base):
    title_pt: str
    why_pt: str
    activity_type: str
    strand: str
    minutes: int = Field(default=5, ge=1, le=60)
    error_node_id: str | None = None
    pattern_key: str | None = None
    evidence: list[EvidenceRefOut] = Field(default_factory=list)


class ToastmastersScriptOut(_Base):
    """A 5–7 min Pathways speech scaffold built from the learner's own patterns."""

    title_pt: str
    duration_min: list[int] = Field(default_factory=lambda: [5, 7])
    themes: list[str] = Field(default_factory=list)
    outline: list[dict[str, Any]] = Field(default_factory=list)
    delivery_focus: list[str] = Field(default_factory=list)


class EpisodenTopicOut(_Base):
    topic_pt: str
    minutes: int = Field(default=7, ge=1, le=20)
    pattern_key: str | None = None
    error_node_id: str | None = None
    evidence: list[EvidenceRefOut] = Field(default_factory=list)


class ScriptsOut(_Base):
    toastmasters: ToastmastersScriptOut | None = None
    episoden: list[EpisodenTopicOut] = Field(default_factory=list)


class PrivacyOut(_Base):
    """What the export includes and, explicitly, what it never includes."""

    included: list[str] = Field(default_factory=list)
    excluded: list[str] = Field(default_factory=list)


class DossierOut(_Base):
    """The dossier itself (the JSON export of T7.5)."""

    schema_version: int = SCHEMA_VERSION
    period: PeriodOut
    generated_for: dict[str, str] = Field(default_factory=dict)
    summary_pt: str
    fossil_errors: list[FossilErrorOut] = Field(default_factory=list)
    audio_clips: list[AudioClipOut] = Field(default_factory=list)
    pronunciation: PronunciationOut = Field(default_factory=PronunciationOut)
    fluency: FluencyOut = Field(default_factory=FluencyOut)
    pragmatic_targets: list[PragmaticTargetOut] = Field(default_factory=list)
    practice_suggestions: list[PracticeSuggestionOut] = Field(default_factory=list)
    questions_for_tutor: list[str] = Field(default_factory=list)
    scripts: ScriptsOut = Field(default_factory=ScriptsOut)
    privacy: PrivacyOut = Field(default_factory=PrivacyOut)


class DossierResponse(_Base):
    """Answer of ``POST /dossier`` and of the cached ``GET`` routes."""

    period_key: str
    generated_at: str
    cache_hit: bool = False
    dossier: DossierOut
    markdown: str
    text: str


class DossierExportFormat(BaseModel):
    """Allowed ``format`` values of the export route (documents the query)."""

    format: Literal["markdown", "text", "json"] = "markdown"


__all__ = [
    "SCHEMA_VERSION",
    "AudioClipOut",
    "DossierExportFormat",
    "DossierOut",
    "DossierResponse",
    "EpisodenTopicOut",
    "EvidenceRefOut",
    "FluencyOut",
    "FluencyPointOut",
    "FluencyWeekOut",
    "FossilErrorOut",
    "PeriodOut",
    "PracticeSuggestionOut",
    "PragmaticTargetOut",
    "PrivacyOut",
    "PronunciationFindingOut",
    "PronunciationOut",
    "ScriptsOut",
    "ToastmastersScriptOut",
]

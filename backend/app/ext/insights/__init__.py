"""Insights synthesizers v1/v2: conversation → error graph → cards + activities.

Layout (ROADMAP §4, §7 T3.5 and T6.3):

* :mod:`app.ext.insights.evidence` — the evidence payload: verbatim transcript by
  ``utterance_id``, learner profile, the 10 most similar ``error_nodes``, the
  taxonomy and the taxonomy→activity map, plus the measured fluency metrics;
* :mod:`app.ext.insights.synthesizer` — the single ``structured()`` call on the
  ``diagnostic_frontier`` profile with the Appendix A.3 prompt and the
  ``session_insights`` JSON Schema, parsed into the generated Pydantic model;
* :mod:`app.ext.insights.acoustic` — the read side of the CAPT measurement: the
  persisted ``azure_capt_json``/``speechace_json``/``local_capt_json`` payloads,
  validated against ``content/schemas/acoustic_evidence.json`` and indexed for the
  anchor lookup of every pronunciation finding (v2);
* :mod:`app.ext.insights.mastery` — the dynamic ``ewma_mastery``: reviews (including
  spontaneous use) and observed failures move the nodes; the configured ceiling
  excludes mastered nodes from reinjection;
* :mod:`app.ext.insights.validate` — the evidence validator: every citation is
  checked against the persisted verbatim and unsupported findings are dropped
  (v1 has no acoustic evidence, so ``pronunciation_findings`` is always empty; v2
  keeps only findings that copy a measured deviation);
* :mod:`app.ext.insights.postprocess` — idempotent upsert of ``error_nodes``
  (deduplicated by similarity inside a taxonomy), ``spoken_cards``,
  ``activities`` and ``session_insights``, then ``insights.ready`` and
  ``card.created``;
* :mod:`app.ext.insights.worker` — the ``session.ended`` consumer (v1, group
  ``insights``) and the ``session.audit_complete`` consumer (v2, group
  ``insights_v2``) registered in ``app.ext.workers.__main__``.

The pipeline is injected everywhere (router, audio, database session, prompt), so
the suite never reaches a provider, a bucket or a real clock.
"""

from __future__ import annotations

from app.ext.insights.acoustic import (
    ACOUSTIC_TAXONOMY_KEYS,
    AcousticDeviation,
    AcousticIndex,
    AcousticUtterance,
    load_acoustic_evidence,
)
from app.ext.insights.contracts import (
    insight_limits,
    insights_schema,
    session_insights_model,
)
from app.ext.insights.errors import (
    InsightsConfigError,
    InsightsError,
    InsightsEvidenceError,
    InsightsSynthesisError,
    InsightsValidationError,
)
from app.ext.insights.evidence import (
    DEFAULT_PROFILE,
    ErrorNodeEvidence,
    EvidenceBundle,
    LearnerProfile,
    UtteranceEvidence,
    build_evidence,
    compute_fluency_metrics,
    normalise_text,
    rank_error_nodes,
    session_has_learner_evidence,
)
from app.ext.insights.mastery import (
    DEFAULT_MASTERED_THRESHOLD,
    MasteryChange,
    apply_review_mastery,
    is_mastered,
    mastered_threshold,
    refresh_mastery_for_session,
    review_target,
)
from app.ext.insights.postprocess import (
    INSIGHTS_VERSION,
    INSIGHTS_VERSION_V2,
    ApplyResult,
    apply_insights,
    publish_card_created,
    publish_insights_ready,
    publish_result,
    resolve_version,
)
from app.ext.insights.synthesizer import (
    DIAGNOSTIC_PROFILE,
    MULTIMODAL_ADDENDUM,
    SynthesisOutcome,
    build_messages,
    default_system_prompt,
    synthesize,
    v2_prompt,
)
from app.ext.insights.validate import (
    ACOUSTIC_TAXONOMIES,
    DEFAULT_MAX_PRONUNCIATION_FINDINGS,
    PHONETIC_ACTIVITY_TYPES,
    TEXT_TAXONOMIES,
    DroppedFinding,
    ValidationReport,
    max_pronunciation_findings,
    quote_in,
    validate_insights,
)
from app.ext.insights.worker import (
    EVENTS,
    EVENTS_V2,
    GROUP,
    GROUP_V2,
    VERSION_V1,
    VERSION_V2,
    SessionOutcome,
    handle,
    handle_v2,
    process_session,
    process_session_v2,
)

__all__ = [
    "ACOUSTIC_TAXONOMIES",
    "ACOUSTIC_TAXONOMY_KEYS",
    "DEFAULT_PROFILE",
    "DEFAULT_MASTERED_THRESHOLD",
    "DEFAULT_MAX_PRONUNCIATION_FINDINGS",
    "DIAGNOSTIC_PROFILE",
    "EVENTS",
    "EVENTS_V2",
    "GROUP",
    "GROUP_V2",
    "INSIGHTS_VERSION",
    "INSIGHTS_VERSION_V2",
    "MULTIMODAL_ADDENDUM",
    "PHONETIC_ACTIVITY_TYPES",
    "TEXT_TAXONOMIES",
    "VERSION_V1",
    "VERSION_V2",
    "AcousticDeviation",
    "AcousticIndex",
    "AcousticUtterance",
    "ApplyResult",
    "DroppedFinding",
    "ErrorNodeEvidence",
    "EvidenceBundle",
    "InsightsConfigError",
    "InsightsError",
    "InsightsEvidenceError",
    "InsightsSynthesisError",
    "InsightsValidationError",
    "LearnerProfile",
    "MasteryChange",
    "SessionOutcome",
    "SynthesisOutcome",
    "UtteranceEvidence",
    "ValidationReport",
    "apply_insights",
    "apply_review_mastery",
    "build_evidence",
    "build_messages",
    "compute_fluency_metrics",
    "default_system_prompt",
    "handle",
    "handle_v2",
    "insight_limits",
    "insights_schema",
    "is_mastered",
    "load_acoustic_evidence",
    "mastered_threshold",
    "max_pronunciation_findings",
    "normalise_text",
    "process_session",
    "process_session_v2",
    "publish_card_created",
    "publish_insights_ready",
    "publish_result",
    "quote_in",
    "rank_error_nodes",
    "refresh_mastery_for_session",
    "resolve_version",
    "review_target",
    "session_has_learner_evidence",
    "session_insights_model",
    "synthesize",
    "v2_prompt",
    "validate_insights",
]

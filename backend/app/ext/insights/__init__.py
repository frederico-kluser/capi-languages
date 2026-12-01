"""Insights synthesizer v1: conversation → error graph → cards + activities (T3.5).

Layout (ROADMAP §4, §7 T3.5):

* :mod:`app.ext.insights.evidence` — the evidence payload: verbatim transcript by
  ``utterance_id``, learner profile, the 10 most similar ``error_nodes``, the
  taxonomy and the taxonomy→activity map, plus the measured fluency metrics;
* :mod:`app.ext.insights.synthesizer` — the single ``structured()`` call on the
  ``diagnostic_frontier`` profile with the Appendix A.3 prompt and the
  ``session_insights`` JSON Schema, parsed into the generated Pydantic model;
* :mod:`app.ext.insights.validate` — the evidence validator: every citation is
  checked against the persisted verbatim and unsupported findings are dropped
  (v1 has no acoustic evidence, so ``pronunciation_findings`` is always empty);
* :mod:`app.ext.insights.postprocess` — idempotent upsert of ``error_nodes``
  (deduplicated by similarity inside a taxonomy), ``spoken_cards``,
  ``activities`` and ``session_insights``, then ``insights.ready`` and
  ``card.created``;
* :mod:`app.ext.insights.worker` — the ``session.ended`` consumer registered as the
  ``insights`` group in ``app.ext.workers.__main__``.

The pipeline is injected everywhere (router, audio, database session, prompt), so
the suite never reaches a provider, a bucket or a real clock.
"""

from __future__ import annotations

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
)
from app.ext.insights.postprocess import (
    INSIGHTS_VERSION,
    ApplyResult,
    apply_insights,
    publish_card_created,
    publish_insights_ready,
    publish_result,
)
from app.ext.insights.synthesizer import (
    DIAGNOSTIC_PROFILE,
    SynthesisOutcome,
    build_messages,
    synthesize,
)
from app.ext.insights.validate import (
    ACOUSTIC_TAXONOMIES,
    TEXT_TAXONOMIES,
    DroppedFinding,
    ValidationReport,
    quote_in,
    validate_insights,
)
from app.ext.insights.worker import EVENTS, GROUP, SessionOutcome, handle, process_session

__all__ = [
    "ACOUSTIC_TAXONOMIES",
    "DEFAULT_PROFILE",
    "DIAGNOSTIC_PROFILE",
    "EVENTS",
    "GROUP",
    "INSIGHTS_VERSION",
    "TEXT_TAXONOMIES",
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
    "SessionOutcome",
    "SynthesisOutcome",
    "UtteranceEvidence",
    "ValidationReport",
    "apply_insights",
    "build_evidence",
    "build_messages",
    "compute_fluency_metrics",
    "handle",
    "insight_limits",
    "insights_schema",
    "normalise_text",
    "process_session",
    "publish_card_created",
    "publish_insights_ready",
    "publish_result",
    "quote_in",
    "rank_error_nodes",
    "session_insights_model",
    "synthesize",
    "validate_insights",
]

"""Typed failures of the insights synthesizer (ROADMAP §4.1, §7 T3.5).

The worker consumes ``session.ended`` and must distinguish three families, because
the event bus reacts differently to each:

* :class:`InsightsConfigError` — a canonical file or key is missing (a deployment
  problem, §3.6/§3.8). Retrying the event will not fix it; it is logged and the
  envelope goes to the dead-letter stream after ``max_attempts``.
* :class:`InsightsEvidenceError` — the session cannot be used as evidence (missing
  session, no verbatim turn). The worker skips it instead of failing forever.
* :class:`InsightsSynthesisError` — the model answered with something that is not
  a ``session_insights`` document. Nothing is written: no partial insights.

``InsightsValidationError`` is the "should not happen" guard of the validator: the
cleaned document failed to re-validate, which is a bug here, never a model error.
"""

from __future__ import annotations

from app.ext.core.config import ConfigError


class InsightsError(RuntimeError):
    """Base class for insights failures."""


class InsightsConfigError(InsightsError, ConfigError):
    """A canonical contract (JSON Schema, generated model, YAML key) is unusable."""


class InsightsEvidenceError(InsightsError, LookupError):
    """The evidence payload cannot be built from the persisted session."""


class InsightsSynthesisError(InsightsError):
    """The provider answer is not a valid ``SessionInsights`` document."""


class InsightsValidationError(InsightsError):
    """The validator produced a document that no longer satisfies the contract."""


__all__ = [
    "InsightsConfigError",
    "InsightsError",
    "InsightsEvidenceError",
    "InsightsSynthesisError",
    "InsightsValidationError",
]

"""Typed errors of the human-conversation loop (ROADMAP §7 T7.5).

A human session is a *real* conversation the learner had outside the app (italki,
Toastmasters, Episoden, a recorded meeting).  The ingest path validates it before
anything is written: consent is mandatory, the transcript has to be well formed and
an uploaded recording has to be the audit format (ADR-006).  Each class maps to one
HTTP status in ``api/human.py``.
"""

from __future__ import annotations

from app.ext.core.config import ConfigError


class HumanSessionError(RuntimeError):
    """Base class of every human-conversation failure."""


class HumanConsentError(HumanSessionError):
    """The upload did not carry the required consent confirmation."""


class HumanPayloadError(HumanSessionError):
    """The form, transcript or recording is missing or malformed."""


class HumanNotFoundError(HumanSessionError):
    """The human session does not exist (or belongs to another learner)."""


class HumanIngestError(HumanSessionError):
    """The asynchronous ingestion of a recording could not produce turns."""


class HumanProviderError(HumanIngestError):
    """The diarisation/transcription provider failed (retry-friendly)."""


class HumanConfigError(HumanSessionError, ConfigError):
    """The human-conversation pipeline is misconfigured."""


__all__ = [
    "HumanConfigError",
    "HumanConsentError",
    "HumanIngestError",
    "HumanNotFoundError",
    "HumanPayloadError",
    "HumanProviderError",
    "HumanSessionError",
]

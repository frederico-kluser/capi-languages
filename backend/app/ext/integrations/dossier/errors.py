"""Typed errors of the human-tutor dossier (ROADMAP §7 T7.5).

The dossier is a read-only artefact: every failure here means the artefact would
be wrong or incomplete, never that the learner lost data.  The API module maps
each class to one HTTP status, so a caller always gets an actionable answer.
"""

from __future__ import annotations

from app.ext.core.config import ConfigError


class DossierError(RuntimeError):
    """Base class of every dossier failure."""


class DossierConfigError(DossierError, ConfigError):
    """The dossier configuration is missing or malformed."""


class DossierNotFoundError(DossierError):
    """No dossier was generated for the requested period (yet)."""


class DossierEvidenceError(DossierError):
    """The persisted evidence cannot back a dossier claim."""


__all__ = [
    "DossierConfigError",
    "DossierError",
    "DossierEvidenceError",
    "DossierNotFoundError",
]

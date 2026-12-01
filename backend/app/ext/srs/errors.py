"""Error taxonomy of the SRS service (ROADMAP §7 T3.2).

The service never lets a provider or SQLAlchemy exception escape as the only
signal: every failure mode of the review path has a named error, so the HTTP
layer (T4.3) can map it to a status code without parsing messages.

The hierarchy keeps the two families distinguishable:

* :class:`SrsConfigError` is a :class:`~app.ext.core.config.ConfigError`, i.e. a
  missing or malformed canonical key — a deployment problem (ROADMAP §3.6);
* the remaining errors are request/state problems (a bad rating, a frozen card).
"""

from __future__ import annotations

from app.ext.core.config import ConfigError


class SrsError(RuntimeError):
    """Base class for SRS failures that are not configuration problems."""


class SrsConfigError(SrsError, ConfigError):
    """A canonical key is missing or malformed (ROADMAP §3.6, §3.9)."""


class InvalidRatingError(SrsError, ValueError):
    """``rating`` is not the 1–4 integer of FSRS (Again/Hard/Good/Easy)."""


class InvalidModeError(SrsError, ValueError):
    """``mode`` is not one of the four modes of ``ep.spoken_review_logs``."""


class InvalidMetricError(SrsError, ValueError):
    """A review metric does not fit its column (the log is append-only)."""


class InvalidTimestampError(SrsError, ValueError):
    """A timestamp is not a timezone-aware UTC instant (ADR-006)."""


class CardNotFoundError(SrsError, LookupError):
    """The card does not exist, or it does not belong to the requesting user."""


class CardNotReviewableError(SrsError):
    """The card is ``suspended`` or ``archived``: its state must stay untouched."""


class CardStateError(SrsError, ValueError):
    """``fsrs_state_json`` or ``desired_retention`` cannot be interpreted."""


__all__ = [
    "CardNotFoundError",
    "CardNotReviewableError",
    "CardStateError",
    "InvalidMetricError",
    "InvalidModeError",
    "InvalidRatingError",
    "InvalidTimestampError",
    "SrsConfigError",
    "SrsError",
]

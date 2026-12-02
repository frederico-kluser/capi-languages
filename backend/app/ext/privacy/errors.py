"""Typed failures of the audio privacy/retention surface (ROADMAP §7 T9.2).

The HTTP layer maps these onto the documented error contract; the worker and the
CLI log them without inventing counts.  Nothing here ever carries a credential.
"""

from __future__ import annotations


class PrivacyError(RuntimeError):
    """Base of the audio privacy failures."""


class PrivacyStoreError(PrivacyError):
    """The object store could not list or delete an object (retryable)."""


class PrivacyConfigurationError(PrivacyError):
    """The retention policy cannot be resolved (e.g. a non-positive window)."""


__all__ = [
    "PrivacyConfigurationError",
    "PrivacyError",
    "PrivacyStoreError",
]

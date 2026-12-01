"""Typed failures of the verbatim track (ROADMAP T4.2, §3.4 step 5).

Every failure mode the worker or the upload route can hit has a class here, so
callers can tell "retry is useless" (configuration, bad audio) from "retry may
work" (provider 5xx, timeout) instead of matching strings.  Nothing in this
module stores or logs learner content.
"""

from __future__ import annotations


class VerbatimError(RuntimeError):
    """Base class of the verbatim track."""


class VerbatimConfigurationError(VerbatimError):
    """The provider is not configured (missing ``ASSEMBLYAI_API_KEY``)."""


class VerbatimProviderError(VerbatimError):
    """AssemblyAI answered with an error or an unusable transcript."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class VerbatimAuthError(VerbatimProviderError):
    """The API key was rejected (401/403) — a configuration error, never retried."""


class VerbatimRateLimitError(VerbatimProviderError):
    """The provider asked for back-off (429).  The bus retry is the right answer."""


class VerbatimTimeoutError(VerbatimProviderError):
    """The transcript did not complete inside the polling budget."""


class VerbatimAudioError(VerbatimError):
    """The bytes are not the ADR-006 audit format (WAV PCM16, 16 kHz, mono)."""


class VerbatimAudioTooLargeError(VerbatimAudioError):
    """The upload is larger than :data:`app.ext.verbatim.storage.MAX_WAV_BYTES`."""


class VerbatimStorageError(VerbatimError):
    """The object store rejected the read or the write of the turn audio."""


class VerbatimNotFoundError(VerbatimError):
    """The event points at an utterance that no longer exists."""


__all__ = [
    "VerbatimAudioError",
    "VerbatimAudioTooLargeError",
    "VerbatimAuthError",
    "VerbatimConfigurationError",
    "VerbatimError",
    "VerbatimNotFoundError",
    "VerbatimProviderError",
    "VerbatimRateLimitError",
    "VerbatimStorageError",
    "VerbatimTimeoutError",
]

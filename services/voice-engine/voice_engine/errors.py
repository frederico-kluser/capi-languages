"""Typed errors of the voice-engine (ROADMAP T3.3).

Every failure the worker can hit has a class here, so the entrypoint can decide
between logging and crashing, and the tests can assert the *kind* of failure
instead of matching strings.
"""

from __future__ import annotations


class VoiceEngineError(RuntimeError):
    """Base class of every voice-engine failure."""


class EngineDependencyError(VoiceEngineError):
    """Pipecat, LiveKit or a provider SDK is not installed.

    Raised by the real adapters (:mod:`voice_engine.pipecat_adapters`,
    :mod:`voice_engine.livekit_transport`) when the optional wheel is missing.
    The message names the file to install: ``services/voice-engine/requirements.txt``.
    """


class BackendError(VoiceEngineError):
    """The backend ``/internal`` API answered with an error or is unreachable."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class SessionNotFound(BackendError):
    """``/internal`` does not know the session (wrong id or already purged)."""


class SessionEnded(BackendError):
    """The session is already closed: the worker must stop, not retry."""


class BackendAuthError(BackendError):
    """``EP_SERVICE_TOKEN`` was rejected (401) — a configuration error."""


class ContextIntegrityError(VoiceEngineError):
    """The static prefix changed during a session (KV-cache contract, T2.1)."""


class PipelineError(VoiceEngineError):
    """The pipeline could not produce a turn (invalid state, dead transport)."""


__all__ = [
    "BackendAuthError",
    "BackendError",
    "ContextIntegrityError",
    "EngineDependencyError",
    "PipelineError",
    "SessionEnded",
    "SessionNotFound",
    "VoiceEngineError",
]

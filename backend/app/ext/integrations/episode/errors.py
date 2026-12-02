"""Typed failures of the daily audio episode (ROADMAP §7 T7.4).

The job of the morning is a *nice to have*: a failed episode must never corrupt
an existing one, resurrect a stale artifact or silently spend money.  Every
failure therefore has a type, the API maps it to an HTTP status and the worker
logs it per learner and carries on with the next one.
"""

from __future__ import annotations


class EpisodeError(RuntimeError):
    """Base class of every episode failure."""


class EpisodeConfigError(EpisodeError):
    """``config/flags.yaml['episode']`` / ``EP_EPISODE_*`` cannot be satisfied."""


class EpisodeDisabledError(EpisodeError):
    """The episode job is switched off (``EP_EPISODE_ENABLED=false``)."""


class EpisodeNotFoundError(EpisodeError):
    """There is no stored episode for that learner/day."""


class EpisodeScriptError(EpisodeError):
    """The script could not be produced or does not satisfy its grounding rules."""


class EpisodeAudioError(EpisodeError):
    """The two-voice audio could not be synthesised or assembled."""


class EpisodeStorageError(EpisodeError):
    """The object store refused to persist or read an episode artifact."""


class InvalidNotesError(EpisodeError):
    """The "notas do dia" payload is missing or too long."""


__all__ = [
    "EpisodeAudioError",
    "EpisodeConfigError",
    "EpisodeDisabledError",
    "EpisodeError",
    "EpisodeNotFoundError",
    "EpisodeScriptError",
    "EpisodeStorageError",
    "InvalidNotesError",
]

"""Error taxonomy of the Anki bridge (ROADMAP §7 T7.3).

The bridge talks to a process that is not under our control (Anki, or the
headless ``anki-connect-server``), so the failure modes are separated the way
the rest of the extension separates them:

* :class:`AnkiConfigError` is a :class:`~app.ext.core.config.ConfigError` — a
  missing or malformed canonical key, i.e. a deployment problem;
* :class:`AnkiConnectionError` — after the configured retries nothing answered;
* :class:`AnkiProtocolError` — something answered, but not the AnkiConnect
  contract (HTTP status, invalid JSON, unsupported API version);
* :class:`AnkiActionError` — AnkiConnect answered ``{"error": "..."}``: the
  request was understood and refused (missing deck, note type, null result);
* the remaining errors are request/state problems of our own domain.

Every message is **actionable**: it names the configured URL, the action and
what to do next (ROADMAP preâmbulo rule 5, §6.3 "erros acionáveis").
"""

from __future__ import annotations

from app.ext.core.config import ConfigError


class AnkiError(RuntimeError):
    """Base class for every failure of the Anki bridge."""


class AnkiConfigError(AnkiError, ConfigError):
    """A canonical key of the bridge is missing or malformed (ROADMAP §3.6)."""


class AnkiDisabledError(AnkiError):
    """The bridge is switched off (``EP_ANKI_ENABLED=false``)."""


class AnkiConnectionError(AnkiError):
    """AnkiConnect did not answer after every configured attempt."""


class AnkiProtocolError(AnkiError):
    """The endpoint answered, but not with the AnkiConnect API contract."""


class AnkiActionError(AnkiError):
    """AnkiConnect understood the request and refused it (``error`` non-null)."""


class AnkiCardNotFoundError(AnkiError, LookupError):
    """The spoken card does not exist, or it belongs to another learner."""


class AnkiCardNotExportableError(AnkiError):
    """Only an ``active`` card is mirrored (ROADMAP §7 T7.3)."""


class MiningPayloadError(AnkiError, ValueError):
    """The asbplayer sentence-mining payload cannot be parsed."""


__all__ = [
    "AnkiActionError",
    "AnkiCardNotFoundError",
    "AnkiCardNotExportableError",
    "AnkiConfigError",
    "AnkiConnectionError",
    "AnkiDisabledError",
    "AnkiError",
    "AnkiProtocolError",
    "MiningPayloadError",
]

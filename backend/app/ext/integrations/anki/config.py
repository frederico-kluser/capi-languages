"""Configuration of the Anki bridge (ROADMAP §3.6, §3.9, §7 T7.3).

The canonical source is ``config/flags.yaml`` (generated from ROADMAP §3.6) with
the ``EP_ANKI_*`` environment variables as the deployment override, exactly like
``active_profile()``: the environment wins when it was set explicitly, the
canonical YAML wins over the code defaults, and the defaults only keep the
service importable in a checkout whose generated config predates the block.

The bridge is **off by default**.  Talking to a local port is harmless, but an
implicit integration that silently creates decks would be a surprising side
effect of starting the backend; enabling it is an explicit opt-in (``enabled``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import urlsplit

from app.ext.core import config as ext_config
from app.ext.core.settings import ExtSettings, get_settings
from app.ext.integrations.anki.errors import AnkiConfigError, AnkiDisabledError

#: Code defaults; they only apply until the canonical blocks are updated.
DEFAULT_BASE_URL = "http://127.0.0.1:8765"
DEFAULT_NOTE_TYPE = "EP Spoken Card"
DEFAULT_DECK = "English::Spoken"
DEFAULT_MINING_DECK = "English::Mining"
DEFAULT_VOCAB_DECK = "English::Vocabulary"
DEFAULT_TIMEOUT_S = 10.0
DEFAULT_MAX_RETRIES = 2

#: AnkiConnect API version this client speaks (``version`` action, §7 T7.3).
API_VERSION = 6

#: Oldest API version whose actions the bridge needs (``createModel``,
#: ``getReviewsOfCards``).  An older add-on must be upgraded.
MIN_API_VERSION = 6

#: Largest ``notesInfo`` batch: AnkiConnect handles more, but one request per
#: hundred notes keeps a bad response cheap to retry.
NOTE_INFO_CHUNK = 100

#: Environment names of the fields the flags block may also set.
ENV_FIELDS: Mapping[str, str] = {
    "enabled": "EP_ANKI_ENABLED",
    "base_url": "EP_ANKI_BASE_URL",
    "note_type": "EP_ANKI_NOTE_TYPE",
    "deck": "EP_ANKI_DECK",
    "mining_deck": "EP_ANKI_MINING_DECK",
    "vocab_deck": "EP_ANKI_VOCAB_DECK",
    "export_on_create": "EP_ANKI_EXPORT_ON_CREATE",
    "import_reviews": "EP_ANKI_IMPORT_REVIEWS",
    "timeout_s": "EP_ANKI_TIMEOUT_S",
    "max_retries": "EP_ANKI_MAX_RETRIES",
}

_CONFIG_LOCATION = "config/flags.yaml['anki']"


@dataclass(frozen=True, slots=True)
class AnkiConfig:
    """Resolved configuration of the Anki bridge."""

    enabled: bool = False
    base_url: str = DEFAULT_BASE_URL
    api_key: str = ""
    note_type: str = DEFAULT_NOTE_TYPE
    deck: str = DEFAULT_DECK
    mining_deck: str = DEFAULT_MINING_DECK
    vocab_deck: str = DEFAULT_VOCAB_DECK
    export_on_create: bool = True
    import_reviews: bool = True
    timeout_s: float = DEFAULT_TIMEOUT_S
    max_retries: int = DEFAULT_MAX_RETRIES

    @property
    def is_local(self) -> bool:
        """True when the configured endpoint is a loopback address."""
        host = urlsplit(self.base_url).hostname or ""
        return host in {"127.0.0.1", "localhost", "::1", "host.docker.internal"}

    def require_enabled(self) -> AnkiConfig:
        """Return ``self``, or raise the actionable "bridge is off" error."""
        if not self.enabled:
            raise AnkiDisabledError(
                "the Anki bridge is disabled: set EP_ANKI_ENABLED=true (or the "
                f"{_CONFIG_LOCATION}.enabled flag) and restart the backend"
            )
        return self

    def with_overrides(self, **changes: Any) -> AnkiConfig:
        """A copy with explicit changes (tests, CLI overrides)."""
        return replace(self, **changes)


def _locate(key: str) -> str:
    return f"{ENV_FIELDS[key]} / {_CONFIG_LOCATION}['{key}']"


def _as_bool(value: object, key: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in {"true", "false"}:
        return value.strip().lower() == "true"
    raise AnkiConfigError(f"{_locate(key)} must be a boolean, got {value!r}")


def _as_text(value: object, key: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise AnkiConfigError(f"{_locate(key)} must be a string, got {value!r}")
    text = value.strip()
    if not text and not allow_empty:
        raise AnkiConfigError(f"{_locate(key)} cannot be empty")
    return text


def _as_url(value: object, key: str = "base_url") -> str:
    text = _as_text(value, key)
    parts = urlsplit(text)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise AnkiConfigError(
            f"{_locate(key)} must be an absolute http(s) URL such as "
            f"{DEFAULT_BASE_URL} (or http://127.0.0.1:8766/api for the headless "
            f"anki-connect-server), got {text!r}"
        )
    return text


def _as_float(value: object, key: str, *, minimum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AnkiConfigError(f"{_locate(key)} must be a number, got {value!r}")
    number = float(value)
    if number < minimum:
        raise AnkiConfigError(f"{_locate(key)} must be >= {minimum}, got {number}")
    return number


def _as_int(value: object, key: str, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise AnkiConfigError(f"{_locate(key)} must be an integer, got {value!r}")
    if not minimum <= value <= maximum:
        raise AnkiConfigError(
            f"{_locate(key)} must be between {minimum} and {maximum}, got {value}"
        )
    return value


def _flags_block(flags_data: Mapping[str, Any] | None) -> Mapping[str, Any]:
    """The optional ``anki:`` block of ``flags.yaml`` (absent today)."""
    source: object
    if flags_data is not None:
        source = flags_data.get("anki")
    else:
        try:
            source = ext_config.flags().get("anki")
        except ext_config.ConfigError:  # pragma: no cover - canonical file missing
            source = None
    return source if isinstance(source, Mapping) else {}


def load_config(
    settings: ExtSettings | None = None,
    *,
    flags_data: Mapping[str, Any] | None = None,
) -> AnkiConfig:
    """Resolve the bridge configuration: explicit env > flags.yaml > defaults.

    ``flags_data`` is injectable so a test can prove the precedence without
    rewriting the generated YAML (same seam as ``load_srs_config``).
    """
    resolved = settings or get_settings()
    block = _flags_block(flags_data)
    explicit = set(getattr(resolved, "model_fields_set", set()))

    def pick(key: str, default: Any) -> Any:
        env_name = ENV_FIELDS[key]
        if env_name in explicit:
            return getattr(resolved, env_name)
        if key in block:
            return block[key]
        return getattr(resolved, env_name, default)

    return AnkiConfig(
        enabled=_as_bool(pick("enabled", False), "enabled"),
        base_url=_as_url(pick("base_url", DEFAULT_BASE_URL)),
        api_key=str(getattr(resolved, "EP_ANKI_API_KEY", "") or ""),
        note_type=_as_text(pick("note_type", DEFAULT_NOTE_TYPE), "note_type"),
        deck=_as_text(pick("deck", DEFAULT_DECK), "deck"),
        mining_deck=_as_text(pick("mining_deck", DEFAULT_MINING_DECK), "mining_deck"),
        vocab_deck=_as_text(pick("vocab_deck", DEFAULT_VOCAB_DECK), "vocab_deck"),
        export_on_create=_as_bool(
            pick("export_on_create", True), "export_on_create"
        ),
        import_reviews=_as_bool(pick("import_reviews", True), "import_reviews"),
        timeout_s=_as_float(pick("timeout_s", DEFAULT_TIMEOUT_S), "timeout_s", minimum=0.1),
        max_retries=_as_int(
            pick("max_retries", DEFAULT_MAX_RETRIES), "max_retries", minimum=0, maximum=5
        ),
    )


__all__ = [
    "API_VERSION",
    "DEFAULT_BASE_URL",
    "DEFAULT_DECK",
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_MINING_DECK",
    "DEFAULT_NOTE_TYPE",
    "DEFAULT_TIMEOUT_S",
    "DEFAULT_VOCAB_DECK",
    "ENV_FIELDS",
    "MIN_API_VERSION",
    "NOTE_INFO_CHUNK",
    "AnkiConfig",
    "load_config",
]

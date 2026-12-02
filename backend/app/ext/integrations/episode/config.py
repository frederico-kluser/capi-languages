"""Configuration of the daily audio episode (ROADMAP §3.6, §3.9, §7 T7.4).

The canonical source is ``config/flags.yaml`` (generated from §3.6) with the
``EP_EPISODE_*`` environment variables as the deployment override, exactly like
the Anki bridge (T7.3) and ``active_profile()``: an explicitly set environment
variable wins, then the canonical YAML block, then the code defaults.  The
defaults keep the service importable in a checkout whose generated config
predates the ``episode:`` block; they are documented, not hardcoded policy.

The episode is a paid, automated job, so it carries its own **daily cost limit**
(§7 T7.4 acceptance) independent of the monthly cap of T2.3: a runaway script
must not be able to spend a month of budget in one morning.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from app.ext.core import config as ext_config
from app.ext.core.settings import ExtSettings, get_settings
from app.ext.integrations.episode.errors import EpisodeConfigError

#: Code defaults; they only apply until the canonical ``episode:`` block exists.
DEFAULT_ENABLED = True
DEFAULT_DUE_CARDS = 10
DEFAULT_TARGET_SECONDS = 300
DEFAULT_PAUSE_MS = 3000
DEFAULT_SCRIPT_PROFILE = "voice_fast"
DEFAULT_TTS_PROFILE = "tts_reference"
DEFAULT_VOICES = 2
DEFAULT_DAILY_COST_LIMIT_USD = 0.75
DEFAULT_NOTES_MAX_CHARS = 1200
DEFAULT_NOTES_LOOKBACK_DAYS = 3
DEFAULT_MAX_ATTEMPTS = 2

#: Speaking rate used only to *estimate* duration and validate the script length
#: (~150 wpm, the reference pace of the shadowing protocol of T6.4).  The real
#: duration of a provider clip is not in the MP3 bytes, so the manifest records
#: this estimate and says so.
CHARS_PER_SECOND = 14.0
DEFAULT_UTC_OFFSET_H = -3

#: Environment names of the fields the flags block may also set.
ENV_FIELDS: Mapping[str, str] = {
    "enabled": "EP_EPISODE_ENABLED",
    "due_cards": "EP_EPISODE_DUE_CARDS",
    "target_seconds": "EP_EPISODE_TARGET_SECONDS",
    "pause_ms": "EP_EPISODE_PAUSE_MS",
    "script_profile": "EP_EPISODE_SCRIPT_PROFILE",
    "tts_profile": "EP_EPISODE_TTS_PROFILE",
    "voices": "EP_EPISODE_VOICES",
    "daily_cost_limit_usd": "EP_EPISODE_DAILY_COST_LIMIT_USD",
    "notes_max_chars": "EP_EPISODE_NOTES_MAX_CHARS",
    "notes_lookback_days": "EP_EPISODE_NOTES_LOOKBACK_DAYS",
    "max_attempts": "EP_EPISODE_MAX_ATTEMPTS",
    "utc_offset_h": "EP_EPISODE_UTC_OFFSET_H",
}

_CONFIG_LOCATION = "config/flags.yaml['episode']"


@dataclass(frozen=True, slots=True)
class EpisodeConfig:
    """Resolved configuration of the daily episode."""

    enabled: bool = DEFAULT_ENABLED
    due_cards: int = DEFAULT_DUE_CARDS
    target_seconds: int = DEFAULT_TARGET_SECONDS
    pause_ms: int = DEFAULT_PAUSE_MS
    script_profile: str = DEFAULT_SCRIPT_PROFILE
    tts_profile: str = DEFAULT_TTS_PROFILE
    voices: int = DEFAULT_VOICES
    daily_cost_limit_usd: float = DEFAULT_DAILY_COST_LIMIT_USD
    notes_max_chars: int = DEFAULT_NOTES_MAX_CHARS
    notes_lookback_days: int = DEFAULT_NOTES_LOOKBACK_DAYS
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    utc_offset_h: float = DEFAULT_UTC_OFFSET_H

    @property
    def min_script_chars(self) -> int:
        """Lower bound of the script: 55% of the target duration."""
        return int(self.target_seconds * CHARS_PER_SECOND * 0.55)

    @property
    def max_script_chars(self) -> int:
        """Upper bound of the script: 135% of the target duration."""
        return int(self.target_seconds * CHARS_PER_SECOND * 1.35)

    def require_enabled(self) -> EpisodeConfig:
        """Return ``self``, or raise the actionable "episode is off" error."""
        if not self.enabled:
            from app.ext.integrations.episode.errors import EpisodeDisabledError

            raise EpisodeDisabledError(
                "the daily episode is disabled: set EP_EPISODE_ENABLED=true "
                f"(or the {_CONFIG_LOCATION}.enabled flag) and restart the backend"
            )
        return self

    def with_overrides(self, **changes: Any) -> EpisodeConfig:
        """A copy with explicit changes (tests, CLI overrides)."""
        return replace(self, **changes)


def _locate(key: str) -> str:
    return f"{ENV_FIELDS[key]} / {_CONFIG_LOCATION}['{key}']"


def _as_bool(value: object, key: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in {"true", "false"}:
        return value.strip().lower() == "true"
    raise EpisodeConfigError(f"{_locate(key)} must be a boolean, got {value!r}")


def _as_text(value: object, key: str) -> str:
    if not isinstance(value, str):
        raise EpisodeConfigError(f"{_locate(key)} must be a string, got {value!r}")
    text = value.strip()
    if not text:
        raise EpisodeConfigError(f"{_locate(key)} cannot be empty")
    return text


def _as_int(value: object, key: str, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise EpisodeConfigError(f"{_locate(key)} must be an integer, got {value!r}")
    if not minimum <= value <= maximum:
        raise EpisodeConfigError(
            f"{_locate(key)} must be between {minimum} and {maximum}, got {value}"
        )
    return value


def _as_float(value: object, key: str, *, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise EpisodeConfigError(f"{_locate(key)} must be a number, got {value!r}")
    number = float(value)
    if not minimum <= number <= maximum:
        raise EpisodeConfigError(
            f"{_locate(key)} must be between {minimum} and {maximum}, got {number}"
        )
    return number


def _flags_block(flags_data: Mapping[str, Any] | None) -> Mapping[str, Any]:
    """The optional ``episode:`` block of ``flags.yaml`` (absent today)."""
    source: object
    if flags_data is not None:
        source = flags_data.get("episode")
    else:
        try:
            source = ext_config.flags().get("episode")
        except ext_config.ConfigError:  # pragma: no cover - canonical file missing
            source = None
    return source if isinstance(source, Mapping) else {}


def load_config(
    settings: ExtSettings | None = None,
    *,
    flags_data: Mapping[str, Any] | None = None,
) -> EpisodeConfig:
    """Resolve the episode configuration: explicit env > flags.yaml > defaults.

    ``flags_data`` is injectable so a test can prove the precedence without
    rewriting the generated YAML (same seam as ``load_srs_config``/T7.3).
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

    config = EpisodeConfig(
        enabled=_as_bool(pick("enabled", DEFAULT_ENABLED), "enabled"),
        due_cards=_as_int(
            pick("due_cards", DEFAULT_DUE_CARDS), "due_cards", minimum=1, maximum=20
        ),
        target_seconds=_as_int(
            pick("target_seconds", DEFAULT_TARGET_SECONDS),
            "target_seconds",
            minimum=60,
            maximum=900,
        ),
        pause_ms=_as_int(pick("pause_ms", DEFAULT_PAUSE_MS), "pause_ms", minimum=250, maximum=20000),
        script_profile=_as_text(
            pick("script_profile", DEFAULT_SCRIPT_PROFILE), "script_profile"
        ),
        tts_profile=_as_text(pick("tts_profile", DEFAULT_TTS_PROFILE), "tts_profile"),
        voices=_as_int(pick("voices", DEFAULT_VOICES), "voices", minimum=1, maximum=4),
        daily_cost_limit_usd=_as_float(
            pick("daily_cost_limit_usd", DEFAULT_DAILY_COST_LIMIT_USD),
            "daily_cost_limit_usd",
            minimum=0.0,
            maximum=100.0,
        ),
        notes_max_chars=_as_int(
            pick("notes_max_chars", DEFAULT_NOTES_MAX_CHARS),
            "notes_max_chars",
            minimum=40,
            maximum=8000,
        ),
        notes_lookback_days=_as_int(
            pick("notes_lookback_days", DEFAULT_NOTES_LOOKBACK_DAYS),
            "notes_lookback_days",
            minimum=0,
            maximum=31,
        ),
        max_attempts=_as_int(
            pick("max_attempts", DEFAULT_MAX_ATTEMPTS), "max_attempts", minimum=1, maximum=3
        ),
        utc_offset_h=_as_float(
            pick("utc_offset_h", DEFAULT_UTC_OFFSET_H),
            "utc_offset_h",
            minimum=-12.0,
            maximum=14.0,
        ),
    )
    # Fail before spending money: the profiles must exist in providers.yaml.
    for profile_name in (config.script_profile, config.tts_profile):
        try:
            ext_config.profile(profile_name)
        except ext_config.ConfigError as error:
            raise EpisodeConfigError(
                f"{_CONFIG_LOCATION}['script_profile'/'tts_profile'] names an unknown "
                f"provider profile {profile_name!r}: {error}"
            ) from error
    return config


__all__ = [
    "CHARS_PER_SECOND",
    "DEFAULT_DAILY_COST_LIMIT_USD",
    "DEFAULT_DUE_CARDS",
    "DEFAULT_ENABLED",
    "DEFAULT_MAX_ATTEMPTS",
    "DEFAULT_NOTES_LOOKBACK_DAYS",
    "DEFAULT_NOTES_MAX_CHARS",
    "DEFAULT_PAUSE_MS",
    "DEFAULT_SCRIPT_PROFILE",
    "DEFAULT_TARGET_SECONDS",
    "DEFAULT_TTS_PROFILE",
    "DEFAULT_UTC_OFFSET_H",
    "DEFAULT_VOICES",
    "ENV_FIELDS",
    "EpisodeConfig",
    "load_config",
]

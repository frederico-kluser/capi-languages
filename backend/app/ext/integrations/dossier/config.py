"""Configuration of the human-tutor dossier (ROADMAP §7 T7.5).

The canonical §3.6 block does not have a ``dossier:`` section yet, so the values
follow the same precedence as the other integrations: an explicit environment
variable (``EP_DOSSIER_*``) wins over ``config/flags.yaml['dossier']``, which wins
over the documented defaults below.  The defaults are the acceptance values of the
ROADMAP task (5 fossilised errors, 3 real clips, 3–5 suggestions), not hidden
product thresholds; the proposed canonical block is in ``.work/roadmap/T7.5.md``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.ext.core import config as ext_config
from app.ext.core.settings import ExtSettings, get_settings
from app.ext.integrations.dossier.errors import DossierConfigError

#: Documented defaults of the ROADMAP acceptance values (env/flags override them).
DEFAULT_TOP_ERRORS = 5
DEFAULT_CLIPS = 3
DEFAULT_QUOTES_PER_PATTERN = 3
DEFAULT_PRONUNCIATION_FINDINGS = 5
DEFAULT_SUGGESTIONS_MIN = 3
DEFAULT_SUGGESTIONS_MAX = 5
DEFAULT_TREND_WEEKS = 8
DEFAULT_QUOTE_MAX_CHARS = 400


@dataclass(frozen=True, slots=True)
class DossierConfig:
    """How much evidence one dossier carries and how far the trend looks back."""

    #: The 5 fossilised errors of the ROADMAP acceptance criterion.
    top_errors: int = DEFAULT_TOP_ERRORS
    #: The 3 real audio clips of the ROADMAP acceptance criterion.
    clips: int = DEFAULT_CLIPS
    #: Literal quotes attached to each fossilised error.
    quotes_per_pattern: int = DEFAULT_QUOTES_PER_PATTERN
    #: Measured pronunciation findings with the lowest scores.
    pronunciation_findings: int = DEFAULT_PRONUNCIATION_FINDINGS
    #: Concrete practice suggestions of the dossier.
    suggestions_min: int = DEFAULT_SUGGESTIONS_MIN
    suggestions_max: int = DEFAULT_SUGGESTIONS_MAX
    #: Weeks of ``ep.cefr_snapshots`` shown in the fluency trend.
    trend_weeks: int = DEFAULT_TREND_WEEKS
    #: Longest quote rendered in the dossier (privacy: only the necessary part).
    quote_max_chars: int = DEFAULT_QUOTE_MAX_CHARS

    def validate(self) -> DossierConfig:
        """Reject an impossible cap before any evidence is collected."""
        if self.top_errors < 1:
            raise DossierConfigError("EP_DOSSIER_TOP_ERRORS must be at least 1")
        if self.clips < 0:
            raise DossierConfigError("EP_DOSSIER_CLIPS cannot be negative")
        if self.quotes_per_pattern < 1:
            raise DossierConfigError("dossier quotes_per_pattern must be at least 1")
        if self.pronunciation_findings < 0:
            raise DossierConfigError("dossier pronunciation_findings cannot be negative")
        if not 1 <= self.suggestions_min <= self.suggestions_max:
            raise DossierConfigError(
                "dossier suggestions must satisfy 1 <= min <= max "
                f"(got {self.suggestions_min}..{self.suggestions_max})"
            )
        if self.trend_weeks < 1:
            raise DossierConfigError("EP_DOSSIER_TREND_WEEKS must be at least 1")
        if self.quote_max_chars < 40:
            raise DossierConfigError("dossier quote_max_chars must be at least 40")
        return self


def _flag_value(block: Mapping[str, Any], name: str) -> Any:
    return block.get(name)


def _explicit_env(name: str, settings: ExtSettings) -> Any:
    """The environment override *when it was really given* (never a default).

    ``ExtSettings`` always has a value for every field, so the merge order
    "explicit env > flags.yaml > default" only works if a plain default is not
    mistaken for an override: a variable present in the environment wins, and a
    field explicitly passed to ``ExtSettings`` counts as well.
    """
    raw = os.environ.get(name, "").strip()
    if raw:
        return raw
    if name in settings.model_fields_set:
        return getattr(settings, name)
    return None


def _resolve_int(
    name: str,
    *,
    env_value: Any,
    flag_value: Any,
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    for source, value in (("environment", env_value), ("flags.yaml", flag_value)):
        if value is None or value == "":
            continue
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            raise DossierConfigError(f"dossier {name} from the {source} must be an integer")
        try:
            resolved = int(value)
        except (TypeError, ValueError) as error:
            raise DossierConfigError(
                f"dossier {name} from the {source} is not an integer: {value!r}"
            ) from error
        if not minimum <= resolved <= maximum:
            raise DossierConfigError(
                f"dossier {name} from the {source} must be in [{minimum}, {maximum}], "
                f"got {resolved}"
            )
        return resolved
    return default


def _resolve_pair(name: str, value: Any, *, default: tuple[int, int]) -> tuple[int, int]:
    if value is None:
        return default
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise DossierConfigError(f"dossier {name} must be [min, max], got {value!r}")
    try:
        low, high = int(value[0]), int(value[1])
    except (TypeError, ValueError) as error:
        raise DossierConfigError(f"dossier {name} must be two integers, got {value!r}") from error
    if not 1 <= low <= high <= 20:
        raise DossierConfigError(f"dossier {name} must satisfy 1 <= min <= max <= 20")
    return low, high


def load_config(
    flags_data: Mapping[str, Any] | None = None,
    settings: ExtSettings | None = None,
) -> DossierConfig:
    """Resolve the dossier configuration (env > flags.yaml > documented defaults)."""
    try:
        data = dict(flags_data) if flags_data is not None else ext_config.flags()
    except ext_config.ConfigError as error:
        raise DossierConfigError(str(error)) from error
    block = data.get("dossier")
    if block is None:
        block = {}
    if not isinstance(block, Mapping):
        raise DossierConfigError("config/flags.yaml['dossier'] must be a mapping")
    resolved = settings or get_settings()
    config = DossierConfig(
        top_errors=_resolve_int(
            "top_errors",
            env_value=_explicit_env("EP_DOSSIER_TOP_ERRORS", resolved),
            flag_value=_flag_value(block, "top_errors"),
            default=DEFAULT_TOP_ERRORS,
            minimum=1,
            maximum=20,
        ),
        clips=_resolve_int(
            "clips",
            env_value=_explicit_env("EP_DOSSIER_CLIPS", resolved),
            flag_value=_flag_value(block, "clips"),
            default=DEFAULT_CLIPS,
            minimum=0,
            maximum=10,
        ),
        quotes_per_pattern=_resolve_int(
            "quotes_per_pattern",
            env_value=None,
            flag_value=_flag_value(block, "quotes_per_pattern"),
            default=DEFAULT_QUOTES_PER_PATTERN,
            minimum=1,
            maximum=5,
        ),
        pronunciation_findings=_resolve_int(
            "pronunciation_findings",
            env_value=None,
            flag_value=_flag_value(block, "pronunciation_findings"),
            default=DEFAULT_PRONUNCIATION_FINDINGS,
            minimum=0,
            maximum=20,
        ),
        trend_weeks=_resolve_int(
            "trend_weeks",
            env_value=_explicit_env("EP_DOSSIER_TREND_WEEKS", resolved),
            flag_value=_flag_value(block, "trend_weeks"),
            default=DEFAULT_TREND_WEEKS,
            minimum=1,
            maximum=52,
        ),
        quote_max_chars=_resolve_int(
            "quote_max_chars",
            env_value=None,
            flag_value=_flag_value(block, "quote_max_chars"),
            default=DEFAULT_QUOTE_MAX_CHARS,
            minimum=40,
            maximum=400,
        ),
    )
    suggestions = _resolve_pair(
        "suggestions",
        _flag_value(block, "suggestions"),
        default=(DEFAULT_SUGGESTIONS_MIN, DEFAULT_SUGGESTIONS_MAX),
    )
    return DossierConfig(
        top_errors=config.top_errors,
        clips=config.clips,
        quotes_per_pattern=config.quotes_per_pattern,
        pronunciation_findings=config.pronunciation_findings,
        suggestions_min=suggestions[0],
        suggestions_max=suggestions[1],
        trend_weeks=config.trend_weeks,
        quote_max_chars=config.quote_max_chars,
    ).validate()


__all__ = ["DossierConfig", "load_config"]

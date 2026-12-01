"""Configuration of the spontaneous reinjection (ROADMAP §3.6, §7 T4.5).

The canonical block is ``config/flags.yaml['reinjection']``, generated from
ROADMAP §3.6:

.. code-block:: yaml

    reinjection: {targets_per_session: [3, 5], mastered_threshold: 0.85,
                  include_words: false, words_per_session: 2}

Nothing here repeats a number in code: the range, the mastery ceiling and the word
switch all come from that block.  The two values the block does not carry yet are
read from it **when present** and otherwise fall back to a documented constant, the
same policy T3.5 used for ``ewma_alpha``:

* ``enabled`` (default ``true``) — the kill switch of the whole feature.  A missing
  block also means *off*, so a checkout whose ``flags.yaml`` predates T4.5 keeps the
  pre-T4.5 behaviour ("``- none`` in the tail) instead of crashing a session;
* ``detector_profile`` (default :data:`DEFAULT_DETECTOR_PROFILE`) — the provider
  profile of the post-turn detector.  The id/model is never written here: the
  profile name is resolved through ``config/providers.yaml`` by
  :func:`detector_profile`, which fails before any paid call when the profile
  disappeared from the canonical file.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.ext.core import config as ext_config

logger = logging.getLogger(__name__)

#: Location of the canonical block, quoted verbatim in error messages.
CONFIG_PATH = "config/flags.yaml['reinjection']"

#: Profile of the detector when the block does not name one.
#:
#: One structured call per learner turn is a *volume* cost, not a frontier cost:
#: ``voice_fast`` runs at a fraction of ``diagnostic_frontier`` (Appendix A.3, T3.5)
#: and answers a single boolean judgement over one short turn.  See the proposal in
#: ``.work/roadmap/T4.5.md`` to make the key canonical.
DEFAULT_DETECTOR_PROFILE = "voice_fast"

#: Hard ceiling of hidden targets the tail can render (``prompting.MAX_HIDDEN_TARGETS``).
MAX_TARGETS = 8


class ReinjectionConfigError(RuntimeError):
    """The ``reinjection`` block is missing or malformed."""


@dataclass(frozen=True, slots=True)
class ReinjectionConfig:
    """The typed ``reinjection`` block plus its two optional keys."""

    min_targets: int
    max_targets: int
    mastered_threshold: float
    include_words: bool
    words_per_session: int
    enabled: bool = True
    detector_profile: str = DEFAULT_DETECTOR_PROFILE

    @property
    def targets_range(self) -> tuple[int, int]:
        """``targets_per_session`` as ``(min, max)``."""
        return self.min_targets, self.max_targets

    def as_dict(self) -> dict[str, Any]:
        """The block as JSON-serialisable data (sessions, tests, logs)."""
        return {
            "targets_per_session": list(self.targets_range),
            "mastered_threshold": self.mastered_threshold,
            "include_words": self.include_words,
            "words_per_session": self.words_per_session,
            "enabled": self.enabled,
            "detector_profile": self.detector_profile,
        }


def _require(data: Mapping[str, Any], key: str) -> Any:
    if key not in data:
        raise ReinjectionConfigError(
            f"missing required key {CONFIG_PATH}['{key}']; it is canonical in ROADMAP §3.6 "
            "(regenerate with `python scripts/roadmap_sync.py --write`)"
        )
    return data[key]


def _as_bool(data: Mapping[str, Any], key: str, default: bool) -> bool:
    if key not in data:
        return default
    value = data[key]
    if not isinstance(value, bool):
        raise ReinjectionConfigError(f"{CONFIG_PATH}['{key}'] must be a boolean, got {value!r}")
    return value


def _as_threshold(data: Mapping[str, Any]) -> float:
    value = _require(data, "mastered_threshold")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ReinjectionConfigError(
            f"{CONFIG_PATH}['mastered_threshold'] must be a number in (0, 1), got {value!r}"
        )
    threshold = float(value)
    if not 0.0 < threshold < 1.0:
        raise ReinjectionConfigError(
            f"{CONFIG_PATH}['mastered_threshold'] must be in (0, 1), got {threshold}"
        )
    return threshold


def _as_range(data: Mapping[str, Any]) -> tuple[int, int]:
    value = _require(data, "targets_per_session")
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence) or len(value) != 2:
        raise ReinjectionConfigError(
            f"{CONFIG_PATH}['targets_per_session'] must be a two-element list "
            f"[min, max] of integers, got {value!r}"
        )
    low, high = value
    for name, item in (("min", low), ("max", high)):
        if isinstance(item, bool) or not isinstance(item, int):
            raise ReinjectionConfigError(
                f"{CONFIG_PATH}['targets_per_session'] {name} must be an integer, got {item!r}"
            )
    if low < 0:
        raise ReinjectionConfigError(
            f"{CONFIG_PATH}['targets_per_session'] min must be >= 0, got {low}"
        )
    if high < low:
        raise ReinjectionConfigError(
            f"{CONFIG_PATH}['targets_per_session'] must be [min, max] with min <= max, "
            f"got [{low}, {high}]"
        )
    if high > MAX_TARGETS:
        raise ReinjectionConfigError(
            f"{CONFIG_PATH}['targets_per_session'] max must be <= {MAX_TARGETS} "
            f"(the [HIDDEN_TARGETS] ceiling of Appendix A.2), got {high}"
        )
    return low, high


def _as_int(data: Mapping[str, Any], key: str, *, maximum: int) -> int:
    value = _require(data, key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ReinjectionConfigError(f"{CONFIG_PATH}['{key}'] must be an integer, got {value!r}")
    if value < 0:
        raise ReinjectionConfigError(f"{CONFIG_PATH}['{key}'] must be >= 0, got {value}")
    if value > maximum:
        raise ReinjectionConfigError(
            f"{CONFIG_PATH}['{key}'] must be <= {maximum} (the per-session ceiling), got {value}"
        )
    return value


def _as_profile(data: Mapping[str, Any]) -> str:
    value = data.get("detector_profile", DEFAULT_DETECTOR_PROFILE)
    if not isinstance(value, str) or not value.strip():
        raise ReinjectionConfigError(
            f"{CONFIG_PATH}['detector_profile'] must be a non-empty profile name, got {value!r}"
        )
    return value.strip()


def load_config(data: Mapping[str, Any] | None = None) -> ReinjectionConfig:
    """Load and validate the ``reinjection`` block.

    ``data`` is injectable (the whole ``flags`` mapping or just the block) so a
    test can prove the strictness without rewriting the generated YAML.
    """
    if data is None:
        block: Any = ext_config.flags().get("reinjection")
        where = "config/flags.yaml"
    elif "reinjection" in data:
        block = data["reinjection"]
        where = "config/flags.yaml"
    else:
        block = data
        where = CONFIG_PATH
    if not isinstance(block, Mapping):
        raise ReinjectionConfigError(
            f"{where} has no 'reinjection' mapping; it is canonical in ROADMAP §3.6 "
            "(regenerate with `python scripts/roadmap_sync.py --write`)"
        )
    low, high = _as_range(block)
    return ReinjectionConfig(
        min_targets=low,
        max_targets=high,
        mastered_threshold=_as_threshold(block),
        include_words=_as_bool(block, "include_words", False),
        words_per_session=_as_int(block, "words_per_session", maximum=high),
        enabled=_as_bool(block, "enabled", True),
        detector_profile=_as_profile(block),
    )


def enabled(data: Mapping[str, Any] | None = None) -> bool:
    """True when the feature is on (the wiring asks this before touching anything).

    Never raises: a session must start even when the configuration is broken, and
    "off" is the only safe answer then.  A malformed block is logged loudly by
    :func:`config_or_none`, which is what the callers that need the values use.
    """
    try:
        loaded = load_config(data)
        return loaded.enabled and loaded.max_targets > 0
    except ReinjectionConfigError:
        return False


_warned_about_missing_block = False


def config_or_none(data: Mapping[str, Any] | None = None) -> ReinjectionConfig | None:
    """The configuration, or ``None`` when the feature is off.

    A missing block is *off* (a checkout that predates T4.5).  A block that exists
    but is malformed raises: silently turning the feature off would hide a config
    regression, and the call sites of the wiring catch this error explicitly.
    """
    if data is None and not isinstance(ext_config.flags().get("reinjection"), Mapping):
        global _warned_about_missing_block
        if not _warned_about_missing_block:
            _warned_about_missing_block = True
            logger.warning(
                "config/flags.yaml has no 'reinjection' block; spontaneous reinjection is off "
                "(regenerate with `python scripts/roadmap_sync.py --write`)"
            )
        return None
    config = load_config(data)
    if not config.enabled:
        return None
    return config


def detector_profile(config: ReinjectionConfig | None = None) -> str:
    """The detector profile, validated against ``config/providers.yaml``.

    Fails *before* the paid call when the profile is not defined, which is the
    "no hardcoded model id" rule of the preâmbulo (§7.2, rule 5).
    """
    name = (config or load_config()).detector_profile
    try:
        ext_config.profile(name)
    except ext_config.ConfigError as error:
        raise ReinjectionConfigError(str(error)) from error
    return name


__all__ = [
    "CONFIG_PATH",
    "DEFAULT_DETECTOR_PROFILE",
    "MAX_TARGETS",
    "ReinjectionConfig",
    "ReinjectionConfigError",
    "config_or_none",
    "detector_profile",
    "enabled",
    "load_config",
]

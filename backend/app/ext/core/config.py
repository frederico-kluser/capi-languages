"""Typed access to the canonical configuration generated from the ROADMAP.

``config/providers.yaml``, ``config/flags.yaml``, both rubrics and the taxonomy
keys are *generated* by ``scripts/roadmap_sync.py`` from ROADMAP §3.6 — never
edit them by hand (ROADMAP §3.8).  This module only reads them, so the code
never hardcodes a model id, a threshold or a price (preâmbulo, rule 5).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from app.ext.core.settings import get_settings


class ConfigError(RuntimeError):
    """Raised when a canonical config file is missing or malformed."""


#: ``provider`` values that mean "this profile is switched off" in §3.6.
DISABLED_PROVIDERS: frozenset[str] = frozenset({"", "none", "disabled"})


def profile_enabled(spec: dict[str, Any]) -> bool:
    """True when a ``providers.yaml`` profile is configured to run.

    A profile with ``provider: none`` (or ``enabled: false``) is deliberately
    switched off — e.g. the CAPT engines, which neither OpenAI nor OpenRouter
    can serve (plan BYOK §0.5).  Callers use this instead of reading ``provider``
    ad hoc so a disabled profile never looks like a configured one.
    """
    provider = str(spec.get("provider") or "").strip().lower()
    if provider in DISABLED_PROVIDERS:
        return False
    return spec.get("enabled", True) is not False


def repo_root() -> Path:
    return get_settings().repo_root


def read_yaml(relative_path: str) -> dict[str, Any]:
    path = repo_root() / relative_path
    if not path.is_file():
        raise ConfigError(
            f"missing canonical config {relative_path!r} at {path}; "
            "run `python scripts/roadmap_sync.py --write`"
        )
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:  # pragma: no cover - defensive
        raise ConfigError(f"invalid YAML in {relative_path}: {error}") from error
    if not isinstance(data, dict):
        raise ConfigError(f"{relative_path} must contain a YAML mapping")
    return data


def read_prompt(name: str) -> str:
    """Return a canonical runtime prompt byte-for-byte (``content/prompts``)."""
    path = repo_root() / "content" / "prompts" / name
    if not path.is_file():
        raise ConfigError(f"missing prompt {name!r} at {path}")
    return path.read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def providers() -> dict[str, Any]:
    return read_yaml("config/providers.yaml")


@lru_cache(maxsize=1)
def flags() -> dict[str, Any]:
    return read_yaml("config/flags.yaml")


@lru_cache(maxsize=1)
def review_rubric() -> dict[str, Any]:
    return read_yaml("content/rubrics/review_rubric.yaml")


@lru_cache(maxsize=1)
def word_game_rubric() -> dict[str, Any]:
    return read_yaml("content/rubrics/word_game_rubric.yaml")


@lru_cache(maxsize=1)
def taxonomy_keys() -> dict[str, Any]:
    return read_yaml("content/taxonomy/keys.yaml")


def profile(name: str) -> dict[str, Any]:
    """Return one provider profile from providers.yaml (e.g. ``voice_fast``)."""
    profiles = providers().get("profiles", {})
    if name not in profiles:
        raise ConfigError(f"unknown provider profile {name!r}; known: {sorted(profiles)}")
    return dict(profiles[name])


def active_profile() -> str:
    """Active budget profile: the env var wins over flags.yaml (ROADMAP §2.5)."""
    return get_settings().EP_ACTIVE_PROFILE or str(flags().get("active_profile", "elite"))


def profile_flags(name: str | None = None) -> dict[str, Any]:
    """Feature flags of the active (or given) budget profile."""
    data = flags()
    profiles = data.get("profiles", {})
    key = name or active_profile()
    if key not in profiles:
        raise ConfigError(f"unknown budget profile {key!r}; known: {sorted(profiles)}")
    return dict(profiles[key])


def flag_enabled(dotted_path: str) -> bool:
    """Read a boolean flag from flags.yaml using a dotted path."""
    node: Any = flags()
    for part in dotted_path.split("."):
        if not isinstance(node, dict) or part not in node:
            return False
        node = node[part]
    return bool(node)


def clear_config_cache() -> None:
    """Drop cached YAML (tests that rewrite configs)."""
    for loader in (
        providers,
        flags,
        review_rubric,
        word_game_rubric,
        taxonomy_keys,
    ):
        loader.cache_clear()

"""Access to the catalog generated from ROADMAP §3.6 (``config/providers.yaml``).

The package is installed in two hosts (the Capi Languages backend and
``services/voice-engine``), so the catalog is resolved in this order:

1. ``LLM_ROUTER_PROVIDERS_YAML`` — an explicit path, for containers and tests;
2. ``app.ext.core.config.providers()`` — the backend, which already parses and
   caches the generated file;
3. ``config/providers.yaml`` found by walking up from the working directory or
   from this file, which keeps the package usable on its own.

Nothing here duplicates a model id or a price: the catalog is the single source
of truth (ROADMAP §3.8, preâmbulo rule 5).
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

from llm_router.types import LLMConfigurationError

#: Overrides every other source (absolute or relative path to a providers YAML).
ENV_PROVIDERS_PATH = "LLM_ROUTER_PROVIDERS_YAML"
CATALOG_RELATIVE_PATH = Path("config") / "providers.yaml"


@lru_cache(maxsize=1)
def load_providers() -> dict[str, Any]:
    """Return the canonical provider catalog as a plain dict."""
    explicit = os.environ.get(ENV_PROVIDERS_PATH)
    if explicit:
        return _read_yaml(Path(explicit).expanduser())
    from_backend = _backend_providers()
    if from_backend is not None:
        return from_backend
    for candidate in _candidates():
        if candidate.is_file():
            return _read_yaml(candidate)
    raise LLMConfigurationError(
        f"cannot locate {CATALOG_RELATIVE_PATH.as_posix()}; set {ENV_PROVIDERS_PATH} "
        "or run `python scripts/roadmap_sync.py --write`"
    )


def profile_spec(name: str, *, catalog: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Return one profile from the catalog, or raise ``LLMConfigurationError``."""
    data = catalog if catalog is not None else load_providers()
    profiles = data.get("profiles")
    if not isinstance(profiles, Mapping):
        raise LLMConfigurationError("provider catalog has no 'profiles' mapping")
    spec = profiles.get(name)
    if not isinstance(spec, Mapping):
        raise LLMConfigurationError(
            f"unknown provider profile {name!r}; known: {sorted(str(key) for key in profiles)}"
        )
    return dict(spec)


def clear_catalog_cache() -> None:
    """Drop the cached catalog (tests that rewrite the YAML or the environment)."""
    load_providers.cache_clear()


def _backend_providers() -> dict[str, Any] | None:
    try:
        from app.ext.core.config import providers
    except ImportError:
        return None
    return dict(providers())


def _candidates() -> Iterator[Path]:
    for root in (Path.cwd(), *Path(__file__).resolve().parents):
        yield root / CATALOG_RELATIVE_PATH


def _read_yaml(path: Path) -> dict[str, Any]:
    import yaml

    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise LLMConfigurationError(f"cannot read provider catalog {path}: {error}") from error
    except yaml.YAMLError as error:
        raise LLMConfigurationError(f"invalid YAML in {path}: {error}") from error
    if not isinstance(data, dict):
        raise LLMConfigurationError(f"{path} must contain a YAML mapping")
    return data

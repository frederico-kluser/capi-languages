"""Effective provider keys of the router (BYOK plan §2, ROADMAP §3.6).

The site stores the validated OpenAI/OpenRouter keys encrypted in
``ep.provider_credentials``; reading ``settings.OPENAI_API_KEY`` directly would
ignore a key the learner saved through the BYOK screen.  Every production
consumer therefore resolves the key through
:func:`app.ext.providers.keys.effective_key_sync` (30 s cache, database over
environment) and falls back to the environment only when the extension is not
installed — ``llm_router`` also runs inside ``services/voice-engine``, which does
not import ``app.ext``.

No function of this module logs, returns or raises a clear-text key.
"""

from __future__ import annotations

import logging
from typing import Final

logger = logging.getLogger(__name__)

#: Providers the canonical ``config/providers.yaml`` may route to (§3.6).
PROVIDERS: Final[tuple[str, ...]] = ("openai", "openrouter")

#: Environment fallback of each provider (the same names of ``ExtSettings``).
ENV_KEY_FIELDS: Final[dict[str, str]] = {
    "openai": "OPENAI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
}


def environment_key(provider: str) -> str:
    """The environment key of *provider* (``""`` when it is not configured)."""
    field = ENV_KEY_FIELDS[provider]
    try:
        from app.ext.core.settings import get_settings
    except ImportError:  # the package also runs without the extension installed
        return ""
    return str(getattr(get_settings(), field, "") or "").strip()


def effective_key(provider: str) -> str:
    """Clear-text key of *provider*: BYOK database row, else the environment.

    Never log the return value.  An extension that is installed but cannot read
    the store (first boot, database down, master key changed) degrades to the
    environment fallback with a warning instead of breaking the caller; the BYOK
    screen reports the unusable credential.
    """
    if provider not in ENV_KEY_FIELDS:
        raise ValueError(f"unknown provider {provider!r}; expected {sorted(ENV_KEY_FIELDS)}")
    try:
        from app.ext.providers.keys import effective_key_sync
    except ImportError:
        return environment_key(provider)
    try:
        return str(effective_key_sync(provider) or "").strip()
    except Exception:  # noqa: BLE001 - a broken store must not break the caller
        logger.warning(
            "BYOK: could not resolve the %s key; using the environment fallback",
            provider,
            exc_info=True,
        )
        return environment_key(provider)


def effective_keys() -> dict[str, str]:
    """Effective keys of the providers that are actually configured."""
    keys: dict[str, str] = {}
    for provider in PROVIDERS:
        key = effective_key(provider)
        if key:
            keys[provider] = key
    return keys


__all__ = ["ENV_KEY_FIELDS", "PROVIDERS", "effective_key", "effective_keys", "environment_key"]

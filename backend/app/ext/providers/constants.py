"""Provider identifiers shared by the BYOK modules (plan §1/§2).

Only two external AI providers exist in this release: OpenAI (direct) and
OpenRouter.  Every module of :mod:`app.ext.providers` imports the identifiers,
labels and environment-variable names from here so a third provider would be a
single edit instead of a search.
"""

from __future__ import annotations

from typing import Literal, cast

#: Providers accepted by the public API and stored in ``ep.provider_credentials``.
ProviderId = Literal["openai", "openrouter"]

PROVIDERS: tuple[ProviderId, ...] = ("openai", "openrouter")

#: Human labels of the BYOK cards (the UI renders its own copy from the API).
PROVIDER_LABELS: dict[str, str] = {
    "openai": "OpenAI",
    "openrouter": "OpenRouter",
}

#: Environment fallback of each provider (DB rows win over these).
ENV_KEY_NAMES: dict[str, str] = {
    "openai": "OPENAI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
}

#: Fixed metadata endpoints of the online validation (no configurable host).
OPENAI_MODELS_PATH = "models"
OPENROUTER_KEY_PATH = "key"


class UnknownProviderError(ValueError):
    """A caller asked for a provider that this release does not support."""


def require_provider(provider: str) -> ProviderId:
    """Return *provider* as a :data:`ProviderId` or raise a typed error."""
    if provider not in PROVIDERS:
        raise UnknownProviderError(
            f"unknown provider {provider!r}; expected one of {list(PROVIDERS)}"
        )
    return cast(ProviderId, provider)


def provider_label(provider: str) -> str:
    """Human label of *provider* (falls back to the id for forward compatibility)."""
    return PROVIDER_LABELS.get(provider, provider)


__all__ = [
    "ENV_KEY_NAMES",
    "OPENAI_MODELS_PATH",
    "OPENROUTER_KEY_PATH",
    "PROVIDER_LABELS",
    "PROVIDERS",
    "ProviderId",
    "UnknownProviderError",
    "provider_label",
    "require_provider",
]

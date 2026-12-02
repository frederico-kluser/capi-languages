"""BYOK: two providers, encrypted at rest (plan §1/§2).

``app.ext.providers`` is the only place that knows how a provider key is stored,
validated and resolved.  The public surface is deliberately small:

* :mod:`app.ext.providers.crypto` — AES-256-GCM envelope, master key outside the DB;
* :mod:`app.ext.providers.store` — ``ep.provider_credentials`` ORM + repository;
* :mod:`app.ext.providers.keys` — ``effective_key`` (DB > env, 30 s cache);
* :mod:`app.ext.providers.validation` — online validation with typed results;
* :mod:`app.ext.providers.service` — validate → encrypt → persist.

The HTTP layer is :mod:`app.ext.api.providers`; the worker contract is
``GET /internal/providers/keys``.
"""

from __future__ import annotations

from app.ext.providers.constants import (
    ENV_KEY_NAMES,
    PROVIDER_LABELS,
    PROVIDERS,
    ProviderId,
    UnknownProviderError,
    provider_label,
    require_provider,
)

__all__ = [
    "ENV_KEY_NAMES",
    "PROVIDER_LABELS",
    "PROVIDERS",
    "ProviderId",
    "UnknownProviderError",
    "provider_label",
    "require_provider",
]

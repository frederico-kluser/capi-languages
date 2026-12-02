"""Effective provider key resolution: database over environment (plan §2).

The BYOK screen writes an encrypted key to ``ep.provider_credentials``; every
consumer (``llm_router``, TTS, STT, workers, the voice-engine through
``GET /internal/providers/keys``) reads the *effective* key here instead of
``settings.OPENAI_API_KEY``/``settings.OPENROUTER_API_KEY`` so the site can
replace an environment key without a redeploy.

Precedence and cache
--------------------
1. a row of ``ep.provider_credentials`` (validated when it was stored);
2. the environment fallback ``OPENAI_API_KEY``/``OPENROUTER_API_KEY``;
3. the empty string — "not configured", never a fabricated key.

The database read is cached for :data:`CACHE_TTL_S` seconds per process;
:func:`invalidate_keys_cache` is called after a ``PUT``/``DELETE`` so the next
call sees the new state.  A database that is unreachable degrades to the env
fallback with a warning, but a stored row that cannot be *decrypted* (master key
changed) is a configuration error and is surfaced — never silently replaced by
an environment key.

No function of this module logs, returns or raises a clear-text key.  A cache
entry is only created after a successful decryption.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core.settings import ExtSettings, get_settings
from app.ext.db.session import session_scope
from app.ext.providers import crypto, store
from app.ext.providers.constants import (
    ENV_KEY_NAMES,
    PROVIDERS,
    provider_label,
    require_provider,
)

logger = logging.getLogger(__name__)

#: TTL of the process-local credential cache (plan §2).
CACHE_TTL_S = 30.0

#: Generic status error (never contains crypto internals or key material).
UNREADABLE_ERROR = "a credencial guardada não pôde ser decifrada; confira a chave mestra"


@dataclass(frozen=True)
class ProviderStatus:
    """Public status of one provider (plan §1 GET response item)."""

    id: str
    label: str
    configured: bool
    source: str | None = None
    last4: str | None = None
    validated_at: datetime | None = None
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "configured": self.configured,
            "source": self.source,
            "last4": self.last4,
            "validated_at": self.validated_at,
            "error": self.error,
        }


@dataclass(frozen=True)
class _CachedCredential:
    """One decrypted DB row held in memory until ``expires_at``."""

    secret: str = field(repr=False)
    last4: str
    validated_at: datetime | None
    metadata: dict[str, Any]
    expires_at: float


_cache: dict[str, _CachedCredential] = {}


def _monotonic() -> float:
    """Clock seam of the TTL cache (tests freeze it)."""
    return time.monotonic()


def invalidate_keys_cache() -> None:
    """Drop every cached credential (after ``PUT``/``DELETE`` or in tests)."""
    _cache.clear()


def _cached(provider: str) -> _CachedCredential | None:
    entry = _cache.get(provider)
    if entry is None:
        return None
    if entry.expires_at <= _monotonic():
        _cache.pop(provider, None)
        return None
    return entry


def _remember(provider: str, credential: _CachedCredential) -> _CachedCredential:
    _cache[provider] = credential
    return credential


def _env_secret(provider: str, settings: ExtSettings) -> str:
    name = ENV_KEY_NAMES[provider]
    return str(getattr(settings, name, "") or "").strip()


async def _read_credential(
    session: AsyncSession,
    provider: str,
    settings: ExtSettings,
) -> _CachedCredential | None:
    row = await store.get(session, provider)
    if row is None:
        return None
    secret = crypto.decrypt_secret(provider, row.ciphertext, settings=settings)
    return _CachedCredential(
        secret=secret,
        last4=row.last4,
        validated_at=row.validated_at,
        metadata=dict(row.metadata_json or {}),
        expires_at=_monotonic() + CACHE_TTL_S,
    )


async def _load_credential(
    provider: str,
    session: AsyncSession | None,
    settings: ExtSettings,
) -> _CachedCredential | None:
    """Cached DB credential of *provider* (``None`` when there is no usable row)."""
    cached = _cached(provider)
    if cached is not None:
        return cached
    try:
        if session is not None:
            credential = await _read_credential(session, provider, settings)
        else:
            async with session_scope() as scoped:
                credential = await _read_credential(scoped, provider, settings)
    except crypto.CredentialError:
        # A stored key that cannot be decrypted is a configuration error: it must
        # never be masked by the environment fallback (plan: DB > env).
        raise
    except (SQLAlchemyError, OSError) as error:
        # No migrated schema yet / database down: the env fallback stays available
        # (local dev, first boot, a script without the ep tables).
        logger.warning(
            "BYOK: database unavailable while reading %s (%s); using the env fallback",
            provider,
            type(error).__name__,
        )
        return None
    if credential is not None:
        _remember(provider, credential)
    return credential


async def effective_key(
    provider: str,
    *,
    session: AsyncSession | None = None,
    settings: ExtSettings | None = None,
) -> str:
    """Clear-text key of *provider*: database row, else env, else ``""``.

    Never log the return value.  A stored row that cannot be decrypted raises
    :class:`app.ext.providers.crypto.CredentialDecodeError`/
    :class:`app.ext.providers.crypto.CredentialConfigError` instead of falling
    back to the environment.
    """
    provider_id = require_provider(provider)
    cfg = settings or get_settings()
    credential = await _load_credential(provider_id, session, cfg)
    if credential is not None:
        return credential.secret
    return _env_secret(provider_id, cfg)


def effective_key_sync(provider: str, *, settings: ExtSettings | None = None) -> str:
    """Cache/env-only variant for synchronous call sites.

    Never touches the database: a warm cache returns the stored key, otherwise
    the environment fallback.  Async code must call :func:`effective_key`
    (optionally after :func:`refresh_cache`) so the DB row wins.
    """
    provider_id = require_provider(provider)
    cfg = settings or get_settings()
    cached = _cached(provider_id)
    if cached is not None:
        return cached.secret
    return _env_secret(provider_id, cfg)


async def refresh_cache(
    *,
    session: AsyncSession | None = None,
    settings: ExtSettings | None = None,
) -> dict[str, str]:
    """Load every stored credential into the cache and return the effective keys."""
    cfg = settings or get_settings()
    invalidate_keys_cache()
    snapshot: dict[str, str] = {}
    for provider in PROVIDERS:
        key = await effective_key(provider, session=session, settings=cfg)
        if key:
            snapshot[provider] = key
    return snapshot


async def status(
    provider: str,
    *,
    session: AsyncSession | None = None,
    settings: ExtSettings | None = None,
) -> ProviderStatus:
    """Public status of *provider*: configured, source, last4 and validation time."""
    provider_id = require_provider(provider)
    cfg = settings or get_settings()
    error: str | None = None
    credential: _CachedCredential | None
    try:
        credential = await _load_credential(provider_id, session, cfg)
    except crypto.CredentialError:
        credential = None
        error = UNREADABLE_ERROR
    if credential is not None:
        return ProviderStatus(
            id=provider_id,
            label=provider_label(provider_id),
            configured=True,
            source="db",
            last4=credential.last4,
            validated_at=credential.validated_at,
            error=error,
        )
    env_secret = _env_secret(provider_id, cfg)
    if env_secret:
        return ProviderStatus(
            id=provider_id,
            label=provider_label(provider_id),
            configured=True,
            source="env",
            last4=crypto.last4(env_secret),
            error=error,
        )
    return ProviderStatus(
        id=provider_id,
        label=provider_label(provider_id),
        configured=False,
        error=error,
    )


async def statuses(
    *,
    session: AsyncSession | None = None,
    settings: ExtSettings | None = None,
) -> list[ProviderStatus]:
    """Status of every supported provider, in canonical order."""
    cfg = settings or get_settings()
    return [
        await status(provider, session=session, settings=cfg) for provider in PROVIDERS
    ]


async def keys_snapshot(
    *,
    session: AsyncSession | None = None,
    settings: ExtSettings | None = None,
) -> dict[str, str]:
    """Effective keys of the configured providers only (internal worker contract).

    A stored row that cannot be decrypted is skipped: the worker then falls back
    to its own environment and the operator sees the error on the BYOK screen.
    """
    cfg = settings or get_settings()
    snapshot: dict[str, str] = {}
    for provider in PROVIDERS:
        try:
            key = await effective_key(provider, session=session, settings=cfg)
        except crypto.CredentialError as error:
            logger.error("BYOK: %s credential is unreadable (%s)", provider, type(error).__name__)
            continue
        if key:
            snapshot[provider] = key
    return snapshot


__all__ = [
    "CACHE_TTL_S",
    "ProviderStatus",
    "effective_key",
    "effective_key_sync",
    "invalidate_keys_cache",
    "keys_snapshot",
    "refresh_cache",
    "status",
    "statuses",
]

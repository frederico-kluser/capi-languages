"""Orchestration of the BYOK lifecycle: validate → encrypt → persist (plan §2).

The HTTP layer owns the transaction (``session_scope()`` in
:mod:`app.ext.api.providers`); this module only composes the pieces so the rules
live in one place and are unit-testable without a request:

* a key is **always validated online before it is stored** — an unvalidated
  secret must never reach ``ep.provider_credentials``;
* the stored payload is the envelope of :mod:`app.ext.providers.crypto`, never
  the clear-text key;
* every write invalidates :mod:`app.ext.providers.keys`' cache, so the next
  paid call sees the new key immediately;
* ``DELETE`` restores the environment fallback.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core.clock import utcnow
from app.ext.core.settings import ExtSettings
from app.ext.providers import crypto, keys, store, validation
from app.ext.providers.constants import provider_label, require_provider

logger = logging.getLogger(__name__)


class ProviderKeyRejected(RuntimeError):
    """The online validation refused the key: nothing was stored."""

    def __init__(self, result: validation.ValidationResult) -> None:
        super().__init__(result.message_pt)
        self.result = result


@dataclass(frozen=True)
class ProvidersStatus:
    """The whole BYOK state of the installation (plan §1 GET response)."""

    ready: bool
    providers: list[keys.ProviderStatus]


async def providers_status(
    session: AsyncSession,
    *,
    settings: ExtSettings | None = None,
) -> ProvidersStatus:
    """``ready`` only when **both** providers have a configured key (plan §1)."""
    items = await keys.statuses(session=session, settings=settings)
    return ProvidersStatus(
        ready=bool(items) and all(item.configured for item in items),
        providers=items,
    )


async def validate_key(
    provider: str,
    api_key: str,
    *,
    client: httpx.AsyncClient | None = None,
    settings: ExtSettings | None = None,
) -> validation.ValidationResult:
    """Online validation of a candidate key (empty keys never reach the network)."""
    provider_id = require_provider(provider)
    key = (api_key or "").strip()
    if not key:
        return validation.ValidationResult(provider=provider_id, code=validation.INVALID)
    return await validation.validate_key(provider_id, key, client=client, settings=settings)


async def save_key(
    session: AsyncSession,
    provider: str,
    api_key: str,
    *,
    client: httpx.AsyncClient | None = None,
    settings: ExtSettings | None = None,
) -> keys.ProviderStatus:
    """Validate *api_key*, encrypt it and upsert the provider row.

    Raises :class:`ProviderKeyRejected` (carrying the typed result) when the
    provider refuses the key, and
    :class:`app.ext.providers.crypto.CredentialConfigError` when no master key is
    configured.  The caller commits the session.
    """
    provider_id = require_provider(provider)
    key = (api_key or "").strip()
    result = await validate_key(provider_id, key, client=client, settings=settings)
    if not result.ok:
        raise ProviderKeyRejected(result)
    ciphertext = crypto.encrypt_secret(provider_id, key, settings=settings)
    validated_at = utcnow()
    await store.upsert(
        session,
        provider_id,
        ciphertext=ciphertext,
        last4=result.last4,
        validated_at=validated_at,
        metadata_json=dict(result.metadata),
    )
    keys.invalidate_keys_cache()
    logger.info("BYOK: stored the %s key (last4=%s)", provider_id, result.last4)
    return keys.ProviderStatus(
        id=provider_id,
        label=provider_label(provider_id),
        configured=True,
        source="db",
        last4=result.last4,
        validated_at=validated_at,
    )


async def remove_key(session: AsyncSession, provider: str) -> bool:
    """Delete the stored key of *provider* (``False`` when there was none)."""
    provider_id = require_provider(provider)
    deleted = await store.delete(session, provider_id)
    keys.invalidate_keys_cache()
    if deleted:
        logger.info("BYOK: removed the %s key; the environment fallback applies", provider_id)
    return deleted


__all__ = [
    "ProviderKeyRejected",
    "ProvidersStatus",
    "providers_status",
    "remove_key",
    "save_key",
    "validate_key",
]

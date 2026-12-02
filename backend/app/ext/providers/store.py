"""Persistence of the encrypted BYOK credentials (plan §2, ROADMAP §3.5).

``ep.provider_credentials`` is a **single-tenant** table: one row per provider
(``provider`` is the primary key) because the installation runs for one learner.
Only the ciphertext of :mod:`app.ext.providers.crypto` reaches the database; the
clear-text key exists in process memory for the duration of a call and is never
written to a log, an event or the API response.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import Integer, String, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.ext.core.clock import utcnow
from app.ext.db.models import EP_SCHEMA, ExtBase
from app.ext.db.types import JSONType, TimestampTZ
from app.ext.providers.constants import require_provider


class ProviderCredential(ExtBase):
    """``ep.provider_credentials`` — one encrypted provider key (BYOK)."""

    __tablename__ = "provider_credentials"
    __table_args__ = ({"schema": EP_SCHEMA},)

    #: ``openai`` | ``openrouter`` — the AAD of the envelope, so a row cannot be
    #: moved to another provider id and still decrypt.
    provider: Mapped[str] = mapped_column(String, primary_key=True)
    #: ``v1.<base64url(nonce12||ciphertext||tag16)>`` (see ``providers.crypto``).
    ciphertext: Mapped[str] = mapped_column(String, nullable=False)
    #: Last four characters of the clear-text key, for the UI to identify the row.
    last4: Mapped[str] = mapped_column(String, nullable=False)
    #: Envelope version, so a key rotation can re-encrypt without a schema change.
    key_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    #: Last successful online validation of this key; ``None`` while unvalidated.
    validated_at: Mapped[datetime | None] = mapped_column(TimestampTZ, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        TimestampTZ, nullable=False, server_default=func.now()
    )
    #: Sanitised validation metadata (never the response body, never the key).
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType, nullable=False, default=dict
    )


async def load_all(session: AsyncSession) -> list[ProviderCredential]:
    """Every stored credential, ordered by provider id (deterministic status output)."""
    result = await session.execute(select(ProviderCredential).order_by(ProviderCredential.provider))
    return list(result.scalars().all())


async def get(session: AsyncSession, provider: str) -> ProviderCredential | None:
    """The stored credential of *provider* or ``None`` when the env fallback applies."""
    provider_id = require_provider(provider)
    return await session.get(ProviderCredential, provider_id)


async def upsert(
    session: AsyncSession,
    provider: str,
    *,
    ciphertext: str,
    last4: str,
    key_version: int = 1,
    validated_at: datetime | None = None,
    metadata_json: dict[str, Any] | None = None,
) -> ProviderCredential:
    """Insert or replace the credential of *provider* and return the stored row.

    A replace keeps the table a single row per provider: the previous secret is
    overwritten in place (the table is not append-only; a purge must actually
    erase the ciphertext).  ``updated_at`` is stamped by the application so the
    value is deterministic on SQLite as well as on PostgreSQL.
    """
    provider_id = require_provider(provider)
    if not ciphertext or not last4:
        raise ValueError("ciphertext and last4 are required")
    row = await session.get(ProviderCredential, provider_id)
    stamp = utcnow()
    if row is None:
        row = ProviderCredential(provider=provider_id, ciphertext=ciphertext, last4=last4)
        session.add(row)
    row.ciphertext = ciphertext
    row.last4 = last4
    row.key_version = int(key_version)
    row.validated_at = validated_at
    row.updated_at = stamp
    row.metadata_json = dict(metadata_json or {})
    await session.flush()
    return row


async def delete(session: AsyncSession, provider: str) -> bool:
    """Delete the credential of *provider*; ``True`` when a row was removed."""
    provider_id = require_provider(provider)
    row = await session.get(ProviderCredential, provider_id)
    if row is None:
        return False
    await session.delete(row)
    await session.flush()
    return True


__all__ = ["ProviderCredential", "delete", "get", "load_all", "upsert"]

"""Tests of the BYOK store and of the effective-key resolution (plan §2).

The ``session`` fixture is the SQLite ``ep`` schema of the suite, so the
repository (``load_all``/``get``/``upsert``/``delete``) and the DB > env
precedence of :mod:`app.ext.providers.keys` run against a real table.  System
time is frozen through the ``_monotonic`` seam of the 30-second cache.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core.settings import get_settings
from app.ext.providers import crypto, keys, store
from app.ext.providers.constants import UnknownProviderError

MASTER_SECRET = "ep-byok-test-master-key-0123456789"  # noqa: S105 - fake test key
DB_SECRET = "sk-db-0123456789abcdef"  # noqa: S105 - fake test key
NEW_DB_SECRET = "sk-db-new-abcdef0123456789"  # noqa: S105 - fake test key
ENV_SECRET = "sk-env-0123456789abcdef"  # noqa: S105 - fake test key


@pytest.fixture(autouse=True)
def clean_key_cache() -> Iterator[None]:
    """Every test starts and ends with an empty TTL cache (process-global)."""
    keys.invalidate_keys_cache()
    yield
    keys.invalidate_keys_cache()


@pytest.fixture
def byok_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EP_BYOK_SECRET", MASTER_SECRET)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def envelope(provider: str, secret: str) -> str:
    return crypto.encrypt_secret(provider, secret)


def as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


async def store_key(
    session: AsyncSession,
    provider: str,
    secret: str,
    *,
    validated: bool = True,
) -> store.ProviderCredential:
    from app.ext.core.clock import utcnow

    return await store.upsert(
        session,
        provider,
        ciphertext=envelope(provider, secret),
        last4=crypto.last4(secret),
        validated_at=utcnow() if validated else None,
    )


# --------------------------------------------------------------------------- #
# Repository
# --------------------------------------------------------------------------- #
async def test_upsert_inserts_the_envelope_and_the_safe_columns(
    session: AsyncSession, byok_env: None
) -> None:
    row = await store.upsert(
        session,
        "openai",
        ciphertext=envelope("openai", DB_SECRET),
        last4=crypto.last4(DB_SECRET),
        validated_at=None,
        metadata_json={"limit_remaining": 12.5},
    )

    assert row.provider == "openai"
    assert row.key_version == 1
    assert row.last4 == "cdef"
    assert row.updated_at is not None
    assert row.metadata_json == {"limit_remaining": 12.5}
    assert crypto.decrypt_secret("openai", row.ciphertext) == DB_SECRET
    fetched = await store.get(session, "openai")
    assert fetched is not None and fetched.ciphertext == row.ciphertext


async def test_upsert_replaces_in_place_so_one_row_per_provider_stays(
    session: AsyncSession, byok_env: None
) -> None:
    first = await store_key(session, "openai", DB_SECRET)
    original_updated_at = first.updated_at
    second = await store_key(session, "openai", NEW_DB_SECRET)

    assert second.updated_at >= original_updated_at
    assert crypto.decrypt_secret("openai", second.ciphertext) == NEW_DB_SECRET
    stored = await store.load_all(session)
    assert [row.provider for row in stored] == ["openai"]
    assert stored[0].ciphertext == second.ciphertext


async def test_load_all_orders_by_provider(session: AsyncSession, byok_env: None) -> None:
    await store_key(session, "openrouter", DB_SECRET)
    await store_key(session, "openai", DB_SECRET)

    assert [row.provider for row in await store.load_all(session)] == [
        "openai",
        "openrouter",
    ]


async def test_delete_removes_only_the_requested_provider(
    session: AsyncSession, byok_env: None
) -> None:
    await store_key(session, "openai", DB_SECRET)
    await store_key(session, "openrouter", DB_SECRET)

    assert await store.delete(session, "openai") is True
    assert await store.get(session, "openai") is None
    assert await store.get(session, "openrouter") is not None
    assert await store.delete(session, "openai") is False


async def test_unknown_provider_and_empty_payload_are_rejected(
    session: AsyncSession, byok_env: None
) -> None:
    with pytest.raises(UnknownProviderError):
        await store.get(session, "anthropic")
    with pytest.raises(UnknownProviderError):
        await store.upsert(session, "anthropic", ciphertext="x", last4="1234")
    with pytest.raises(ValueError, match="ciphertext and last4"):
        await store.upsert(session, "openai", ciphertext="", last4="")
    with pytest.raises(UnknownProviderError):
        await store.delete(session, "anthropic")


# --------------------------------------------------------------------------- #
# Effective key: DB > env, with the 30-second cache
# --------------------------------------------------------------------------- #
async def test_effective_key_prefers_the_database_over_the_environment(
    session: AsyncSession, byok_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", ENV_SECRET)
    get_settings.cache_clear()
    await store_key(session, "openai", DB_SECRET)

    assert await keys.effective_key("openai", session=session) == DB_SECRET
    assert await keys.effective_key("openai", session=session) == DB_SECRET


async def test_effective_key_falls_back_to_the_environment(
    session: AsyncSession, byok_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", ENV_SECRET)
    get_settings.cache_clear()

    assert await keys.effective_key("openrouter", session=session) == ENV_SECRET


async def test_effective_key_is_empty_when_nothing_is_configured(
    session: AsyncSession, byok_env: None
) -> None:
    assert await keys.effective_key("openai", session=session) == ""


async def test_cache_expires_after_the_ttl(
    session: AsyncSession, byok_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [1000.0]
    monkeypatch.setattr(keys, "_monotonic", lambda: now[0])
    await store_key(session, "openai", DB_SECRET)
    assert await keys.effective_key("openai", session=session) == DB_SECRET

    await store_key(session, "openai", NEW_DB_SECRET)
    assert (
        await keys.effective_key("openai", session=session) == DB_SECRET
    ), "inside the TTL the cached value is authoritative"

    now[0] += keys.CACHE_TTL_S + 1
    assert await keys.effective_key("openai", session=session) == NEW_DB_SECRET


async def test_invalidate_keys_cache_forces_a_database_read(
    session: AsyncSession, byok_env: None
) -> None:
    await store_key(session, "openai", DB_SECRET)
    assert await keys.effective_key("openai", session=session) == DB_SECRET

    await store_key(session, "openai", NEW_DB_SECRET)
    keys.invalidate_keys_cache()
    assert await keys.effective_key("openai", session=session) == NEW_DB_SECRET


async def test_effective_key_sync_reads_the_cache_then_the_environment(
    session: AsyncSession, byok_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", ENV_SECRET)
    get_settings.cache_clear()

    assert keys.effective_key_sync("openai") == ENV_SECRET

    await store_key(session, "openai", DB_SECRET)
    await keys.refresh_cache(session=session)
    assert keys.effective_key_sync("openai") == DB_SECRET


async def test_a_database_failure_degrades_to_the_environment(
    session: AsyncSession, byok_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", ENV_SECRET)
    get_settings.cache_clear()

    async def unavailable(*_args: object, **_kwargs: object) -> None:
        raise OperationalError("SELECT 1", {}, Exception("database down"))

    monkeypatch.setattr(keys, "_read_credential", unavailable)
    assert await keys.effective_key("openai", session=session) == ENV_SECRET


async def test_an_unreadable_credential_is_surfaced_not_replaced(
    session: AsyncSession, byok_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    await store_key(session, "openai", DB_SECRET)

    monkeypatch.setenv("EP_BYOK_SECRET", "another-master-key-0123456789abcdef")
    get_settings.cache_clear()
    keys.invalidate_keys_cache()

    with pytest.raises(crypto.CredentialDecodeError):
        await keys.effective_key("openai", session=session)


# --------------------------------------------------------------------------- #
# Status and snapshot (plan §1)
# --------------------------------------------------------------------------- #
async def test_status_reports_the_database_source(
    session: AsyncSession, byok_env: None
) -> None:
    stamp = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    await store.upsert(
        session,
        "openai",
        ciphertext=envelope("openai", DB_SECRET),
        last4=crypto.last4(DB_SECRET),
        validated_at=stamp,
    )

    row = await keys.status("openai", session=session)
    assert row.id == "openai"
    assert row.label == "OpenAI"
    assert row.configured is True
    assert row.source == "db"
    assert row.last4 == "cdef"
    assert row.validated_at is not None
    assert as_utc(row.validated_at) == stamp
    assert row.error is None


async def test_status_reports_the_environment_source(
    session: AsyncSession, byok_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", ENV_SECRET)
    get_settings.cache_clear()

    row = await keys.status("openrouter", session=session)
    assert row.configured is True
    assert row.source == "env"
    assert row.last4 == "cdef"
    assert row.validated_at is None


async def test_status_is_not_configured_without_any_source(
    session: AsyncSession, byok_env: None
) -> None:
    row = await keys.status("openai", session=session)
    assert row.configured is False
    assert row.source is None
    assert row.last4 is None


async def test_status_reports_an_unreadable_credential(
    session: AsyncSession, byok_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    await store_key(session, "openai", DB_SECRET)
    monkeypatch.setenv("EP_BYOK_SECRET", "another-master-key-0123456789abcdef")
    get_settings.cache_clear()
    keys.invalidate_keys_cache()

    row = await keys.status("openai", session=session)
    assert row.configured is False
    assert row.source is None
    assert row.error == keys.UNREADABLE_ERROR
    assert DB_SECRET not in (row.error or "")


async def test_statuses_cover_both_providers_in_order(
    session: AsyncSession, byok_env: None
) -> None:
    rows = await keys.statuses(session=session)
    assert [row.id for row in rows] == ["openai", "openrouter"]
    assert all(row.configured is False for row in rows)


async def test_keys_snapshot_returns_only_the_configured_keys(
    session: AsyncSession, byok_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", ENV_SECRET)
    get_settings.cache_clear()
    await store_key(session, "openai", DB_SECRET)

    snapshot = await keys.keys_snapshot(session=session)
    assert snapshot == {"openai": DB_SECRET, "openrouter": ENV_SECRET}


async def test_keys_snapshot_skips_an_unreadable_credential(
    session: AsyncSession, byok_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    await store_key(session, "openai", DB_SECRET)
    monkeypatch.setenv("OPENAI_API_KEY", ENV_SECRET)
    monkeypatch.setenv("EP_BYOK_SECRET", "another-master-key-0123456789abcdef")
    get_settings.cache_clear()
    keys.invalidate_keys_cache()

    # The unreadable row is never silently swapped for the env key; the operator
    # sees `status().error` and fixes the master key.
    assert await keys.keys_snapshot(session=session) == {}

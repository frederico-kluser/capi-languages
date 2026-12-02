"""Engine and session factory for the ``ep`` schema.

The extension keeps its own ``MetaData`` (see :mod:`app.ext.db.models`) so that
upstream test fixtures never have to know about our 17 tables.  In PostgreSQL
the schema is ``ep``; in SQLite we ``ATTACH`` a second database file as ``ep``,
which keeps the schema-qualified DDL and queries identical in both dialects.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

from app.ext.core.settings import get_settings

EP_SCHEMA = "ep"


def _attach_ep_schema(engine: AsyncEngine, ep_path: Path) -> None:
    """SQLite: attach a side database file as the ``ep`` schema."""

    @event.listens_for(engine.sync_engine, "connect")
    def _on_connect(dbapi_connection: Any, _record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("ATTACH DATABASE ? AS ep", (str(ep_path),))
        cursor.close()


def create_ext_engine(
    url: str | None = None,
    *,
    echo: bool = False,
    ep_path: Path | None = None,
) -> AsyncEngine:
    """Create the async engine used by the extension.

    ``url`` defaults to :attr:`ExtSettings.sqlalchemy_url`.  For SQLite the
    ``ep`` schema lives in ``ep_path`` (a sibling file) or, when ``:memory:`` is
    requested, in the same in-memory database via ``StaticPool``.
    """
    resolved = url or get_settings().sqlalchemy_url
    kwargs: dict[str, Any] = {"echo": echo, "future": True}
    if resolved.startswith("sqlite"):
        if ":memory:" in resolved:
            kwargs["poolclass"] = StaticPool
            kwargs["connect_args"] = {"check_same_thread": False}
            engine = create_async_engine(resolved, **kwargs)
            _attach_ep_schema(engine, Path(":memory:"))
            return engine
        target = ep_path
        if target is None:
            main_path = Path(resolved.split("///", 1)[-1])
            target = main_path.with_name(f"{main_path.stem}.ep{main_path.suffix or '.db'}")
        target.parent.mkdir(parents=True, exist_ok=True)
        engine = create_async_engine(resolved, **kwargs)
        _attach_ep_schema(engine, target)
        return engine
    return create_async_engine(resolved, **kwargs)


def session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


_engine: AsyncEngine | None = None
_factory: async_sessionmaker[AsyncSession] | None = None


def get_engine() -> AsyncEngine:
    """Lazily created process-wide engine (used by routers and workers)."""
    global _engine, _factory
    if _engine is None:
        _engine = create_ext_engine()
        _factory = session_factory(_engine)
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _factory
    if _factory is None:
        get_engine()
    assert _factory is not None  # noqa: S101 - invariant after get_engine()
    return _factory


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """Transactional session scope used by workers and background jobs."""
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def dispose_engine() -> None:
    """Dispose the process-wide engine (tests and shutdown hooks)."""
    global _engine, _factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _factory = None


async def ensure_schema(engine: AsyncEngine) -> None:
    """Create the ``ep`` schema objects from the ORM metadata.

    PostgreSQL deployments get their schema from Alembic (ADR-007); this helper
    exists for SQLite tests and for the ``EP_TEST_MODE`` bootstrap.
    """
    register_ext_models()
    from app.ext.db.models import ExtBase  # local import: avoid a cycle

    async with engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            await connection.execute(text("CREATE SCHEMA IF NOT EXISTS ep"))
        await connection.run_sync(ExtBase.metadata.create_all)


def register_ext_models() -> None:
    """Import every module that declares an ``ExtBase`` table.

    SQLAlchemy only knows a table after its module is imported.  The foundation
    models are imported by :mod:`app.ext.db.models`; the BYOK table lives in
    :mod:`app.ext.providers.store` (plan §2), so both the test bootstrap
    (:func:`ensure_schema`) and the schema comparison call this helper.
    """
    from app.ext.db import models as _models  # noqa: F401 - registers the tables
    from app.ext.providers import store as _store  # noqa: F401 - registers the BYOK table

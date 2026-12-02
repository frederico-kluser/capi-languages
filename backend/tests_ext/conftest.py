"""Fixtures for the extension suite (SQLite with an attached ``ep`` schema)."""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
for path in (str(BACKEND_DIR), str(REPO_ROOT)):
    if path not in sys.path:
        sys.path.insert(0, path)

from app.ext.core import config as ext_config  # noqa: E402
from app.ext.core.settings import get_settings  # noqa: E402
from app.ext.db.models import ExtBase  # noqa: E402
from app.ext.db.session import (  # noqa: E402
    create_ext_engine,
    ensure_schema,
    session_factory,
)
from app.ext.events.bus import EventBus, set_bus  # noqa: E402


def install_fork_capt_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    """Re-enable CAPT in the budget flags for the kept-for-forks acoustic path.

    The canonical ``capt_primary`` profile is ``provider: none`` (plan BYOK §0.5),
    so the budget flag is off and the code reports pronunciation as *not measured*.
    Tests that exercise the kept acoustic code (insights v2, CEFR audit, dossier)
    call this helper to run as a fork that re-enabled CAPT.
    """
    real_profile_flags = ext_config.profile_flags

    def profile_flags(name: str | None = None) -> dict:
        data = dict(real_profile_flags(name))
        data["capt_primary"] = True
        return data

    monkeypatch.setattr(ext_config, "profile_flags", profile_flags)


@pytest.fixture(autouse=True)
def ext_environment(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    """Point the extension at this checkout and keep it in memory-only mode."""
    monkeypatch.setenv("EP_REPO_ROOT", str(REPO_ROOT))
    monkeypatch.setenv("EP_EVENT_TRANSPORT", "memory")
    monkeypatch.setenv("EP_TEST_MODE", "true")
    monkeypatch.setenv("EP_DATABASE_URL", "")
    get_settings.cache_clear()
    ext_config.clear_config_cache()
    yield
    get_settings.cache_clear()
    ext_config.clear_config_cache()


@pytest_asyncio.fixture
async def engine(tmp_path: Path):
    """A SQLite engine whose ``ep`` schema lives in a sibling database file."""
    url = f"sqlite+aiosqlite:///{(tmp_path / 'main.db').as_posix()}"
    ext_engine = create_ext_engine(url)
    await ensure_schema(ext_engine)
    yield ext_engine
    await ext_engine.dispose()


@pytest_asyncio.fixture
async def session(engine):
    factory = session_factory(engine)
    async with factory() as db_session:
        yield db_session


@pytest.fixture
def bus() -> EventBus:
    """Deterministic in-memory bus (no backoff sleeps) with a clean registry."""
    in_memory = EventBus.memory(backoff_s=(0.0, 0.0, 0.0))
    set_bus(in_memory)
    yield in_memory
    set_bus(None)


@pytest.fixture
def ext_base():
    return ExtBase

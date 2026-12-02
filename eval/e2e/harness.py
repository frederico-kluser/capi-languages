"""Process bootstrap of the closed-loop E2E (ROADMAP §7 T9.1).

The suite talks to the **real** modules, so it boots them the way the process
does: environment first, then the process-wide engine/bus/router/TTS service.
Nothing here opens a socket: the bus is the in-memory transport, the TTS service
is ``memory_service()`` (fake providers + in-memory object store) and the LLM is
a :class:`llm_router.FakeRouter` unless ``--live`` says otherwise.

The caller owns the lifecycle:

    await start(database_url="sqlite+aiosqlite:///./e2e.db")
    try:
        ...run...
    finally:
        await stop()
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: Environment contract of an offline run (the same knobs ``tests_ext`` uses).
OFFLINE_ENV: dict[str, str] = {
    "EP_TEST_MODE": "true",
    "EP_EVENT_TRANSPORT": "memory",
    "EP_TTS_STORE": "memory",
    "EP_ANKI_ENABLED": "false",
    "EP_EPISODE_ENABLED": "false",
}


@dataclass(frozen=True, slots=True)
class OfflineInstall:
    """The process-wide providers a run installed (kept to restore them)."""

    router: Any
    tts: Any
    audio_store: Any
    bus: Any
    tts_usage: list[Any]


def prepare_environment(
    database_url: str | None = None,
    *,
    workdir: str | Path | None = None,
    offline: bool = True,
) -> Path:
    """Point the extension at the checkout and at a throwaway database.

    Sets the offline environment contract *before* the settings singleton is read
    and clears both caches, so a caller that imported the app modules earlier (the
    pytest suite) still gets a clean configuration.  Returns the repository root.

    ``offline=False`` removes the test-mode switches so ``--live`` talks to the
    real providers (the keys still have to be in the environment); the event bus
    stays in memory because the scenario is one process.
    """
    repo_root = Path(__file__).resolve().parents[2]
    os.environ["EP_REPO_ROOT"] = str(repo_root)
    if offline:
        for key, value in OFFLINE_ENV.items():
            os.environ.setdefault(key, value)
    else:
        os.environ.pop("EP_TEST_MODE", None)
        os.environ["EP_EVENT_TRANSPORT"] = "memory"
        os.environ["EP_TTS_STORE"] = "memory"
    if database_url is None:
        base = Path(workdir) if workdir is not None else Path(tempfile.mkdtemp(prefix="ep-e2e-"))
        base.mkdir(parents=True, exist_ok=True)
        database_url = f"sqlite+aiosqlite:///{(base / 'e2e.db').as_posix()}"
    os.environ["EP_DATABASE_URL"] = database_url
    _clear_caches()
    return repo_root


def _clear_caches() -> None:
    from app.ext.core import config as ext_config
    from app.ext.core.settings import get_settings

    get_settings.cache_clear()
    ext_config.clear_config_cache()


async def start() -> None:
    """Create the ``ep`` schema on the process engine (SQLite attached schema)."""
    from app.ext.db.session import dispose_engine, ensure_schema, get_engine

    await dispose_engine()
    engine = get_engine()
    await ensure_schema(engine)


async def stop() -> None:
    """Dispose the process engine (safe to call twice)."""
    from app.ext.db.session import dispose_engine

    await dispose_engine()


def install_offline() -> OfflineInstall:
    """Install the deterministic providers (idempotent, restores in :func:`uninstall`)."""
    from eval.e2e import fixtures

    # The E2E drives the fork CAPT path; the canonical catalogue disables CAPT.
    fixtures.install_fork_capt_profile()

    from app.ext.events.bus import EventBus, set_bus
    from app.ext.tts import set_service
    from app.ext.tts.cache import MemoryTTSStore
    from app.ext.tts.providers import FakeTTSAdapter
    from app.ext.tts.service import TTSService
    from app.ext.verbatim.storage import UtteranceAudioStore, set_audio_store
    from llm_router import FakeRouter, set_router

    router = FakeRouter()
    set_router(router)
    # The usage sink keeps the TTS ledger rows out of the caller's transaction.
    # On SQLite the insight transaction owns the only write lock, so a nested
    # ``record_usage`` scope would time out; the caller flushes the records right
    # after the commit through the same real ``record_usage`` function.
    tts_usage: list[Any] = []

    async def sink(record: Any) -> None:
        tts_usage.append(record)

    tts = TTSService(
        adapters={
            "openai": FakeTTSAdapter(name="openai"),
        },
        store=MemoryTTSStore(bucket="ep-e2e"),
        usage_sink=sink,
    )
    set_service(tts)
    audio_store = UtteranceAudioStore(MemoryTTSStore(bucket="ep-e2e"))
    set_audio_store(audio_store)
    # No real backoff: an E2E handler failure must surface at once, not sleep 12 s.
    bus = EventBus.memory(backoff_s=(0.0, 0.0, 0.0))
    set_bus(bus)
    return OfflineInstall(
        router=router, tts=tts, audio_store=audio_store, bus=bus, tts_usage=tts_usage
    )


async def flush_tts_usage(records: list[Any]) -> int:
    """Write the collected TTS usage records into ``ep.provider_usage`` (T2.3).

    Called **after** the transaction that generated the audio committed: the
    records go through the real ``record_usage`` function, one own scope each.
    Returns how many rows were written.
    """
    from app.ext.tts.service import record_usage

    written = 0
    seen: list[Any] = []
    while records:
        record = records.pop(0)
        try:
            await record_usage(record)
            written += 1
        except Exception:  # noqa: BLE001 - telemetry never fails the E2E
            seen.append(record)
    records.extend(seen)
    return written


def uninstall() -> None:
    """Remove the process-wide providers installed by :func:`install_offline`."""
    from app.ext.db.session import dispose_engine  # noqa: F401 - imported for symmetry
    from app.ext.events.bus import set_bus
    from app.ext.tts import set_service
    from app.ext.verbatim.storage import set_audio_store
    from llm_router import set_router

    set_router(None)
    set_service(None)
    set_audio_store(None)
    set_bus(None)
    _clear_caches()


__all__ = [
    "OFFLINE_ENV",
    "OfflineInstall",
    "install_offline",
    "prepare_environment",
    "start",
    "stop",
    "uninstall",
]

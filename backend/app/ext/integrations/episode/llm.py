"""Late binding to :mod:`llm_router` (ROADMAP T2.1, §3.1, §7 T7.4).

``packages/llm_router`` is a sibling package of ``backend/``: deployments install
it, the local checkout only has it on the filesystem, and importing it at module
load time would make the backend unimportable in a checkout that never ran
``pip install -e packages/llm_router``.  The import is therefore deferred and the
checkout path is added once.  Every caller injects a router in tests anyway,
which keeps the suite offline and deterministic.
"""

from __future__ import annotations

import sys
from functools import lru_cache
from typing import Any

from app.ext.core.config import repo_root
from app.ext.integrations.episode.errors import EpisodeConfigError

#: Local checkout path of the router package (deployments install it instead).
LOCAL_ROUTER_PATH = "packages/llm_router"


@lru_cache(maxsize=1)
def llm_module() -> Any:
    """The imported :mod:`llm_router` module, adding the checkout path if needed."""
    try:
        import llm_router
    except ImportError:
        local = repo_root() / LOCAL_ROUTER_PATH
        if not local.is_dir():
            raise EpisodeConfigError(
                "llm_router is not importable and packages/llm_router is missing; "
                "run `pip install -e packages/llm_router` (ROADMAP T2.1)"
            ) from None
        if str(local) not in sys.path:
            sys.path.insert(0, str(local))
        import llm_router
    return llm_router


def default_router() -> Any:
    """Process-wide router (``FakeRouter`` in tests and without API keys)."""
    return llm_module().get_router()


def message(role: str, content: str) -> Any:
    """One :class:`llm_router.Message` of the episode conversation."""
    return llm_module().Message(role=role, content=content)


__all__ = ["LOCAL_ROUTER_PATH", "default_router", "llm_module", "message"]

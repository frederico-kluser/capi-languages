"""``llm_router`` — the only way the system talks to an LLM (ROADMAP T2.1, ADR-003).

Two providers, one interface:

* **OpenRouter** (``https://openrouter.ai/api/v1``) carries every text/reasoning
  request, with a sticky ``session_id`` for KV-cache reuse, a latency
  preference and structured outputs;
* **OpenAI direct** carries Realtime (WebRTC) and the Responses API, because
  OpenRouter does not route Realtime (K2 §5, armadilha 2).

Profiles (``voice_fast``, ``voice_nuance``, ``diagnostic_frontier``,
``realtime``, ``embeddings``) are read from ``config/providers.yaml`` — never
hardcoded (preâmbulo, rule 5).

The module exposes:

    >>> from llm_router import get_router
    >>> router = get_router()
    >>> await router.complete("voice_fast", [Message("system", "...")])

In tests (``EP_TEST_MODE``) or without API keys, :func:`get_router` returns a
deterministic :class:`FakeRouter`, so the suite never spends money and never
depends on the network.
"""

from __future__ import annotations

from llm_router.fake import FakeRouter
from llm_router.router import (
    LLMRouter,
    Router,
    build_router,
    get_router,
    set_router,
)
from llm_router.types import (
    Completion,
    LLMConfigurationError,
    LLMError,
    Message,
    ProviderError,
    RealtimeToken,
    SchemaValidationError,
    StructuredResult,
    Usage,
)

__all__ = [
    "Completion",
    "FakeRouter",
    "LLMConfigurationError",
    "LLMError",
    "LLMRouter",
    "Message",
    "ProviderError",
    "RealtimeToken",
    "Router",
    "SchemaValidationError",
    "StructuredResult",
    "Usage",
    "build_router",
    "get_router",
    "set_router",
]

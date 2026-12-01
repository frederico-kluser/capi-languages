"""The LLM hop of the cascade: ``llm_router.stream`` behind a protocol (T3.3, T2.1).

The worker does **not** import ``app.ext``: it has its own settings, its own copy
of the profile table (``config/providers.yaml``, read-only) and the ``llm_router``
package installed in its image.  :class:`LLMRouterAdapter` is a two-line
translation between :class:`voice_engine.context.Message` and
``llm_router.Message``; the pipeline only ever calls ``stream`` **once per turn**
(one paid request, one TTFT measurement, no retries that would double-bill).

``build_llm`` is the only place that reads provider keys, and it fails with
:class:`EngineDependencyError` when the router package or a key is missing, so a
misconfigured worker crashes at start-up instead of mid-conversation.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from voice_engine.config import Settings
from voice_engine.context import Message
from voice_engine.errors import EngineDependencyError

logger = logging.getLogger(__name__)


@runtime_checkable
class LLM(Protocol):
    """Text-only streaming chat used by the cascade."""

    profile: str

    def stream(
        self, messages: Sequence[Message], *, session_id: str | None = None
    ) -> AsyncIterator[str]:
        """Yield the answer's text deltas in order."""
        ...


@dataclass
class LLMRouterAdapter:
    """``llm_router`` streaming behind :class:`LLM` (one request per turn)."""

    router: Any
    profile: str
    max_tokens: int | None = None
    temperature: float | None = None

    async def stream(
        self, messages: Sequence[Message], *, session_id: str | None = None
    ) -> AsyncIterator[str]:
        """Translate our messages and stream the router's deltas unchanged."""
        # The adapters serialise a message with ``.as_dict()`` only, which our
        # dataclass provides: passing it directly keeps ``llm_router`` an
        # optional import (the module is not installed on every machine).
        payload = list(messages)
        options: dict[str, Any] = {}
        if self.max_tokens is not None:
            options["max_tokens"] = self.max_tokens
        if self.temperature is not None:
            options["temperature"] = self.temperature
        if session_id:
            options["session_id"] = session_id
        async for delta in self.router.stream(self.profile, payload, **options):
            yield delta


def build_llm(settings: Settings, *, profile: str, session_id: str | None = None) -> LLM:
    """Build the real router for ``profile`` from the worker's environment.

    ``profile`` comes from the ``GET /context`` answer (``profile.llm.profile``),
    never from a constant in this file.  ``session_id`` is deliberately *not*
    captured here: the pipeline passes it per call, which is how OpenRouter's
    sticky routing (``session_id``) keeps the prompt cache warm (T2.1).
    """
    if not settings.has_llm:
        raise EngineDependencyError(
            "no LLM key configured: set OPENROUTER_API_KEY (or OPENAI_API_KEY) in the worker"
        )
    try:
        from llm_router import Router
        from llm_router.openai_adapter import OpenAIAdapter
        from llm_router.openrouter_adapter import OpenRouterAdapter
    except ImportError as error:  # pragma: no cover - depends on the image
        raise EngineDependencyError(
            "llm_router is not installed in the worker image: "
            "`pip install ../../packages/llm_router` (see services/voice-engine/requirements.txt)"
        ) from error

    path = settings.providers_path()
    if path is None:
        raise EngineDependencyError(
            "config/providers.yaml is not available in the worker: mount it or set "
            "EP_PROVIDERS_CONFIG (the model ids are generated from the ROADMAP, §3.6)"
        )
    import yaml  # local import: only the real adapter needs it

    catalog = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    adapters: dict[str, Any] = {}
    if settings.openrouter_api_key:
        kwargs: dict[str, Any] = {"api_key": settings.openrouter_api_key}
        if settings.openrouter_base_url:
            kwargs["base_url"] = settings.openrouter_base_url
        adapters["openrouter"] = OpenRouterAdapter(**kwargs)
    if settings.openai_api_key:
        kwargs = {"api_key": settings.openai_api_key}
        if settings.openai_base_url:
            kwargs["base_url"] = settings.openai_base_url
        adapters["openai"] = OpenAIAdapter(**kwargs)
    logger.info("llm_router built for profile %s (%s adapters)", profile, len(adapters))
    return LLMRouterAdapter(router=Router(adapters=adapters, catalog=catalog), profile=profile)


__all__ = ["LLM", "LLMRouterAdapter", "build_llm"]

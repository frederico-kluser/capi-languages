"""Router interface plus provider selection (ROADMAP T2.1)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import Any, Protocol, runtime_checkable

from llm_router.types import (
    Completion,
    LLMConfigurationError,
    Message,
    StructuredResult,
    Usage,
)


@runtime_checkable
class LLMRouter(Protocol):
    """Everything the product needs from an LLM."""

    async def complete(
        self,
        profile: str,
        messages: Sequence[Message],
        *,
        session_id: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        **kwargs: Any,
    ) -> Completion: ...

    def stream(
        self,
        profile: str,
        messages: Sequence[Message],
        *,
        session_id: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[str]: ...

    async def structured(
        self,
        profile: str,
        messages: Sequence[Message],
        schema: dict[str, Any],
        *,
        schema_name: str = "output",
        session_id: str | None = None,
        max_retries: int = 1,
        **kwargs: Any,
    ) -> StructuredResult: ...

    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...

    async def aclose(self) -> None: ...


def _keys_configured() -> bool:
    from app.ext.core.settings import get_settings

    settings = get_settings()
    return bool(settings.OPENROUTER_API_KEY or settings.OPENAI_API_KEY)


class Router:
    """Facade that picks the right adapter per profile.

    The real adapters are injected by :func:`build_router`; this class only
    owns the decision of *which* provider answers a profile, using
    ``config/providers.yaml`` (``provider: openrouter | openai``).
    """

    def __init__(self, adapters: dict[str, LLMRouter], catalog: dict[str, Any]) -> None:
        self._adapters = adapters
        self._catalog = catalog or {}

    def adapter_for(self, profile: str) -> LLMRouter:
        spec = (self._catalog.get("profiles") or {}).get(profile)
        if spec is None:
            raise LLMConfigurationError(f"unknown profile {profile!r}")
        provider = str(spec.get("provider", "")).lower()
        try:
            return self._adapters[provider]
        except KeyError as error:
            raise LLMConfigurationError(
                f"no adapter for provider {provider!r} (profile {profile!r})"
            ) from error

    def profiles(self) -> dict[str, str]:
        """``profile -> provider`` from the catalog.

        The per-session engine selector (T2.1, "alterna OpenRouter ↔ OpenAI sem
        reiniciar") only has to pick a profile name: ``voice_fast`` and
        ``voice_nuance`` go to OpenRouter, ``voice_openai`` to OpenAI direct, and
        the router resolves the adapter on every call.
        """
        profiles = self._catalog.get("profiles") or {}
        return {
            str(name): str(spec.get("provider", "")).lower()
            for name, spec in profiles.items()
            if isinstance(spec, dict)
        }

    async def complete(
        self, profile: str, messages: Sequence[Message], **kwargs: Any
    ) -> Completion:
        return await self.adapter_for(profile).complete(profile, messages, **kwargs)

    async def structured(
        self,
        profile: str,
        messages: Sequence[Message],
        schema: dict[str, Any],
        **kwargs: Any,
    ) -> StructuredResult:
        return await self.adapter_for(profile).structured(profile, messages, schema, **kwargs)

    async def stream(
        self, profile: str, messages: Sequence[Message], **kwargs: Any
    ) -> AsyncIterator[str]:
        async for chunk in self.adapter_for(profile).stream(profile, messages, **kwargs):
            yield chunk

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return await self.adapter_for("embeddings").embed(texts)

    async def aclose(self) -> None:
        for adapter in self._adapters.values():
            await adapter.aclose()


_router: LLMRouter | None = None


def build_router() -> LLMRouter:
    """Build the production router from settings + providers.yaml.

    Falls back to :class:`FakeRouter` when no key is configured, which keeps
    local development and CI free of accidental spend.
    """
    from app.ext.core.settings import get_settings

    settings = get_settings()
    if settings.EP_TEST_MODE or not _keys_configured():
        from llm_router.fake import FakeRouter

        return FakeRouter()

    from app.ext.core.config import providers  # local import: avoid hard dependency

    from llm_router.openai_adapter import OpenAIAdapter
    from llm_router.openrouter_adapter import OpenRouterAdapter

    adapters: dict[str, LLMRouter] = {}
    if settings.OPENROUTER_API_KEY:
        adapters["openrouter"] = OpenRouterAdapter(
            api_key=settings.OPENROUTER_API_KEY, base_url=settings.OPENROUTER_BASE_URL
        )
    if settings.OPENAI_API_KEY:
        adapters["openai"] = OpenAIAdapter(
            api_key=settings.OPENAI_API_KEY, base_url=settings.OPENAI_BASE_URL
        )
    return Router(adapters=adapters, catalog=providers())


def get_router() -> LLMRouter:
    """Process-wide router (lazily created)."""
    global _router
    if _router is None:
        _router = build_router()
    return _router


def set_router(router: LLMRouter | None) -> None:
    """Install a router (tests, workers, or a budget-guarded wrapper)."""
    global _router
    _router = router


#: Small helper kept here so callers do not import ``types`` directly.
def usage_record(usage: Usage) -> dict[str, Any]:
    """Shape a :class:`Usage` for ``ep.provider_usage`` insertion."""
    return {
        "provider": usage.provider,
        "model": usage.model,
        "profile": usage.profile,
        "tokens_in": usage.tokens_in,
        "tokens_out": usage.tokens_out,
        "cache_read_tokens": usage.cache_read_tokens,
        "cost_usd": usage.cost_usd,
        "ttft_ms": usage.ttft_ms,
        "latency_ms": usage.latency_ms,
        "meta": dict(usage.meta),
    }


__all__ = [
    "LLMConfigurationError",
    "LLMRouter",
    "Router",
    "build_router",
    "get_router",
    "set_router",
    "usage_record",
]

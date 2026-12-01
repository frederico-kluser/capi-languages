"""Value objects shared by every router implementation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Role = Literal["system", "user", "assistant", "tool"]


class LLMError(RuntimeError):
    """Base class for router failures."""


class LLMConfigurationError(LLMError):
    """The router cannot route a profile with the configured adapters.

    Raised when a profile is unknown, when ``config/providers.yaml`` cannot be
    read, or when an adapter is asked for something its provider does not serve
    (ROADMAP T2.1, §3.6).
    """


class ProviderError(LLMError):
    """The provider answered with an error (HTTP, timeout, rate limit)."""

    def __init__(self, message: str, *, status_code: int | None = None, provider: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.provider = provider


class SchemaValidationError(LLMError):
    """A structured answer did not match the requested JSON Schema."""

    def __init__(self, message: str, *, errors: list[str] | None = None) -> None:
        super().__init__(message)
        self.errors = errors or []


@dataclass(frozen=True)
class Message:
    """One chat message."""

    role: Role
    content: str

    def as_dict(self) -> dict[str, str]:
        return {"role": self.role, "content": self.content}


@dataclass(frozen=True)
class Usage:
    """What one call cost, in the units telemetry records (T2.3)."""

    provider: str
    model: str
    profile: str
    tokens_in: int = 0
    tokens_out: int = 0
    cache_read_tokens: int = 0
    cost_usd: float = 0.0
    ttft_ms: int | None = None
    latency_ms: int | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def cache_hit(self) -> bool:
        return self.cache_read_tokens > 0


@dataclass(frozen=True)
class Completion:
    """A non-streaming answer."""

    text: str
    usage: Usage


@dataclass(frozen=True)
class StructuredResult:
    """A validated JSON answer."""

    data: dict[str, Any]
    usage: Usage
    attempts: int = 1


@dataclass(frozen=True)
class RealtimeToken:
    """An ephemeral Realtime credential minted by the worker (ADR-009).

    Only this short-lived ``ek_...`` value may travel to the browser; the real
    provider key stays on the server (ROADMAP §3.1, rule 6).
    """

    value: str
    model: str = ""
    provider: str = "openai"
    expires_at: int | None = None
    session: dict[str, Any] = field(default_factory=dict)

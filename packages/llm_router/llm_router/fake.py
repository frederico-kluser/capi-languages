"""Deterministic router used by tests and offline development.

It never touches the network.  Answers are produced from a small registry of
canned responses keyed by a substring of the user message, so tests can assert
on behaviour without mocking HTTP.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncIterator, Sequence
from typing import Any

from llm_router.types import Completion, Message, SchemaValidationError, StructuredResult, Usage


class FakeRouter:
    """Offline router with queueable responses per profile."""

    def __init__(self, *, default_text: str = "Understood. What is the exact number?") -> None:
        self.default_text = default_text
        self.prompts: list[tuple[str, list[Message]]] = []
        self.completions: dict[str, list[str]] = {}
        self.structured_answers: dict[str, list[dict[str, Any]]] = {}
        self.embeddings: dict[str, list[float]] = {}
        self.failures: dict[str, list[Exception]] = {}
        self.closed = False

    # -- test helpers ------------------------------------------------------
    def queue_completion(self, profile: str, text: str) -> None:
        self.completions.setdefault(profile, []).append(text)

    def queue_structured(self, profile: str, payload: dict[str, Any]) -> None:
        self.structured_answers.setdefault(profile, []).append(payload)

    def queue_failure(self, profile: str, error: Exception) -> None:
        self.failures.setdefault(profile, []).append(error)

    def _usage(self, profile: str, *, tokens_in: int, tokens_out: int) -> Usage:
        return Usage(
            provider="fake",
            model=f"fake/{profile}",
            profile=profile,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost_usd=0.0,
            ttft_ms=1,
            latency_ms=2,
        )

    def _raise_if_queued(self, profile: str) -> None:
        queued = self.failures.get(profile) or []
        if queued:
            raise queued.pop(0)

    # -- LLMRouter ---------------------------------------------------------
    async def complete(
        self,
        profile: str,
        messages: Sequence[Message],
        *,
        session_id: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        **kwargs: Any,
    ) -> Completion:
        self._raise_if_queued(profile)
        self.prompts.append((profile, list(messages)))
        queued = self.completions.get(profile) or []
        text = queued.pop(0) if queued else self.default_text
        usage = self._usage(profile, tokens_in=len(messages), tokens_out=len(text))
        return Completion(text=text, usage=usage)

    async def stream(
        self,
        profile: str,
        messages: Sequence[Message],
        *,
        session_id: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        completion = await self.complete(profile, messages, session_id=session_id)
        for word in completion.text.split(" "):
            yield word + " "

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
    ) -> StructuredResult:
        self._raise_if_queued(profile)
        self.prompts.append((profile, list(messages)))
        queued = self.structured_answers.get(profile) or []
        if queued:
            payload = queued.pop(0)
        else:  # derive a minimal valid object from the schema (required keys only)
            payload = _minimal_object(schema)
        _assert_schema(payload, schema)
        tokens_out = len(json.dumps(payload))
        return StructuredResult(
            data=payload,
            usage=self._usage(profile, tokens_in=len(messages), tokens_out=tokens_out),
        )

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            digest = hashlib.sha256(text.encode()).digest()
            vectors.append([(byte / 255.0) for byte in digest[:8]] * 192)
        return vectors

    async def aclose(self) -> None:
        self.closed = True


def _minimal_object(schema: dict[str, Any]) -> dict[str, Any]:
    """Build the smallest object that satisfies ``required`` (test helper)."""
    result: dict[str, Any] = {}
    for key in schema.get("required", []):
        prop = (schema.get("properties") or {}).get(key, {})
        result[key] = _minimal_value(prop)
    return result


def _minimal_value(prop: dict[str, Any]) -> Any:
    if "const" in prop:
        return prop["const"]
    if "enum" in prop:
        return prop["enum"][0]
    for key in ("anyOf", "oneOf"):
        if key in prop and prop[key]:
            return _minimal_value(prop[key][0])
    kind = prop.get("type")
    if kind == "object":
        return _minimal_object(prop)
    if kind == "array":
        return []
    if kind == "string":
        return prop.get("default", "x")
    if kind in {"integer", "number"}:
        return prop.get("default", 1)
    if kind == "boolean":
        return prop.get("default", True)
    if kind == "null":
        return None
    return None


def _assert_schema(payload: dict[str, Any], schema: dict[str, Any]) -> None:
    try:
        import jsonschema
    except ImportError:  # pragma: no cover - optional in offline installs
        return
    try:
        jsonschema.validate(payload, schema)
    except jsonschema.ValidationError as error:
        raise SchemaValidationError(str(error)) from error

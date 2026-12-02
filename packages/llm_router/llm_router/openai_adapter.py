"""OpenAI direct adapter — Responses API, embeddings and Realtime (ROADMAP T2.1).

OpenRouter carries text and reasoning, but it does not route Realtime S2S and it
restricts the audio endpoints (K2 §5, armadilha 2). Everything OpenAI-specific
lives here:

* ``POST {base_url}/responses`` for text and structured answers — the schema
  goes in ``text.format`` instead of ``response_format``;
* ``POST {base_url}/embeddings`` for the ``embeddings`` profile (ADR-010);
* :meth:`OpenAIAdapter.create_realtime_token` mints the short-lived client
  secret for the worker, so the browser never holds the key (ADR-009,
  ROADMAP §3.1 rule 6).

``OPENAI_BASE_URL`` is honoured for mocks and for an OpenAI-compatible gateway.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from typing import Any

from llm_router._base import ProviderAdapter, elapsed_ms, token_counts
from llm_router.types import LLMConfigurationError, Message, ProviderError, RealtimeToken

#: Mirrors ``OPENAI_BASE_URL`` in ``app.ext.core.settings``.
DEFAULT_BASE_URL = "https://api.openai.com/v1"


class OpenAIAdapter(ProviderAdapter):
    """``/responses`` for text, ``/embeddings`` for vectors, ``/realtime`` tokens."""

    provider = "openai"

    # -- construction ------------------------------------------------------
    @classmethod
    def from_effective_key(
        cls,
        *,
        base_url: str = DEFAULT_BASE_URL,
        catalog: Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> OpenAIAdapter:
        """Build the adapter with the effective key (BYOK database > environment).

        :func:`llm_router.router.build_router` and any worker that needs the
        adapter directly go through here so a key saved in the site is honoured
        without a redeploy (plan §2).  The key never leaves the process.
        """
        from llm_router._keys import effective_key

        api_key = effective_key("openai")
        if not api_key:
            raise LLMConfigurationError(
                "OPENAI_API_KEY is not configured: save the key in the BYOK screen "
                "or set the environment fallback (§3.9)"
            )
        return cls(api_key=api_key, base_url=base_url, catalog=catalog, **kwargs)

    # -- payload -----------------------------------------------------------
    def _completion_path(self, profile: str) -> str:
        return "responses"

    def _payload(
        self,
        profile: str,
        messages: Sequence[Message],
        *,
        stream: bool,
        text_schema: tuple[dict[str, Any], str] | None,
        session_id: str | None,
        max_tokens: int | None,
        temperature: float | None,
        extra: Mapping[str, Any],
    ) -> dict[str, Any]:
        spec = self.spec(profile)
        body: dict[str, Any] = {
            "model": spec.get("model"),
            "input": [
                {"role": message.role, "content": message.content} for message in messages
            ],
            # Learner conversations are not stored by the provider (ROADMAP §3.1).
            "store": False,
        }
        if stream:
            body["stream"] = True
        if max_tokens:
            body["max_output_tokens"] = int(max_tokens)
        if temperature is not None:
            body["temperature"] = float(temperature)
        if text_schema is not None:
            schema, name = text_schema
            body["text"] = {
                "format": {
                    "type": "json_schema",
                    "name": name,
                    "schema": schema,
                    "strict": True,
                }
            }
        body.update({key: value for key, value in extra.items() if value is not None})
        return body

    # -- response ----------------------------------------------------------
    def _text_from_response(self, data: Mapping[str, Any]) -> str:
        shortcut = data.get("output_text")
        if isinstance(shortcut, str) and shortcut:
            return shortcut
        output = data.get("output")
        if not isinstance(output, list):
            return ""
        parts: list[str] = []
        for item in output:
            if not isinstance(item, Mapping) or item.get("type") != "message":
                continue
            content = item.get("content")
            if not isinstance(content, list):
                continue
            for part in content:
                if isinstance(part, Mapping) and part.get("type") in {"output_text", "text"}:
                    parts.append(str(part.get("text") or ""))
        return "".join(parts)

    def _stream_text(self, event: Mapping[str, Any]) -> str:
        if event.get("type") == "response.output_text.delta":
            delta = event.get("delta")
            return delta if isinstance(delta, str) else ""
        return ""

    def _stream_usage(self, event: Mapping[str, Any]) -> Mapping[str, Any] | None:
        if event.get("type") not in {"response.completed", "response.incomplete"}:
            return None
        response = event.get("response")
        if not isinstance(response, Mapping):
            return None
        usage = response.get("usage")
        return usage if isinstance(usage, Mapping) else None

    def _meta(self, data: Mapping[str, Any]) -> dict[str, Any]:
        meta: dict[str, Any] = {}
        if isinstance(data.get("id"), str):
            meta["provider_request_id"] = data["id"]
        if isinstance(data.get("status"), str):
            meta["status"] = data["status"]
        return meta

    # -- embeddings --------------------------------------------------------
    async def embed(
        self, texts: Sequence[str], *, profile: str = "embeddings"
    ) -> list[list[float]]:
        """Embed ``texts`` in one request, preserving the caller's order.

        When the profile pins ``params.dimensions`` (ADR-010: ``1536`` for the
        pgvector column) it travels in the body, so ``text-embedding-3-large``
        (default 3072) is truncated to the index width instead of being
        silently rejected at insert time.
        """
        started = time.perf_counter()
        spec = self.spec(profile)
        params = spec.get("params") or {}
        payload: dict[str, Any] = {
            "model": spec.get("model"),
            "input": list(texts),
            "encoding_format": "float",
        }
        dimensions = params.get("dimensions")
        if dimensions is not None:
            payload["dimensions"] = int(dimensions)
        data = await self._post_json("embeddings", payload, profile=profile)
        rows = data.get("data")
        if not isinstance(rows, list) or len(rows) != len(texts):
            raise ProviderError(
                f"openai embeddings returned {len(rows) if isinstance(rows, list) else 0} "
                f"vectors for {len(texts)} inputs",
                provider=self.provider,
            )
        ordered = sorted(
            (row for row in rows if isinstance(row, Mapping)),
            key=lambda row: int(row.get("index") or 0),
        )
        vectors = [list(row.get("embedding") or []) for row in ordered]
        tokens_in, _, _ = token_counts(data.get("usage"))
        usage = self.build_usage(
            profile,
            tokens_in=tokens_in,
            tokens_out=0,
            ttft_ms=None,
            latency_ms=elapsed_ms(started),
            meta={"embeddings": len(vectors), **self._meta(data)},
        )
        await self._remember(usage)
        return vectors

    # -- realtime ----------------------------------------------------------
    async def create_realtime_token(
        self,
        *,
        profile: str = "realtime",
        instructions: str | None = None,
        session: Mapping[str, Any] | None = None,
        expires_in_s: int | None = None,
    ) -> RealtimeToken:
        """Mint an ephemeral Realtime client secret for the worker (ADR-009).

        The worker calls this with the server-side key and forwards only the
        returned ``ek_...`` value to the browser; ADR-009 keeps Modo B
        server-side for exactly this reason (ROADMAP §3.1, rule 6). Turn
        detection comes from the ``realtime`` profile of ``providers.yaml``,
        translated into the ``session.audio.input`` shape the API expects.
        """
        spec = self.spec(profile)
        model = str(spec.get("model") or "")
        session_body: dict[str, Any] = {"type": "realtime", "model": model}
        params = spec.get("params") or {}
        turn_detection = params.get("turn_detection")
        if isinstance(turn_detection, Mapping):
            session_body["audio"] = {"input": {"turn_detection": dict(turn_detection)}}
        if instructions:
            session_body["instructions"] = instructions
        if session:
            session_body.update(dict(session))
        payload: dict[str, Any] = {"session": session_body}
        if expires_in_s:
            payload["expires_after"] = {
                "anchor": "created_at",
                "seconds": max(1, int(expires_in_s)),
            }
        data = await self._post_json("realtime/client_secrets", payload, profile=profile)
        value = data.get("value")
        if not isinstance(value, str) or not value:
            raise ProviderError("openai returned no realtime client secret", provider=self.provider)
        return RealtimeToken(
            value=value,
            model=model,
            provider=self.provider,
            expires_at=_as_optional_int(data.get("expires_at")),
            session=dict(data.get("session") or {}),
        )


def _as_optional_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None

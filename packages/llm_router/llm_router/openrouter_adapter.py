"""OpenRouter adapter — every text and reasoning call (ROADMAP T2.1, K2 §2.2).

The three OpenRouter practices that make prompt caching actually pay off:

* a constant ``session_id`` per voice session pins the request to one provider
  endpoint for ten minutes, so the cached prefix stays warm (K2 §2.2, item 1);
* ``provider.preferred_max_latency`` only *reorders* the candidates — it never
  excludes them, so a slow host cannot turn into a hard error (item 2);
* ``provider.order`` is never sent: a fixed order cancels sticky routing and
  with it the cache discount (K2 §2.2 item 1 and §5 armadilha 5).

Structured output uses ``response_format: {"type": "json_schema", ...}`` together
with ``provider.require_parameters: true``, so only providers that honour a full
JSON Schema are allowed to answer (K2 §2.2, item 3).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from llm_router._base import ProviderAdapter
from llm_router.types import LLMConfigurationError, Message

#: Mirrors ``OPENROUTER_BASE_URL`` in ``app.ext.core.settings``.
DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
#: OpenRouter documents a 256-character ceiling for the sticky routing key.
SESSION_ID_MAX_LENGTH = 256


class OpenRouterAdapter(ProviderAdapter):
    """``POST {base_url}/chat/completions`` with sticky routing and SSE."""

    provider = "openrouter"

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
        site_url: str | None = None,
        app_name: str | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(api_key=api_key, base_url=base_url, **kwargs)
        self._site_url = site_url
        self._app_name = app_name

    # -- payload -----------------------------------------------------------
    def _completion_path(self, profile: str) -> str:
        return "chat/completions"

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
        params = spec.get("params") or {}
        body: dict[str, Any] = {
            "model": spec.get("model"),
            "messages": [message.as_dict() for message in messages],
        }
        provider = dict(params.get("provider") or {})
        provider.pop("order", None)  # K2 §2.2: a fixed order disables sticky routing
        if provider:
            body["provider"] = provider
        sticky = self._sticky_session(profile, session_id)
        if sticky:
            body["session_id"] = sticky
        if stream:
            body["stream"] = True
            body["stream_options"] = {"include_usage": True}
        if max_tokens:
            body["max_tokens"] = int(max_tokens)
        if temperature is not None:
            body["temperature"] = float(temperature)
        if text_schema is not None:
            schema, name = text_schema
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": name, "schema": schema, "strict": True},
            }
            body["provider"] = {**body.get("provider", {}), "require_parameters": True}
        body.update({key: value for key, value in extra.items() if value is not None})
        return body

    def _sticky_session(self, profile: str, session_id: str | None) -> str | None:
        """The session key, only for profiles that ask for sticky routing."""
        if not session_id:
            return None
        params = self.spec(profile).get("params") or {}
        if not params.get("session_sticky"):
            return None
        return session_id[:SESSION_ID_MAX_LENGTH]

    # -- response ----------------------------------------------------------
    def _text_from_response(self, data: Mapping[str, Any]) -> str:
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            return ""
        message = choices[0].get("message") or {}
        content = message.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):  # multimodal answers: keep the text parts
            return "".join(
                str(part.get("text") or "")
                for part in content
                if isinstance(part, Mapping) and part.get("type") in {"text", "output_text"}
            )
        return ""

    def _stream_text(self, event: Mapping[str, Any]) -> str:
        choices = event.get("choices")
        if not isinstance(choices, list) or not choices:
            return ""
        delta = choices[0].get("delta") or {}
        content = delta.get("content")
        return content if isinstance(content, str) else ""

    def _stream_usage(self, event: Mapping[str, Any]) -> Mapping[str, Any] | None:
        usage = event.get("usage")
        return usage if isinstance(usage, Mapping) else None

    def _meta(self, data: Mapping[str, Any]) -> dict[str, Any]:
        meta: dict[str, Any] = {}
        if isinstance(data.get("id"), str):
            meta["provider_request_id"] = data["id"]
        if isinstance(data.get("provider"), str):
            # OpenRouter echoes the provider that actually served the request:
            # a stable value across a session is the cache-stickiness evidence.
            meta["routed_provider"] = data["provider"]
        choices = data.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], Mapping):
            finish_reason = choices[0].get("finish_reason")
            if isinstance(finish_reason, str):
                meta["finish_reason"] = finish_reason
        return meta

    # -- headers -----------------------------------------------------------
    def _extra_headers(self, profile: str, session_id: str | None) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self._site_url:
            headers["HTTP-Referer"] = self._site_url
        if self._app_name:
            headers["X-Title"] = self._app_name
        sticky = self._sticky_session(profile, session_id)
        if sticky:
            # Documented companion of the body parameter; the body wins on conflict.
            headers["x-session-id"] = sticky
        return headers

    # -- unsupported -------------------------------------------------------
    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        raise LLMConfigurationError(
            "OpenRouter does not serve the embeddings profile of this project; "
            "providers.yaml routes 'embeddings' to OpenAI direct (ADR-010)"
        )

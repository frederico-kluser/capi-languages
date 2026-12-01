"""Shared transport for the provider adapters (ROADMAP T2.1, K2 §2.2).

One place owns everything every provider call must do the same way:

* retry ``429``/``5xx`` and transient transport failures with jittered backoff,
  at most :data:`MAX_RETRIES` times;
* map failures to :class:`~llm_router.types.ProviderError` and never let the API
  key reach a log line (ROADMAP §3.1, rule 6);
* turn a provider ``usage`` block into a :class:`~llm_router.types.Usage` priced
  from ``config/providers.yaml`` (never a hardcoded price);
* validate a structured answer locally and, on failure, retry **once** with the
  validation error appended to the conversation (ROADMAP T2.1).

Subclasses only describe payloads and response shapes.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from typing import Any

import httpx

from llm_router.catalog import profile_spec
from llm_router.pricing import TokenPrice
from llm_router.types import (
    Completion,
    LLMConfigurationError,
    Message,
    ProviderError,
    SchemaValidationError,
    StructuredResult,
    Usage,
)

logger = logging.getLogger(__name__)

#: Statuses worth another attempt: rate limits and transient upstream failures.
RETRY_STATUS_CODES = frozenset({408, 409, 425, 429, 500, 502, 503, 504, 529})
#: ROADMAP T2.1: at most two retries, so at most three attempts per call.
MAX_RETRIES = 2
SSE_DONE = "[DONE]"
DEFAULT_TIMEOUT_S = 60.0


def elapsed_ms(started: float) -> int:
    """Milliseconds since a ``time.perf_counter()`` mark, rounded."""
    return int(round((time.perf_counter() - started) * 1000))


def token_counts(payload: Any) -> tuple[int, int, int]:
    """Read ``(tokens_in, tokens_out, cache_read_tokens)`` from a usage block.

    OpenRouter (Chat Completions shape) and OpenAI (Responses shape) name the
    same three numbers differently, so both spellings are accepted. The cached
    count is a *subset* of the input count, exactly as the providers report it.
    """
    if not isinstance(payload, Mapping):
        return (0, 0, 0)
    tokens_in = _as_int(payload.get("prompt_tokens")) or _as_int(payload.get("input_tokens"))
    tokens_out = _as_int(payload.get("completion_tokens")) or _as_int(payload.get("output_tokens"))
    cached = 0
    for key in ("prompt_tokens_details", "input_tokens_details"):
        details = payload.get(key)
        if isinstance(details, Mapping):
            cached = _as_int(details.get("cached_tokens"))
            if cached:
                break
    if not cached:
        cached = _as_int(payload.get("cache_read_input_tokens"))
    return (tokens_in, tokens_out, max(0, cached))


def parse_json_object(answer: str) -> dict[str, Any]:
    """Parse the JSON object a model answered with, tolerating a fenced block."""
    payload = answer.strip()
    if payload.startswith("```"):
        _, _, remainder = payload.partition("\n")
        payload = remainder.strip()
        if payload.endswith("```"):
            payload = payload[: -len("```")].strip()
    if not payload:
        raise SchemaValidationError(
            "empty answer where a JSON object was required",
            errors=["<root>: empty answer where a JSON object was required"],
        )
    try:
        data = json.loads(payload)
    except json.JSONDecodeError as error:
        message = f"answer is not valid JSON: {error.msg}"
        raise SchemaValidationError(message, errors=[f"<root>: {message}"]) from error
    if not isinstance(data, dict):
        message = f"answer must be a JSON object, got {type(data).__name__}"
        raise SchemaValidationError(message, errors=[f"<root>: {message}"])
    return data


def validate_schema(data: Mapping[str, Any], schema: Mapping[str, Any]) -> None:
    """Validate locally before a bad answer can reach a domain service.

    ``jsonschema`` is imported lazily: it is a backend dependency and the import
    stays out of the package's import path for hosts that never ask for
    structured output.
    """
    import jsonschema

    validator = jsonschema.Draft202012Validator(schema)
    failures = sorted(validator.iter_errors(data), key=lambda error: list(error.absolute_path))
    if not failures:
        return
    messages = [
        f"{'/'.join(str(part) for part in error.absolute_path) or '<root>'}: {error.message}"
        for error in failures[:5]
    ]
    raise SchemaValidationError("; ".join(messages), errors=messages)


def http_error(provider: str, response: httpx.Response, *, api_key: str = "") -> ProviderError:
    """Map an error response to a typed, key-free ``ProviderError``."""
    detail = _error_detail(response)
    message = f"{provider} HTTP {response.status_code}: {detail}"
    return ProviderError(
        redact(message, api_key), status_code=response.status_code, provider=provider
    )


def redact(text: str, api_key: str) -> str:
    """Remove the API key from anything that could reach a log or an exception."""
    if api_key and api_key in text:
        return text.replace(api_key, "***")
    return text


class ProviderAdapter:
    """Template for an HTTP provider: retries, accounting and validation."""

    #: Value recorded in ``Usage.provider`` and in every error.
    provider: str = "unknown"

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        catalog: Mapping[str, Any] | None = None,
        timeout_s: float | None = None,
        max_retries: int = MAX_RETRIES,
        backoff_s: Sequence[float] = (0.5, 1.5),
        jitter: float = 0.25,
        max_retry_after_s: float = 8.0,
        client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        rng: random.Random | None = None,
        on_usage: Callable[[Usage], Awaitable[None] | None] | None = None,
    ) -> None:
        if not api_key:
            raise LLMConfigurationError(f"{self.provider} adapter needs an API key")
        self._api_key = api_key
        self.base_url = base_url if base_url.endswith("/") else f"{base_url}/"
        self._catalog = catalog
        self._specs: dict[str, dict[str, Any]] = {}
        self._timeout_s = float(timeout_s) if timeout_s is not None else _default_timeout_s()
        self._max_retries = max(0, int(max_retries))
        self._backoff = tuple(float(value) for value in backoff_s)
        self._jitter = max(0.0, float(jitter))
        self._max_retry_after_s = max(0.0, float(max_retry_after_s))
        self._http = client
        self._sleep = sleep or asyncio.sleep
        self._rng = rng or random.Random()  # noqa: S311 - jitter, not cryptography
        self._on_usage = on_usage
        self._last_usage: Usage | None = None

    # -- introspection -----------------------------------------------------
    @property
    def last_usage(self) -> Usage | None:
        """Usage of the last finished call.

        Streaming has no return value to carry it, so the worker reads it here
        (or installs ``on_usage``) and forwards it to the telemetry of T2.3.
        """
        return self._last_usage

    def spec(self, profile: str) -> dict[str, Any]:
        """The catalog entry of ``profile`` (cached per adapter)."""
        cached = self._specs.get(profile)
        if cached is None:
            cached = profile_spec(profile, catalog=self._catalog)
            self._specs[profile] = cached
        return cached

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
        started = time.perf_counter()
        payload = self._payload(
            profile,
            list(messages),
            stream=False,
            text_schema=None,
            session_id=session_id,
            max_tokens=max_tokens,
            temperature=temperature,
            extra=kwargs,
        )
        data = await self._post_json(
            self._completion_path(profile), payload, profile=profile, session_id=session_id
        )
        tokens_in, tokens_out, cache_read_tokens = token_counts(self._usage_payload(data))
        usage = self.build_usage(
            profile,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cache_read_tokens=cache_read_tokens,
            ttft_ms=None,
            latency_ms=elapsed_ms(started),
            meta=self._meta(data),
        )
        await self._remember(usage)
        return Completion(text=self._text_from_response(data), usage=usage)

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
        """Ask for a JSON Schema answer and validate it locally.

        On a validation failure the answer is appended to the conversation
        together with the validation errors and the request is repeated once
        (ROADMAP T2.1: "1 retry com o erro de validação").
        """
        conversation = list(messages)
        started = time.perf_counter()
        budget = max(0, int(max_retries))
        attempts = 0
        tokens_in = tokens_out = cache_read_tokens = 0
        last_error: SchemaValidationError | None = None
        last_meta: dict[str, Any] = {}
        for attempt in range(budget + 1):
            attempts += 1
            payload = self._payload(
                profile,
                conversation,
                stream=False,
                text_schema=(schema, schema_name),
                session_id=session_id,
                max_tokens=None,
                temperature=None,
                extra=kwargs,
            )
            data = await self._post_json(
                self._completion_path(profile), payload, profile=profile, session_id=session_id
            )
            counts = token_counts(self._usage_payload(data))
            tokens_in += counts[0]
            tokens_out += counts[1]
            cache_read_tokens += counts[2]
            last_meta = self._meta(data)
            answer = self._text_from_response(data)
            try:
                parsed = parse_json_object(answer)
                validate_schema(parsed, schema)
            except SchemaValidationError as error:
                last_error = error
                if attempt >= budget:
                    break
                logger.warning(
                    "%s structured answer rejected (%s); retrying with the validation error",
                    self.provider,
                    error,
                )
                conversation = [
                    *conversation,
                    Message("assistant", answer),
                    Message("user", _retry_prompt(error)),
                ]
                continue
            usage = self.build_usage(
                profile,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                cache_read_tokens=cache_read_tokens,
                ttft_ms=None,
                latency_ms=elapsed_ms(started),
                meta={**last_meta, "attempts": attempts, "structured": True},
            )
            await self._remember(usage)
            return StructuredResult(data=parsed, usage=usage, attempts=attempts)
        usage = self.build_usage(
            profile,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cache_read_tokens=cache_read_tokens,
            ttft_ms=None,
            latency_ms=elapsed_ms(started),
            meta={**last_meta, "attempts": attempts, "structured": True, "failed": True},
        )
        await self._remember(usage)
        raise last_error or SchemaValidationError(
            f"{self.provider} returned no usable structured answer"
        )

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
        """Yield text deltas as they arrive (SSE).

        TTFT is measured to the first non-empty delta, latency to the end of the
        stream, and the resulting :class:`Usage` lands in :attr:`last_usage`.
        """
        started = time.perf_counter()
        ttft_ms: int | None = None
        tokens_in = tokens_out = cache_read_tokens = 0
        payload = self._payload(
            profile,
            list(messages),
            stream=True,
            text_schema=None,
            session_id=session_id,
            max_tokens=max_tokens,
            temperature=temperature,
            extra=kwargs,
        )
        path = self._completion_path(profile)
        async for event in self._stream_events(
            path, payload, profile=profile, session_id=session_id
        ):
            chunk = self._stream_text(event)
            if chunk:
                if ttft_ms is None:
                    ttft_ms = elapsed_ms(started)
                yield chunk
            usage_payload = self._stream_usage(event)
            if usage_payload is not None:
                tokens_in, tokens_out, cache_read_tokens = token_counts(usage_payload)
        usage = self.build_usage(
            profile,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cache_read_tokens=cache_read_tokens,
            ttft_ms=ttft_ms,
            latency_ms=elapsed_ms(started),
            meta={"stream": True},
        )
        await self._remember(usage)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        raise LLMConfigurationError(f"{self.provider} does not serve the embeddings profile")

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    # -- accounting --------------------------------------------------------
    def build_usage(
        self,
        profile: str,
        *,
        tokens_in: int,
        tokens_out: int,
        cache_read_tokens: int = 0,
        ttft_ms: int | None = None,
        latency_ms: int | None = None,
        meta: Mapping[str, Any] | None = None,
    ) -> Usage:
        """Shape one :class:`Usage` with the price read from the catalog."""
        spec = self.spec(profile)
        price = TokenPrice.from_profile(spec)
        details: dict[str, Any] = {"priced": price.priced, "cost_unit": "usd_per_1m_tokens"}
        details.update(meta or {})
        return Usage(
            provider=self.provider,
            model=str(spec.get("model") or ""),
            profile=profile,
            tokens_in=max(0, int(tokens_in)),
            tokens_out=max(0, int(tokens_out)),
            cache_read_tokens=max(0, int(cache_read_tokens)),
            cost_usd=price.cost_usd(
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                cache_read_tokens=cache_read_tokens,
            ),
            ttft_ms=ttft_ms,
            latency_ms=latency_ms,
            meta=details,
        )

    async def _remember(self, usage: Usage) -> None:
        self._last_usage = usage
        if self._on_usage is None:
            return
        outcome = self._on_usage(usage)
        if inspect.isawaitable(outcome):
            await outcome

    # -- HTTP --------------------------------------------------------------
    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(base_url=self.base_url, timeout=self._timeout_s)
        return self._http

    def _headers(self, profile: str, session_id: str | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        headers.update(self._extra_headers(profile, session_id))
        return headers

    async def _post_json(
        self,
        path: str,
        payload: Mapping[str, Any],
        *,
        profile: str,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """POST a JSON body, retrying transient failures with jittered backoff."""
        failure: ProviderError | None = None
        for attempt in range(self._max_retries + 1):
            retry_after: float | None = None
            try:
                response = await self._client().post(
                    path, json=dict(payload), headers=self._headers(profile, session_id)
                )
            except httpx.TimeoutException as error:
                message = f"{self.provider} timed out after {self._timeout_s:g}s"
                failure = ProviderError(
                    f"{message} ({type(error).__name__})",
                    provider=self.provider,
                )
            except httpx.TransportError as error:
                failure = ProviderError(
                    f"{self.provider} transport error: {type(error).__name__}",
                    provider=self.provider,
                )
            else:
                if response.status_code < 400:
                    return self._decode(response)
                failure = http_error(self.provider, response, api_key=self._api_key)
                if response.status_code not in RETRY_STATUS_CODES:
                    raise failure
                retry_after = _retry_after_seconds(response)
            if attempt >= self._max_retries:
                raise failure
            delay = self._delay(attempt, retry_after)
            logger.warning(
                "%s POST %s failed (%s); retry %d/%d in %.2fs",
                self.provider,
                path,
                failure,
                attempt + 1,
                self._max_retries,
                delay,
            )
            await self._sleep(delay)
        raise failure or ProviderError(f"{self.provider} request failed", provider=self.provider)

    async def _stream_events(
        self,
        path: str,
        payload: Mapping[str, Any],
        *,
        profile: str,
        session_id: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """POST with ``stream: true`` and yield decoded SSE events.

        A stream is only retried while nothing has been yielded: repeating a
        partially delivered answer would duplicate text.
        """
        failure: ProviderError | None = None
        for attempt in range(self._max_retries + 1):
            emitted = 0
            retry_after: float | None = None
            failure = None
            try:
                async with self._client().stream(
                    "POST",
                    path,
                    json=dict(payload),
                    headers=self._headers(profile, session_id),
                ) as response:
                    if response.status_code >= 400:
                        await response.aread()
                        failure = http_error(self.provider, response, api_key=self._api_key)
                        if response.status_code not in RETRY_STATUS_CODES:
                            raise failure
                        retry_after = _retry_after_seconds(response)
                    else:
                        async for event in _sse_events(response):
                            emitted += 1
                            self._raise_on_event_error(event)
                            yield event
                        return
            except httpx.TimeoutException as error:
                if emitted:
                    raise ProviderError(
                        f"{self.provider} timed out mid-stream after {emitted} events",
                        provider=self.provider,
                    ) from error
                message = f"{self.provider} timed out after {self._timeout_s:g}s"
                failure = ProviderError(
                    f"{message} ({type(error).__name__})",
                    provider=self.provider,
                )
            except httpx.TransportError as error:
                if emitted:
                    raise ProviderError(
                        f"{self.provider} stream broke after {emitted} events",
                        provider=self.provider,
                    ) from error
                failure = ProviderError(
                    f"{self.provider} transport error: {type(error).__name__}",
                    provider=self.provider,
                )
            if failure is None:
                return
            if attempt >= self._max_retries:
                raise failure
            delay = self._delay(attempt, retry_after)
            logger.warning(
                "%s stream %s failed (%s); retry %d/%d in %.2fs",
                self.provider,
                path,
                failure,
                attempt + 1,
                self._max_retries,
                delay,
            )
            await self._sleep(delay)
        if failure is not None:
            raise failure

    def _raise_on_event_error(self, event: Mapping[str, Any]) -> None:
        """Turn an in-stream ``{"error": ...}`` object into a typed failure."""
        error = event.get("error")
        if not error:
            return
        if isinstance(error, Mapping):
            detail = str(error.get("message") or error.get("code") or error)
        else:
            detail = str(error)
        raise ProviderError(
            redact(f"{self.provider} stream error: {detail}", self._api_key),
            provider=self.provider,
        )

    def _decode(self, response: httpx.Response) -> dict[str, Any]:
        try:
            data = response.json()
        except ValueError as error:
            raise ProviderError(
                f"{self.provider} returned a non-JSON body",
                status_code=response.status_code,
                provider=self.provider,
            ) from error
        if not isinstance(data, dict):
            raise ProviderError(
                f"{self.provider} returned an unexpected JSON body",
                status_code=response.status_code,
                provider=self.provider,
            )
        return data

    def _delay(self, attempt: int, retry_after: float | None) -> float:
        base = self._backoff[min(attempt, len(self._backoff) - 1)] if self._backoff else 0.0
        if retry_after is not None:
            base = max(base, min(retry_after, self._max_retry_after_s))
        factor = 1.0 + self._rng.uniform(-self._jitter, self._jitter)
        return max(0.0, base * factor)

    # -- hooks -------------------------------------------------------------
    def _completion_path(self, profile: str) -> str:
        raise NotImplementedError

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
        raise NotImplementedError

    def _text_from_response(self, data: Mapping[str, Any]) -> str:
        raise NotImplementedError

    def _stream_text(self, event: Mapping[str, Any]) -> str:
        raise NotImplementedError

    def _stream_usage(self, event: Mapping[str, Any]) -> Mapping[str, Any] | None:
        return None

    def _usage_payload(self, data: Mapping[str, Any]) -> Mapping[str, Any] | None:
        usage = data.get("usage")
        return usage if isinstance(usage, Mapping) else None

    def _meta(self, data: Mapping[str, Any]) -> dict[str, Any]:
        return {}

    def _extra_headers(self, profile: str, session_id: str | None) -> dict[str, str]:
        return {}


def _retry_prompt(error: SchemaValidationError) -> str:
    """Instruction carrying the validation error back to the model once."""
    return (
        "The previous answer was rejected by JSON Schema validation: "
        f"{error}. Return only one JSON object that satisfies the schema — "
        "no prose, no code fences."
    )


async def _sse_events(response: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    """Yield the JSON payload of each SSE ``data:`` line."""
    async for line in response.aiter_lines():
        entry = line.strip()
        if not entry or entry.startswith(":"):
            continue
        if not entry.startswith("data:"):
            continue
        data = entry[len("data:") :].strip()
        if not data or data == SSE_DONE:
            if data == SSE_DONE:
                return
            continue
        try:
            event = json.loads(data)
        except json.JSONDecodeError:
            logger.debug("ignoring malformed SSE payload from %s", response.request.url)
            continue
        if isinstance(event, dict):
            yield event


def _error_detail(response: httpx.Response) -> str:
    try:
        body: Any = response.json()
    except ValueError:
        body = None
    detail = ""
    if isinstance(body, Mapping):
        error = body.get("error")
        if isinstance(error, Mapping):
            detail = str(error.get("message") or error.get("code") or "")
        elif isinstance(error, str):
            detail = error
        if not detail:
            detail = str(body.get("detail") or body.get("message") or "")
    if not detail:
        detail = response.text[:200]
    return detail[:300] or "no error detail"


def _retry_after_seconds(response: httpx.Response) -> float | None:
    raw = response.headers.get("retry-after")
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        return None


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _default_timeout_s() -> float:
    """Reuse the backend HTTP timeout when the extension is installed."""
    try:
        from app.ext.core.settings import get_settings
    except ImportError:
        return DEFAULT_TIMEOUT_S
    try:
        return float(get_settings().EP_HTTP_TIMEOUT_S)
    except (AttributeError, TypeError, ValueError):
        return DEFAULT_TIMEOUT_S

"""Tests for the dual-key router (ROADMAP T2.1, K2 §2.2 and §5 armadilha 2).

Every test here is offline: ``respx`` intercepts the provider HTTP calls, so the
suite never spends money and never needs a key. The single live test measures the
cache-hit acceptance criterion and skips unless a key and ``EP_LIVE_LLM=1`` are
present.
"""

from __future__ import annotations

import json
import logging
import os
import random
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
import respx

REPO_ROOT = Path(__file__).resolve().parents[2]
ROUTER_PACKAGE = REPO_ROOT / "packages" / "llm_router"
if str(ROUTER_PACKAGE) not in sys.path:
    # The package is a sibling of backend/ and is not installed in every venv.
    sys.path.insert(0, str(ROUTER_PACKAGE))

from app.ext.core import config as ext_config  # noqa: E402
from llm_router import (  # noqa: E402
    FakeRouter,
    LLMConfigurationError,
    Message,
    ProviderError,
    SchemaValidationError,
    Usage,
    get_router,
    set_router,
)
from llm_router._base import ProviderAdapter, parse_json_object  # noqa: E402
from llm_router.openai_adapter import OpenAIAdapter  # noqa: E402
from llm_router.openrouter_adapter import OpenRouterAdapter  # noqa: E402
from llm_router.router import Router  # noqa: E402

OPENROUTER_BASE = "https://openrouter.test/api/v1"
OPENAI_BASE = "https://openai.test/v1"
OPENROUTER_KEY = "sk-or-v1-router-unit-test"
OPENAI_KEY = "sk-openai-router-unit-test"

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"score": {"type": "integer", "minimum": 0, "maximum": 100}},
    "required": ["score"],
    "additionalProperties": False,
}

PRICED_PROFILE: dict[str, Any] = {
    "provider": "openrouter",
    "model": "test/priced-model",
    "params": {"provider": {"preferred_max_latency": {"p90": 1.2}}, "session_sticky": True},
    "cost_usd_per_1m": {"in": 1.0, "out": 2.0, "cache_read": 0.1},
}


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _catalog(**profiles: Any) -> dict[str, Any]:
    return {"profiles": profiles}


def _real_catalog() -> dict[str, Any]:
    return ext_config.providers()


def _profile(name: str) -> dict[str, Any]:
    return _real_catalog()["profiles"][name]


def _openrouter_body(
    text: str,
    *,
    tokens_in: int = 10,
    tokens_out: int = 3,
    cached: int = 0,
    routed_provider: str = "Anthropic",
) -> dict[str, Any]:
    return {
        "id": "gen-router-test",
        "provider": routed_provider,
        "choices": [
            {"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}
        ],
        "usage": {
            "prompt_tokens": tokens_in,
            "completion_tokens": tokens_out,
            "total_tokens": tokens_in + tokens_out,
            "prompt_tokens_details": {"cached_tokens": cached},
        },
    }


def _openai_body(
    text: str, *, tokens_in: int = 10, tokens_out: int = 3, cached: int = 0
) -> dict[str, Any]:
    return {
        "id": "resp-router-test",
        "object": "response",
        "status": "completed",
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            }
        ],
        "usage": {
            "input_tokens": tokens_in,
            "output_tokens": tokens_out,
            "total_tokens": tokens_in + tokens_out,
            "input_tokens_details": {"cached_tokens": cached},
        },
    }


def _sse(events: list[dict[str, Any] | str]) -> bytes:
    chunks = []
    for event in events:
        data = event if isinstance(event, str) else json.dumps(event)
        chunks.append(f"data: {data}\n\n")
    return "".join(chunks).encode()


def _expected_cost(profile: str, *, tokens_in: int, tokens_out: int, cached: int = 0) -> float:
    """Independent restatement of the R4.1 cost formula, read from the catalog."""
    prices = _profile(profile)["cost_usd_per_1m"]
    cache_price = float(prices.get("cache_read", prices["in"]))
    cached = min(cached, tokens_in)
    return (
        (tokens_in - cached) * float(prices["in"])
        + cached * cache_price
        + tokens_out * float(prices["out"])
    ) / 1_000_000


async def _no_sleep(_delay: float) -> None:
    return None


@pytest_asyncio.fixture
async def make_adapter() -> AsyncIterator[Callable[..., ProviderAdapter]]:
    """Adapter factory: no real sleeping, deterministic jitter, closed after."""
    created: list[ProviderAdapter] = []

    def _make(kind: str, **overrides: Any) -> ProviderAdapter:
        common: dict[str, Any] = {
            "sleep": _no_sleep,
            "rng": random.Random(0),
            "backoff_s": (0.5, 1.5),
        }
        common.update(overrides)
        if kind == "openrouter":
            adapter: ProviderAdapter = OpenRouterAdapter(
                api_key=OPENROUTER_KEY, base_url=OPENROUTER_BASE, **common
            )
        else:
            adapter = OpenAIAdapter(api_key=OPENAI_KEY, base_url=OPENAI_BASE, **common)
        created.append(adapter)
        return adapter

    yield _make
    for adapter in created:
        await adapter.aclose()


# --------------------------------------------------------------------------- #
# OpenRouter: payload shape, sticky session, no provider.order
# --------------------------------------------------------------------------- #
async def test_openrouter_complete_uses_the_generated_profile(
    make_adapter: Callable[..., ProviderAdapter],
) -> None:
    adapter = make_adapter("openrouter")
    with respx.mock() as mock:
        route = mock.post(f"{OPENROUTER_BASE}/chat/completions").mock(
            return_value=httpx.Response(200, json=_openrouter_body("Second, please."))
        )
        completion = await adapter.complete(
            "voice_fast",
            [Message("system", "You are Lingu."), Message("user", "Say it again?")],
            session_id="sess-42",
        )
    request = route.calls.last.request
    payload = json.loads(request.content)
    spec = _profile("voice_fast")
    assert str(request.url) == f"{OPENROUTER_BASE}/chat/completions"
    assert payload["model"] == spec["model"]
    assert payload["messages"] == [
        {"role": "system", "content": "You are Lingu."},
        {"role": "user", "content": "Say it again?"},
    ]
    assert payload["provider"] == {"preferred_max_latency": {"p90": 1.2}}
    assert "order" not in payload["provider"]
    assert payload["session_id"] == "sess-42"
    assert request.headers["authorization"] == f"Bearer {OPENROUTER_KEY}"
    assert request.headers["x-session-id"] == "sess-42"
    assert completion.text == "Second, please."
    assert completion.usage.provider == "openrouter"
    assert completion.usage.model == spec["model"]
    assert completion.usage.profile == "voice_fast"
    assert completion.usage.meta["routed_provider"] == "Anthropic"
    assert completion.usage.meta["provider_request_id"] == "gen-router-test"


async def test_sticky_session_id_is_constant_and_opt_in(
    make_adapter: Callable[..., ProviderAdapter],
) -> None:
    plain = {
        "provider": "openrouter",
        "model": "test/plain",
        "params": {"provider": {"preferred_max_latency": {"p90": 1.2}}},
        "cost_usd_per_1m": {"in": 1.0, "out": 2.0},
    }
    adapter = make_adapter(
        "openrouter", catalog=_catalog(sticky=dict(PRICED_PROFILE), plain=plain)
    )
    with respx.mock() as mock:
        route = mock.post(f"{OPENROUTER_BASE}/chat/completions").mock(
            return_value=httpx.Response(200, json=_openrouter_body("ok"))
        )
        await adapter.complete("sticky", [Message("user", "a")], session_id="sess-7")
        await adapter.complete("sticky", [Message("user", "b")], session_id="sess-7")
        await adapter.complete("plain", [Message("user", "c")], session_id="sess-7")
        await adapter.complete("sticky", [Message("user", "d")])
    payloads = [json.loads(call.request.content) for call in route.calls]
    assert payloads[0]["session_id"] == "sess-7"
    assert payloads[1]["session_id"] == "sess-7"
    assert "session_id" not in payloads[2]  # profile did not ask for sticky routing
    assert "session_id" not in payloads[3]  # no session at all
    assert route.calls[2].request.headers.get("x-session-id") is None


async def test_provider_order_is_never_sent(
    make_adapter: Callable[..., ProviderAdapter],
) -> None:
    pinned = {
        "provider": "openrouter",
        "model": "test/pinned",
        "params": {
            "provider": {"order": ["Anthropic"], "preferred_max_latency": {"p90": 1.2}},
            "session_sticky": True,
        },
        "cost_usd_per_1m": {"in": 1.0, "out": 2.0},
    }
    adapter = make_adapter("openrouter", catalog=_catalog(pinned=pinned))
    with respx.mock() as mock:
        route = mock.post(f"{OPENROUTER_BASE}/chat/completions").mock(
            return_value=httpx.Response(200, json=_openrouter_body("ok"))
        )
        await adapter.complete("pinned", [Message("user", "hi")], session_id="sess-1")
    payload = json.loads(route.calls.last.request.content)
    assert "order" not in payload["provider"]
    assert payload["provider"] == {"preferred_max_latency": {"p90": 1.2}}


async def test_openrouter_refuses_to_serve_embeddings(
    make_adapter: Callable[..., ProviderAdapter],
) -> None:
    adapter = make_adapter("openrouter")
    with pytest.raises(LLMConfigurationError):
        await adapter.embed(["anything"])


# --------------------------------------------------------------------------- #
# structured(): JSON Schema + require_parameters + one local retry
# --------------------------------------------------------------------------- #
async def test_structured_requests_json_schema_with_require_parameters(
    make_adapter: Callable[..., ProviderAdapter],
) -> None:
    adapter = make_adapter("openrouter")
    with respx.mock() as mock:
        route = mock.post(f"{OPENROUTER_BASE}/chat/completions").mock(
            return_value=httpx.Response(200, json=_openrouter_body('{"score": 87}'))
        )
        result = await adapter.structured(
            "voice_fast",
            [Message("user", "score it")],
            SCHEMA,
            schema_name="diagnostic",
            session_id="sess-3",
        )
    payload = json.loads(route.calls.last.request.content)
    assert payload["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "diagnostic", "schema": SCHEMA, "strict": True},
    }
    assert payload["provider"]["require_parameters"] is True
    assert payload["provider"]["preferred_max_latency"] == {"p90": 1.2}
    assert payload["session_id"] == "sess-3"
    assert result.data == {"score": 87}
    assert result.attempts == 1
    assert result.usage.meta["structured"] is True


async def test_structured_retries_once_with_the_validation_error(
    make_adapter: Callable[..., ProviderAdapter],
) -> None:
    adapter = make_adapter("openrouter")
    with respx.mock() as mock:
        route = mock.post(f"{OPENROUTER_BASE}/chat/completions").mock(
            side_effect=[
                httpx.Response(200, json=_openrouter_body('{"score": "high"}')),
                httpx.Response(200, json=_openrouter_body('{"score": 87}')),
            ]
        )
        result = await adapter.structured(
            "voice_fast",
            [Message("system", "sys"), Message("user", "score")],
            SCHEMA,
        )
    assert len(route.calls) == 2
    first = json.loads(route.calls[0].request.content)
    second = json.loads(route.calls[1].request.content)
    assert second["messages"][:2] == first["messages"]
    assert second["messages"][2] == {"role": "assistant", "content": '{"score": "high"}'}
    assert second["messages"][3]["role"] == "user"
    assert "JSON Schema validation" in second["messages"][3]["content"]
    assert "score" in second["messages"][3]["content"]
    assert result.data == {"score": 87}
    assert result.attempts == 2
    assert result.usage.tokens_in == 20  # both attempts are accounted for
    assert result.usage.meta["attempts"] == 2


async def test_structured_gives_up_after_a_single_retry(
    make_adapter: Callable[..., ProviderAdapter],
) -> None:
    adapter = make_adapter("openrouter")
    with respx.mock() as mock:
        route = mock.post(f"{OPENROUTER_BASE}/chat/completions").mock(
            return_value=httpx.Response(200, json=_openrouter_body("not json at all"))
        )
        with pytest.raises(SchemaValidationError) as failure:
            await adapter.structured("voice_fast", [Message("user", "score")], SCHEMA)
    assert len(route.calls) == 2
    assert failure.value.errors
    assert adapter.last_usage is not None
    assert adapter.last_usage.meta["failed"] is True


# --------------------------------------------------------------------------- #
# streaming
# --------------------------------------------------------------------------- #
async def test_streaming_assembles_deltas_and_reports_ttft(
    make_adapter: Callable[..., ProviderAdapter],
) -> None:
    adapter = make_adapter("openrouter")
    events: list[dict[str, Any] | str] = [
        {"id": "gen-1", "choices": [{"delta": {"role": "assistant", "content": ""}}]},
        {"choices": [{"delta": {"content": "Wait "}}]},
        {"choices": [{"delta": {"content": "a second."}}]},
        {
            "choices": [],
            "usage": {
                "prompt_tokens": 11,
                "completion_tokens": 4,
                "prompt_tokens_details": {"cached_tokens": 8},
            },
        },
        "[DONE]",
    ]
    with respx.mock() as mock:
        route = mock.post(f"{OPENROUTER_BASE}/chat/completions").mock(
            return_value=httpx.Response(
                200, content=_sse(events), headers={"content-type": "text/event-stream"}
            )
        )
        chunks = [
            chunk
            async for chunk in adapter.stream(
                "voice_nuance",
                [Message("system", "sys"), Message("user", "hi")],
                session_id="sess-9",
            )
        ]
    payload = json.loads(route.calls.last.request.content)
    assert payload["stream"] is True
    assert payload["stream_options"] == {"include_usage": True}
    assert payload["session_id"] == "sess-9"
    assert "".join(chunks) == "Wait a second."
    usage = adapter.last_usage
    assert usage is not None
    assert usage.tokens_in == 11
    assert usage.tokens_out == 4
    assert usage.cache_read_tokens == 8
    assert usage.cache_hit is True
    assert usage.meta == {"stream": True, "priced": True, "cost_unit": "usd_per_1m_tokens"}
    assert usage.ttft_ms is not None
    assert usage.latency_ms is not None
    assert usage.ttft_ms <= usage.latency_ms
    assert usage.cost_usd == pytest.approx(
        _expected_cost("voice_nuance", tokens_in=11, tokens_out=4, cached=8)
    )


async def test_streaming_usage_reaches_the_callback(
    make_adapter: Callable[..., ProviderAdapter],
) -> None:
    seen: list[Usage] = []

    async def on_usage(usage: Usage) -> None:
        seen.append(usage)

    adapter = make_adapter("openrouter", on_usage=on_usage)
    events: list[dict[str, Any] | str] = [
        {"choices": [{"delta": {"content": "hi"}}]},
        {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 1}},
        "[DONE]",
    ]
    with respx.mock() as mock:
        mock.post(f"{OPENROUTER_BASE}/chat/completions").mock(
            return_value=httpx.Response(
                200, content=_sse(events), headers={"content-type": "text/event-stream"}
            )
        )
        chunks = [chunk async for chunk in adapter.stream("voice_fast", [Message("user", "x")])]
    assert chunks == ["hi"]
    assert len(seen) == 1
    assert seen[0] is adapter.last_usage
    assert seen[0].tokens_in == 5


# --------------------------------------------------------------------------- #
# cost accounting
# --------------------------------------------------------------------------- #
async def test_cost_charges_cache_reads_at_the_cache_price(
    make_adapter: Callable[..., ProviderAdapter],
) -> None:
    adapter = make_adapter("openrouter", catalog=_catalog(priced=dict(PRICED_PROFILE)))
    with respx.mock() as mock:
        mock.post(f"{OPENROUTER_BASE}/chat/completions").mock(
            return_value=httpx.Response(
                200, json=_openrouter_body("ok", tokens_in=1000, tokens_out=500, cached=800)
            )
        )
        completion = await adapter.complete("priced", [Message("user", "x")])
    usage = completion.usage
    # 200 fresh input * $1.00 + 800 cached * $0.10 + 500 output * $2.00, per 1M tokens.
    assert usage.cost_usd == pytest.approx((200 * 1.0 + 800 * 0.1 + 500 * 2.0) / 1_000_000)
    assert usage.cache_read_tokens == 800
    assert usage.cache_hit is True
    assert usage.meta["priced"] is True


async def test_cost_falls_back_to_the_input_price_without_a_cache_price(
    make_adapter: Callable[..., ProviderAdapter],
) -> None:
    no_cache_price = {**PRICED_PROFILE, "cost_usd_per_1m": {"in": 1.0, "out": 2.0}}
    adapter = make_adapter("openrouter", catalog=_catalog(priced=no_cache_price))
    with respx.mock() as mock:
        mock.post(f"{OPENROUTER_BASE}/chat/completions").mock(
            return_value=httpx.Response(
                200, json=_openrouter_body("ok", tokens_in=1000, tokens_out=500, cached=800)
            )
        )
        completion = await adapter.complete("priced", [Message("user", "x")])
    assert completion.usage.cost_usd == pytest.approx(
        (200 * 1.0 + 800 * 1.0 + 500 * 2.0) / 1_000_000
    )


async def test_cost_matches_the_generated_catalog(
    make_adapter: Callable[..., ProviderAdapter],
) -> None:
    adapter = make_adapter("openrouter")
    with respx.mock() as mock:
        mock.post(f"{OPENROUTER_BASE}/chat/completions").mock(
            return_value=httpx.Response(
                200, json=_openrouter_body("ok", tokens_in=1200, tokens_out=300, cached=900)
            )
        )
        completion = await adapter.complete("voice_nuance", [Message("user", "x")])
    usage = completion.usage
    assert usage.cost_usd > 0.0
    assert usage.cost_usd == pytest.approx(
        _expected_cost("voice_nuance", tokens_in=1200, tokens_out=300, cached=900)
    )
    assert usage.meta["cost_unit"] == "usd_per_1m_tokens"


# --------------------------------------------------------------------------- #
# robustness: retries, typed errors, no key leakage
# --------------------------------------------------------------------------- #
async def test_rate_limit_is_retried_then_succeeds(
    make_adapter: Callable[..., ProviderAdapter],
) -> None:
    delays: list[float] = []

    async def record(delay: float) -> None:
        delays.append(delay)

    adapter = make_adapter("openrouter", sleep=record)
    with respx.mock() as mock:
        route = mock.post(f"{OPENROUTER_BASE}/chat/completions").mock(
            side_effect=[
                httpx.Response(
                    429,
                    json={"error": {"message": "Rate limit exceeded"}},
                    headers={"retry-after": "1"},
                ),
                httpx.Response(200, json=_openrouter_body("ok")),
            ]
        )
        completion = await adapter.complete("voice_fast", [Message("user", "x")])
    assert len(route.calls) == 2
    assert completion.text == "ok"
    # Retry-After (1 s) wins over the 0.5 s base of the first backoff step.
    assert len(delays) == 1
    assert 0.75 <= delays[0] <= 1.25


async def test_server_errors_exhaust_the_retry_budget(
    make_adapter: Callable[..., ProviderAdapter],
) -> None:
    adapter = make_adapter("openrouter")
    with respx.mock() as mock:
        route = mock.post(f"{OPENROUTER_BASE}/chat/completions").mock(
            return_value=httpx.Response(503, json={"error": {"message": "overloaded"}})
        )
        with pytest.raises(ProviderError) as failure:
            await adapter.complete("voice_fast", [Message("user", "x")])
    assert len(route.calls) == 3  # one attempt plus two retries
    assert failure.value.status_code == 503
    assert failure.value.provider == "openrouter"
    assert "overloaded" in str(failure.value)


async def test_client_errors_are_not_retried(
    make_adapter: Callable[..., ProviderAdapter],
) -> None:
    adapter = make_adapter("openrouter")
    with respx.mock() as mock:
        route = mock.post(f"{OPENROUTER_BASE}/chat/completions").mock(
            return_value=httpx.Response(401, json={"error": {"message": "No auth credentials"}})
        )
        with pytest.raises(ProviderError) as failure:
            await adapter.complete("voice_fast", [Message("user", "x")])
    assert len(route.calls) == 1
    assert failure.value.status_code == 401


async def test_timeouts_are_retried_then_succeed(
    make_adapter: Callable[..., ProviderAdapter],
) -> None:
    adapter = make_adapter("openrouter")
    with respx.mock() as mock:
        route = mock.post(f"{OPENROUTER_BASE}/chat/completions").mock(
            side_effect=[httpx.ReadTimeout("slow"), httpx.Response(200, json=_openrouter_body("ok"))]
        )
        completion = await adapter.complete("voice_fast", [Message("user", "x")])
    assert len(route.calls) == 2
    assert completion.text == "ok"


async def test_timeout_budget_exhaustion_is_a_typed_error(
    make_adapter: Callable[..., ProviderAdapter],
) -> None:
    adapter = make_adapter("openrouter")
    with respx.mock() as mock:
        route = mock.post(f"{OPENROUTER_BASE}/chat/completions").mock(
            side_effect=[httpx.ReadTimeout("slow"), httpx.ReadTimeout("slow"), httpx.ReadTimeout("slow")]
        )
        with pytest.raises(ProviderError) as failure:
            await adapter.complete("voice_fast", [Message("user", "x")])
    assert len(route.calls) == 3
    assert "timed out" in str(failure.value)
    assert failure.value.status_code is None


async def test_backoff_is_jittered_and_bounded() -> None:
    delays: list[float] = []

    async def record(delay: float) -> None:
        delays.append(delay)

    adapter = OpenRouterAdapter(
        api_key=OPENROUTER_KEY,
        base_url=OPENROUTER_BASE,
        sleep=record,
        rng=random.Random(0),
        backoff_s=(0.5, 1.5),
        jitter=0.25,
        max_retries=2,
    )
    try:
        with respx.mock() as mock:
            mock.post(f"{OPENROUTER_BASE}/chat/completions").mock(
                return_value=httpx.Response(500, json={"error": {"message": "boom"}})
            )
            with pytest.raises(ProviderError):
                await adapter.complete("voice_fast", [Message("user", "x")])
    finally:
        await adapter.aclose()
    assert len(delays) == 2
    assert 0.5 * 0.75 <= delays[0] <= 0.5 * 1.25
    assert 1.5 * 0.75 <= delays[1] <= 1.5 * 1.25


async def test_api_key_never_reaches_logs_or_errors(
    make_adapter: Callable[..., ProviderAdapter], caplog: pytest.LogCaptureFixture
) -> None:
    adapter = make_adapter("openrouter")
    caplog.set_level(logging.DEBUG)
    with respx.mock() as mock:
        mock.post(f"{OPENROUTER_BASE}/chat/completions").mock(
            return_value=httpx.Response(
                500, json={"error": {"message": f"rejected key {OPENROUTER_KEY}"}}
            )
        )
        with pytest.raises(ProviderError) as failure:
            await adapter.complete("voice_fast", [Message("user", "x")])
    # The provider echoed the key back; the adapter redacts it before raising or logging.
    assert OPENROUTER_KEY not in str(failure.value)
    assert OPENROUTER_KEY not in caplog.text


def test_parse_json_object_tolerates_a_fenced_answer() -> None:
    assert parse_json_object('```json\n{"score": 12}\n```') == {"score": 12}
    with pytest.raises(SchemaValidationError):
        parse_json_object("not json")
    with pytest.raises(SchemaValidationError):
        parse_json_object("[1, 2, 3]")


# --------------------------------------------------------------------------- #
# OpenAI direct: Responses API, embeddings, Realtime token
# --------------------------------------------------------------------------- #
async def test_openai_complete_uses_the_responses_api(
    make_adapter: Callable[..., ProviderAdapter],
) -> None:
    adapter = make_adapter("openai")
    with respx.mock() as mock:
        route = mock.post(f"{OPENAI_BASE}/responses").mock(
            return_value=httpx.Response(
                200, json=_openai_body("Hello there.", tokens_in=40, tokens_out=9, cached=32)
            )
        )
        completion = await adapter.complete(
            "voice_openai",
            [Message("system", "You are Lingu."), Message("user", "hi")],
            max_tokens=64,
            temperature=0.2,
        )
    request = route.calls.last.request
    payload = json.loads(request.content)
    spec = _profile("voice_openai")
    assert str(request.url) == f"{OPENAI_BASE}/responses"
    assert request.headers["authorization"] == f"Bearer {OPENAI_KEY}"
    assert payload["model"] == spec["model"]
    assert payload["input"] == [
        {"role": "system", "content": "You are Lingu."},
        {"role": "user", "content": "hi"},
    ]
    assert payload["max_output_tokens"] == 64
    assert payload["temperature"] == 0.2
    assert payload["store"] is False
    assert "messages" not in payload
    assert completion.text == "Hello there."
    assert completion.usage.cache_read_tokens == 32
    assert completion.usage.cost_usd == pytest.approx(
        _expected_cost("voice_openai", tokens_in=40, tokens_out=9, cached=32)
    )


async def test_openai_structured_uses_text_format_and_local_validation(
    make_adapter: Callable[..., ProviderAdapter],
) -> None:
    adapter = make_adapter("openai")
    with respx.mock() as mock:
        route = mock.post(f"{OPENAI_BASE}/responses").mock(
            side_effect=[
                httpx.Response(200, json=_openai_body('{"score": "high"}')),
                httpx.Response(200, json=_openai_body('{"score": 91}')),
            ]
        )
        result = await adapter.structured(
            "voice_openai",
            [Message("user", "score it")],
            SCHEMA,
            schema_name="diagnostic",
        )
    payload = json.loads(route.calls[0].request.content)
    assert payload["text"] == {
        "format": {"type": "json_schema", "name": "diagnostic", "schema": SCHEMA, "strict": True}
    }
    assert result.data == {"score": 91}
    assert result.attempts == 2


async def test_openai_stream_parses_response_events(
    make_adapter: Callable[..., ProviderAdapter],
) -> None:
    adapter = make_adapter("openai")
    events: list[dict[str, Any] | str] = [
        {"type": "response.created", "response": {"id": "resp-1"}},
        {"type": "response.output_text.delta", "delta": "Hello"},
        {"type": "response.output_text.delta", "delta": " there"},
        {
            "type": "response.completed",
            "response": {
                "id": "resp-1",
                "usage": {
                    "input_tokens": 21,
                    "output_tokens": 5,
                    "input_tokens_details": {"cached_tokens": 16},
                },
            },
        },
        "[DONE]",
    ]
    with respx.mock() as mock:
        route = mock.post(f"{OPENAI_BASE}/responses").mock(
            return_value=httpx.Response(
                200, content=_sse(events), headers={"content-type": "text/event-stream"}
            )
        )
        chunks = [
            chunk
            async for chunk in adapter.stream("voice_openai", [Message("user", "hi")])
        ]
    payload = json.loads(route.calls.last.request.content)
    assert payload["stream"] is True
    assert "".join(chunks) == "Hello there"
    usage = adapter.last_usage
    assert usage is not None
    assert usage.tokens_in == 21
    assert usage.tokens_out == 5
    assert usage.cache_read_tokens == 16
    assert usage.ttft_ms is not None
    assert usage.cost_usd == pytest.approx(
        _expected_cost("voice_openai", tokens_in=21, tokens_out=5, cached=16)
    )


async def test_openai_embeddings_preserve_input_order(
    make_adapter: Callable[..., ProviderAdapter],
) -> None:
    adapter = make_adapter("openai")
    body = {
        "object": "list",
        "data": [
            {"object": "embedding", "index": 1, "embedding": [0.2, 0.2]},
            {"object": "embedding", "index": 0, "embedding": [0.1, 0.1]},
        ],
        "usage": {"prompt_tokens": 7, "total_tokens": 7},
    }
    with respx.mock() as mock:
        route = mock.post(f"{OPENAI_BASE}/embeddings").mock(
            return_value=httpx.Response(200, json=body)
        )
        vectors = await adapter.embed(["first", "second"])
    payload = json.loads(route.calls.last.request.content)
    spec = _profile("embeddings")
    assert payload["model"] == spec["model"]
    assert payload["input"] == ["first", "second"]
    # ADR-010: text-embedding-3-large is truncated to the pgvector index width.
    assert payload["dimensions"] == spec["params"]["dimensions"] == 1536
    assert vectors == [[0.1, 0.1], [0.2, 0.2]]
    usage = adapter.last_usage
    assert usage is not None
    assert usage.tokens_in == 7
    # The official 3-large price (US$ 0,13/1M tokens) is quoted in providers.yaml.
    assert usage.meta["priced"] is True
    assert usage.cost_usd == pytest.approx(7 * 0.13 / 1_000_000)


async def test_realtime_token_is_minted_for_the_worker_only(
    make_adapter: Callable[..., ProviderAdapter],
) -> None:
    adapter = make_adapter("openai")
    assert isinstance(adapter, OpenAIAdapter)
    body = {
        "value": "ek_router_test_secret",
        "expires_at": 1_756_310_470,
        "session": {"type": "realtime", "model": "gpt-realtime-2.1"},
    }
    with respx.mock() as mock:
        route = mock.post(f"{OPENAI_BASE}/realtime/client_secrets").mock(
            return_value=httpx.Response(200, json=body)
        )
        token = await adapter.create_realtime_token(
            instructions="You are Lingu.", expires_in_s=600
        )
    request = route.calls.last.request
    payload = json.loads(request.content)
    spec = _profile("realtime")
    assert payload["session"]["type"] == "realtime"
    assert payload["session"]["model"] == spec["model"]
    assert payload["session"]["audio"]["input"]["turn_detection"] == {
        "type": "semantic_vad",
        "eagerness": "auto",
    }
    assert payload["session"]["instructions"] == "You are Lingu."
    assert payload["expires_after"] == {"anchor": "created_at", "seconds": 600}
    assert request.headers["authorization"] == f"Bearer {OPENAI_KEY}"
    assert OPENAI_KEY not in request.content.decode()
    assert token.value == "ek_router_test_secret"
    assert token.model == spec["model"]
    assert token.expires_at == 1_756_310_470
    assert OPENAI_KEY not in repr(token)


# --------------------------------------------------------------------------- #
# Router facade
# --------------------------------------------------------------------------- #
async def test_router_switches_providers_per_profile_without_a_restart(
    make_adapter: Callable[..., ProviderAdapter],
) -> None:
    openrouter = make_adapter("openrouter")
    openai = make_adapter("openai")
    router = Router(
        adapters={"openrouter": openrouter, "openai": openai}, catalog=_real_catalog()
    )
    with respx.mock() as mock:
        routed_openrouter = mock.post(f"{OPENROUTER_BASE}/chat/completions").mock(
            return_value=httpx.Response(200, json=_openrouter_body("fast"))
        )
        routed_openai = mock.post(f"{OPENAI_BASE}/responses").mock(
            return_value=httpx.Response(200, json=_openai_body("direct"))
        )
        first = await router.complete("voice_fast", [Message("user", "hi")])
        second = await router.complete("voice_openai", [Message("user", "hi")])
    assert first.text == "fast"
    assert second.text == "direct"
    assert len(routed_openrouter.calls) == 1
    assert len(routed_openai.calls) == 1
    providers = router.profiles()
    assert providers["voice_fast"] == "openrouter"
    assert providers["voice_nuance"] == "openrouter"
    assert providers["diagnostic_frontier"] == "openrouter"
    assert providers["voice_openai"] == "openai"
    assert providers["embeddings"] == "openai"
    assert providers["realtime"] == "openai"


async def test_router_rejects_unknown_profiles() -> None:
    router = Router(adapters={}, catalog=_real_catalog())
    with pytest.raises(LLMConfigurationError):
        router.adapter_for("voice_unknown")


def test_test_mode_never_builds_a_paid_router() -> None:
    set_router(None)
    try:
        assert isinstance(get_router(), FakeRouter)
    finally:
        set_router(None)


# --------------------------------------------------------------------------- #
# optional live measurement (ROADMAP T2.1: cache hit >= 75% over 15+ turns)
# --------------------------------------------------------------------------- #
@pytest.mark.live
@pytest.mark.skipif(
    os.environ.get("EP_LIVE_LLM") != "1" or not os.environ.get("OPENROUTER_API_KEY"),
    reason="live probe: needs OPENROUTER_API_KEY and EP_LIVE_LLM=1, so CI never spends",
)
async def test_live_cache_hit_across_fifteen_turns() -> None:
    """Procedure behind the §R4.1 cache-hit row.

    Run it with ``EP_LIVE_LLM=1 OPENROUTER_API_KEY=... pytest -m live -k cache_hit``
    and paste the logged ratio into §R4.1 (columns "Cache hit" and "Medido de").
    """
    from app.ext.core.settings import get_settings

    settings = get_settings()
    adapter = OpenRouterAdapter(
        api_key=settings.OPENROUTER_API_KEY, base_url=settings.OPENROUTER_BASE_URL
    )
    prefix = [
        Message(
            "system",
            "You are Lingu, a spoken-English tutor. Answer in at most two sentences.",
        )
    ]
    conversation: list[Message] = []
    cached_total = 0
    prompt_total = 0
    try:
        for turn in range(15):
            conversation = [
                *conversation,
                Message("user", f"Turn {turn + 1}: add one sentence about my morning routine."),
            ]
            completion = await adapter.complete(
                "voice_fast", [*prefix, *conversation], session_id="t21-cache-hit-live"
            )
            cached_total += completion.usage.cache_read_tokens
            prompt_total += completion.usage.tokens_in
            conversation = [*conversation, Message("assistant", completion.text)]
    finally:
        await adapter.aclose()
    ratio = cached_total / prompt_total if prompt_total else 0.0
    logging.getLogger(__name__).info(
        "cache hit %.1f%% (%d cached of %d prompt tokens)",
        ratio * 100,
        cached_total,
        prompt_total,
    )
    assert prompt_total > 0
    assert ratio >= 0.75, f"cache hit {ratio:.1%} is below the 75% acceptance bar"

"""Tests for the T2.3 telemetry: usage, latency spans, monthly cap and report.

Everything runs offline on SQLite (``ep`` schema attached) with the clock frozen
through :func:`app.ext.core.clock.frozen_time`; no provider is ever contacted and
no key is required.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.ext.api import PUBLIC_PREFIX, build_router
from app.ext.core.clock import frozen_time, utcnow
from app.ext.db.models import ProviderUsage, Utterance, VoiceSession
from app.ext.telemetry import budget, spans
from app.ext.telemetry.report import build_usage_report, report_as_json
from app.ext.telemetry.usage import (
    UNITS,
    PriceNotFoundError,
    TelemetryError,
    completion_usage_records,
    estimate_cost_usd,
    record_usage,
    usage_from_completion,
)

FROZEN = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
USER_ID = 7
OTHER_USER_ID = 9


async def _seed_usage(
    session,
    *,
    cost: float | str,
    at: datetime | None = None,
    provider: str = "openrouter",
    model: str = "google/gemini-3.1-flash-lite",
    unit: str = "tokens_in",
    qty: float = 1000,
    profile: str = "voice_fast",
    session_id: uuid.UUID | None = None,
) -> ProviderUsage:
    """Insert one synthetic ``ep.provider_usage`` row (no budget annotation)."""
    row = ProviderUsage(
        ts=at or utcnow(),
        provider=provider,
        model=model,
        profile=profile,
        unit=unit,
        qty=Decimal(str(qty)),
        cost_usd=Decimal(str(cost)),
        session_id=session_id,
    )
    session.add(row)
    await session.flush()
    return row


async def _seed_cost(session, cost: float | str) -> None:
    await _seed_usage(session, cost=cost)


def _state_loader(state: budget.BudgetState) -> Callable[[], Awaitable[budget.BudgetState]]:
    async def load() -> budget.BudgetState:
        return state

    return load


# --------------------------------------------------------------------------- #
# record_usage: the single accounting API (§3.5 provider_usage)
# --------------------------------------------------------------------------- #


def test_units_are_the_canonical_five() -> None:
    assert UNITS == ("tokens_in", "tokens_out", "audio_seconds", "characters", "units_15s")


async def test_record_usage_writes_one_row(session) -> None:
    voice_session_id = uuid.uuid4()
    with frozen_time(FROZEN):
        row_id = await record_usage(
            "openrouter",
            "google/gemini-3.1-flash-lite",
            "tokens_in",
            1200,
            "0.00054",
            340,
            voice_session_id,
            "voice_fast",
            {"ttft_ms": 300, "cache_hit": True, "prompt_hash": "a1b2c3", "measured_at": FROZEN},
            session=session,
        )
    row = await session.get(ProviderUsage, row_id)
    assert row is not None
    assert row.provider == "openrouter"
    assert row.model == "google/gemini-3.1-flash-lite"
    assert row.profile == "voice_fast"
    assert row.unit == "tokens_in"
    assert row.qty == Decimal("1200")
    assert row.cost_usd == Decimal("0.00054")
    assert row.latency_ms == 340
    assert row.session_id == voice_session_id
    assert row.meta["ttft_ms"] == 300
    assert row.meta["cache_hit"] is True
    assert row.meta["measured_at"].startswith("2026-12-01T12:00:00")
    assert row.ts.replace(tzinfo=UTC) == FROZEN


@pytest.mark.parametrize(
    "overrides",
    [
        {"unit": "minutes"},
        {"qty": -1},
        {"cost_usd": -0.01},
        {"provider": ""},
        {"latency_ms": -5},
        {"session_id": "not-a-uuid"},
    ],
    ids=["unknown-unit", "negative-qty", "negative-cost", "no-provider", "negative-latency", "bad-uuid"],
)
async def test_record_usage_rejects_invalid_input(session, overrides: dict) -> None:
    kwargs = {
        "provider": "deepgram",
        "model": "flux",
        "unit": "audio_seconds",
        "qty": 3,
        "cost_usd": 0.001,
        "session": session,
    }
    kwargs.update(overrides)
    with pytest.raises(TelemetryError):
        await record_usage(**kwargs)


async def test_telemetry_refuses_audio_and_transcript(session) -> None:
    base = {
        "provider": "deepgram",
        "model": "flux",
        "unit": "audio_seconds",
        "qty": 3,
        "cost_usd": 0.001,
        "session": session,
    }
    with pytest.raises(TelemetryError, match="audio or transcript"):
        await record_usage(**base, meta={"transcript_stream": "hello there"})
    with pytest.raises(TelemetryError, match="audio or transcript"):
        await record_usage(**base, meta={"transcript_verbatim": "hello there"})
    with pytest.raises(TelemetryError, match="audio or transcript"):
        await record_usage(**base, meta={"nested": {"audio_s3_uri": "s3://bucket/x.wav"}})
    with pytest.raises(TelemetryError, match="binary"):
        await record_usage(**base, meta={"payload": b"\x00\x01"})
    with pytest.raises(TelemetryError, match="characters long"):
        await record_usage(**base, meta={"note": "x" * 600})
    # a metrics-only payload is accepted and normalised to JSON
    row_id = await record_usage(**base, meta={"reason": "stt", "count": 2})
    assert (await session.get(ProviderUsage, row_id)).meta == {"reason": "stt", "count": 2}


async def test_record_usage_opens_its_own_scope_without_a_session(session, monkeypatch) -> None:
    from app.ext.telemetry import usage as usage_module

    @asynccontextmanager
    async def scope() -> AsyncIterator[object]:
        yield session

    monkeypatch.setattr(usage_module, "session_scope", scope)
    with frozen_time(FROZEN):
        row_id = await record_usage("cartesia", "sonic-3.6", "characters", 120, 0.006)
    row = await session.get(ProviderUsage, row_id)
    assert row is not None and row.provider == "cartesia"


# --------------------------------------------------------------------------- #
# usage_from_completion: one llm_router.Usage → 1-2 ledger rows
# --------------------------------------------------------------------------- #


def _completion_usage(**overrides: object) -> SimpleNamespace:
    values: dict[str, object] = {
        "provider": "openrouter",
        "model": "anthropic/claude-sonnet-4.6",
        "profile": "voice_nuance",
        "tokens_in": 1000,
        "tokens_out": 100,
        "cache_read_tokens": 800,
        "cost_usd": 0.045,
        "ttft_ms": 280,
        "latency_ms": 900,
        "meta": {"attempt": 1},
    }
    values.update(overrides)
    return SimpleNamespace(**values)


async def test_usage_from_completion_records_both_units_and_splits_the_cost(session) -> None:
    voice_session_id = uuid.uuid4()
    ids = await usage_from_completion(
        _completion_usage(), session_id=voice_session_id, session=session
    )
    assert len(ids) == 2
    rows = (
        await session.execute(select(ProviderUsage).where(ProviderUsage.id.in_(ids)))
    ).scalars().all()
    by_unit = {row.unit: row for row in rows}
    assert set(by_unit) == {"tokens_in", "tokens_out"}
    assert by_unit["tokens_in"].qty == Decimal("1000")
    assert by_unit["tokens_out"].qty == Decimal("100")
    # list prices (in 3.00 / out 15.00 per 1M) put two thirds of the cost on input
    assert float(by_unit["tokens_in"].cost_usd) == pytest.approx(0.03)
    assert float(by_unit["tokens_out"].cost_usd) == pytest.approx(0.015)
    assert by_unit["tokens_in"].cost_usd + by_unit["tokens_out"].cost_usd == Decimal("0.045")
    for row in rows:
        assert row.session_id == voice_session_id
        assert row.profile == "voice_nuance"
        assert row.latency_ms == 900
        assert row.meta["ttft_ms"] == 280
        assert row.meta["tokens_in_cached"] == 800
        assert row.meta["cache_hit"] is True
        assert row.meta["attempt"] == 1


def test_completion_records_keep_the_whole_cost_when_one_side_is_metered() -> None:
    records = completion_usage_records(
        _completion_usage(tokens_in=0, tokens_out=500, cost_usd=0.5, cache_read_tokens=0)
    )
    assert [record.unit for record in records] == ["tokens_out"]
    assert records[0].qty == Decimal("500")
    assert records[0].cost_usd == Decimal("0.5")
    assert "cache_hit" not in records[0].meta

    unmetered = completion_usage_records(_completion_usage(tokens_in=0, tokens_out=0))
    assert [(record.unit, record.qty) for record in unmetered] == [("tokens_in", 0)]
    assert unmetered[0].cost_usd == Decimal("0.045")


async def test_voice_spans_are_persisted_in_the_usage_meta(session) -> None:
    turn = spans.record_turn(
        mode="A", llm_ttft_ms=340, tts_ttfb_ms=180, ring=spans.SpanRing()
    )
    ids = await usage_from_completion(_completion_usage(), spans=turn, session=session)
    assert len(ids) == 2
    row = await session.get(ProviderUsage, ids[0])
    assert row.meta["latency"] == {"A": {"llm_ttft": 340.0, "tts_ttfb": 180.0}}


def test_completion_records_require_a_provider_and_model() -> None:
    with pytest.raises(TelemetryError):
        completion_usage_records(_completion_usage(provider=""))
    with pytest.raises(TelemetryError):
        completion_usage_records(_completion_usage(tokens_in=-3))


# --------------------------------------------------------------------------- #
# Prices come from config/providers.yaml, never from code
# --------------------------------------------------------------------------- #


def test_prices_come_from_providers_yaml() -> None:
    """The price of every profile is read from the generated config (ROADMAP §3.6)."""

    from app.ext.core import config as ext_config

    voice_fast = ext_config.providers()["profiles"]["voice_fast"]["cost_usd_per_1m"]
    assert float(estimate_cost_usd("voice_fast", "tokens_in", 1_000_000)) == pytest.approx(
        voice_fast["in"]
    )
    assert float(estimate_cost_usd("voice_fast", "tokens_out", 2_000_000)) == pytest.approx(
        voice_fast["out"] * 2
    )
    stt_minute = ext_config.providers()["profiles"]["stt_stream"]["cost_usd_per_min"]
    assert float(estimate_cost_usd("stt_stream", "audio_seconds", 60)) == pytest.approx(stt_minute)
    # a range resolves to its highest value: the cap must never be underestimated
    tts_range = ext_config.providers()["profiles"]["tts_reference"]["cost_usd_per_1m_chars"]
    assert float(estimate_cost_usd("tts_reference", "characters", 1_000_000)) == pytest.approx(
        max(tts_range)
    )
    # The CAPT profiles are disabled (`provider: none`) and quote no price: the
    # ledger must refuse instead of inventing a number (plan BYOK §0.5).
    assert ext_config.providers()["profiles"]["capt_primary"]["provider"] == "none"
    with pytest.raises(PriceNotFoundError):
        estimate_cost_usd("capt_primary", "audio_seconds", 3600)
    with pytest.raises(PriceNotFoundError):
        estimate_cost_usd("capt_cefr", "units_15s", 10)


def test_prices_require_a_known_profile_and_unit() -> None:
    with pytest.raises(PriceNotFoundError):
        estimate_cost_usd("stt_stream", "characters", 10)
    with pytest.raises(PriceNotFoundError):
        estimate_cost_usd("capt_local", "audio_seconds", 10)


# --------------------------------------------------------------------------- #
# Monthly cap: states, alert marker, optional-provider blocking (§2.5)
# --------------------------------------------------------------------------- #


def test_cap_and_threshold_come_from_flags_yaml() -> None:
    assert budget.monthly_cap_usd() == pytest.approx(100.0)
    assert budget.alert_threshold() == pytest.approx(0.8)
    assert budget.fx_brl_per_usd() == pytest.approx(5.57)
    assert budget.month_start(FROZEN) == datetime(2026, 12, 1, tzinfo=UTC)


def test_env_overrides_the_cap_the_threshold_and_the_fx(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.ext.core.settings import get_settings

    monkeypatch.setenv("EP_MONTHLY_CAP_USD", "250")
    monkeypatch.setenv("EP_ALERT_THRESHOLD", "0.5")
    monkeypatch.setenv("EP_FX_BRL_PER_USD", "6.00")
    get_settings.cache_clear()
    assert budget.monthly_cap_usd() == pytest.approx(250.0)
    assert budget.alert_threshold() == pytest.approx(0.5)
    assert budget.fx_brl_per_usd() == pytest.approx(6.0)
    get_settings.cache_clear()


async def test_budget_states_follow_the_monthly_cap_with_frozen_time(session) -> None:
    with frozen_time(FROZEN):
        await _seed_cost(session, 50.0)
        await _seed_cost(session, 29.99)
        state = await budget.budget_state(session=session)
        assert state.state == "ok"
        assert state.spent_usd == pytest.approx(79.99)

        await _seed_cost(session, 0.01)  # exactly 80 % of the cap
        state = await budget.budget_state(session=session)
        assert state.state == "alert"
        assert state.ratio == pytest.approx(0.8)
        assert state.remaining_usd == pytest.approx(20.0)

        await _seed_cost(session, 20.0)  # exactly 100 %
        state = await budget.budget_state(session=session)
        assert state.state == "blocked"
        assert state.ratio == pytest.approx(1.0)
        assert state.remaining_usd == pytest.approx(0.0)


async def test_previous_months_do_not_count_towards_the_cap(session) -> None:
    with frozen_time(FROZEN):
        await _seed_usage(session, cost=90.0, at=FROZEN - timedelta(days=40))
        state = await budget.budget_state(session=session)
    assert state.spent_usd == pytest.approx(0.0)
    assert state.state == "ok"


async def test_alert_marker_is_written_and_logged_once(session, caplog) -> None:
    caplog.set_level(logging.WARNING)
    budget.reset_alert_state()
    with frozen_time(FROZEN):
        await _seed_cost(session, 80.0)
        first = await record_usage(
            "deepgram", "flux", "audio_seconds", 10, 0.0008, session=session
        )
        row = await session.get(ProviderUsage, first)
        marker = row.meta["budget.alert"]
        assert marker["state"] == "alert"
        assert marker["ratio"] == pytest.approx(0.800008)
        alerts = [record for record in caplog.records if "monthly budget alert" in record.message]
        assert len(alerts) == 1

        second = await record_usage(
            "deepgram", "flux", "audio_seconds", 10, 0.0008, session=session
        )
        assert "budget.alert" in (await session.get(ProviderUsage, second)).meta
        again = [record for record in caplog.records if "monthly budget alert" in record.message]
        assert len(again) == 1  # one alert per month/state transition


def test_state_for_classifies_ok_alert_and_blocked() -> None:
    assert budget.state_for(0, now=FROZEN).state == "ok"
    assert budget.state_for(79.999, now=FROZEN).state == "ok"
    assert budget.state_for(80, now=FROZEN).state == "alert"
    assert budget.state_for(99.999, now=FROZEN).state == "alert"
    assert budget.state_for(100, now=FROZEN).state == "blocked"
    assert budget.state_for(120, now=FROZEN).state == "blocked"
    # a zero cap blocks as soon as anything is spent
    assert budget.state_for(0, cap_usd=0, now=FROZEN).state == "ok"
    assert budget.state_for(0.01, cap_usd=0, now=FROZEN).state == "blocked"


async def test_cap_blocks_optional_providers_but_lite_keeps_working(session) -> None:
    with frozen_time(FROZEN):
        await _seed_cost(session, 100.0)
        blocked = await budget.budget_state(session=session)
    assert blocked.state == "blocked"

    # optional providers are gated: realtime, nuance LLM, Speechace
    assert budget.is_provider_allowed("realtime", "elite", state=blocked) is False
    assert budget.is_provider_allowed("capt_cefr", "ultra", state=blocked) is False
    assert budget.is_provider_allowed("voice_nuance", "elite", state=blocked) is False
    # the required ones keep the lite profile working
    assert budget.is_provider_allowed("llm", "lite", state=blocked) is True
    assert budget.is_provider_allowed("stt", "lite", state=blocked) is True
    assert budget.is_provider_allowed("tts", "lite", state=blocked) is True
    # CAPT is off by configuration (provider: none), for every budget profile.
    assert budget.is_provider_allowed("capt", "lite", state=blocked) is False
    # an unknown kind is never silently blocked
    assert budget.is_provider_allowed("mystery-engine", "lite", state=blocked) is True


async def test_budget_guard_raises_only_for_optional_providers() -> None:
    blocked = budget.state_for(100, now=FROZEN)
    guard = budget.BudgetGuard("elite", state_loader=_state_loader(blocked))
    with pytest.raises(budget.BudgetExceeded) as error:
        await guard("realtime")
    assert error.value.reason == "cap"
    assert error.value.state.state == "blocked"
    assert "the lite profile keeps working" in str(error.value)

    await guard("llm")  # required: never blocked by the cap
    await guard("capt")  # Azure CAPT is required for the lite profile
    await guard("stt")
    assert await guard.allows("realtime") is False
    assert await guard.allows("llm") is True


async def test_budget_guard_allows_optional_providers_under_the_cap() -> None:
    healthy = budget.state_for(10, now=FROZEN)
    guard = budget.BudgetGuard("elite", state_loader=_state_loader(healthy))
    await guard("realtime")
    assert await guard.allows("realtime") is True


async def test_lite_profile_disables_optional_providers_regardless_of_budget() -> None:
    healthy = budget.state_for(1, now=FROZEN)
    assert budget.is_provider_allowed("realtime", "lite", state=healthy) is False
    assert budget.is_provider_allowed("realtime", "elite", state=healthy) is True
    guard = budget.BudgetGuard("lite", state_loader=_state_loader(healthy))
    with pytest.raises(budget.BudgetExceeded) as error:
        await guard("realtime")
    assert error.value.reason == "flag"
    assert "not enabled for budget profile 'lite'" in str(error.value)


# --------------------------------------------------------------------------- #
# Spans: p50/p95 by voice mode
# --------------------------------------------------------------------------- #


def test_percentiles_are_nearest_rank() -> None:
    samples = [400, 100, 300, 200]
    assert spans.p50(samples) == 200
    assert spans.p95(samples) == 400
    assert spans.percentile(samples, 0) == 100
    assert spans.percentile(samples, 100) == 400
    assert spans.percentile([5], 50) == 5
    with pytest.raises(spans.SpanError):
        spans.percentile([], 50)
    with pytest.raises(spans.SpanError):
        spans.percentile([1], 101)

    summary = spans.LatencySummary.from_samples(samples)
    assert (summary.count, summary.min_ms, summary.max_ms) == (4, 100, 400)
    assert summary.mean_ms == pytest.approx(250.0)
    assert summary.to_dict()["p95_ms"] == 400


def test_turn_spans_are_summarised_by_voice_mode() -> None:
    ring = spans.SpanRing(capacity=32)
    spans.record_turn(
        mode="A",
        stt_ms=120,
        eot_ms=300,
        llm_ttft_ms=340,
        tts_ttfb_ms=180,
        network_ms=40,
        ring=ring,
    )
    spans.record_turn(
        mode="A",
        stt_ms=180,
        eot_ms=400,
        llm_ttft_ms=360,
        tts_ttfb_ms=200,
        network_ms=60,
        ring=ring,
    )
    spans.record_turn(mode="B", stt_ms=90, llm_ttft_ms=200, tts_ttfb_ms=100, ring=ring)

    report = spans.latency_report(ring.spans())
    assert sorted(report) == ["A", "B"]
    assert report["A"]["stt"].count == 2
    assert report["A"]["stt"].p50_ms == 120.0
    assert report["A"]["stt"].p95_ms == 180.0
    assert report["A"]["eot"].p95_ms == 400.0
    assert report["B"]["llm_ttft"].p50_ms == 200.0
    assert "eot" not in report["B"]  # mode B detects turns inside the realtime model


def test_span_meta_shapes_the_usage_meta_block() -> None:
    turn = spans.record_turn(
        mode="B",
        session_id="s-1",
        turn_index=4,
        llm_ttft_ms=210,
        tts_ttfb_ms=95,
        ring=spans.SpanRing(),
    )
    assert spans.span_meta(turn) == {"latency": {"B": {"llm_ttft": 210.0, "tts_ttfb": 95.0}}}


def test_span_ring_keeps_the_last_samples_and_resets() -> None:
    ring = spans.SpanRing(capacity=2)
    for milliseconds in (10, 20, 30):
        spans.record_span("stt", milliseconds, ring=ring)
    assert len(ring) == 2
    assert ring.samples("stt") == [20.0, 30.0]

    refreshed = spans.reset_span_ring(capacity=8)
    assert refreshed is spans.get_span_ring()
    assert len(refreshed) == 0


def test_spans_reject_unknown_kinds_and_modes() -> None:
    with pytest.raises(spans.SpanError):
        spans.VoiceSpan(kind="llm_tokens", ms=1)
    with pytest.raises(spans.SpanError):
        spans.VoiceSpan(kind="stt", ms=1, mode="C")
    with pytest.raises(spans.SpanError):
        spans.VoiceSpan(kind="stt", ms=-1)


# --------------------------------------------------------------------------- #
# Report: per day, per provider, cap share and BRL per active speaking hour
# --------------------------------------------------------------------------- #


async def test_report_aggregates_cost_per_day_and_provider(session) -> None:
    with frozen_time(FROZEN):
        await _seed_usage(
            session,
            cost=1.5,
            at=FROZEN - timedelta(days=1),
            provider="openrouter",
            model="m-a",
            unit="tokens_in",
            qty=1000,
            profile="voice_fast",
        )
        await _seed_usage(
            session,
            cost=0.5,
            at=FROZEN,
            provider="openrouter",
            model="m-a",
            unit="tokens_out",
            qty=200,
            profile="voice_fast",
        )
        await _seed_usage(
            session,
            cost=0.25,
            at=FROZEN,
            provider="deepgram",
            model="flux",
            unit="audio_seconds",
            qty=60,
            profile="stt_stream",
        )
        report = await build_usage_report(days=5, session=session)

    assert report.totals.cost_usd == pytest.approx(2.25)
    assert report.totals.records == 3
    assert report.totals.units == {"audio_seconds": 60.0, "tokens_in": 1000.0, "tokens_out": 200.0}
    assert len(report.by_day) == 5
    assert report.by_day[-1].day == FROZEN.date()
    assert report.by_day[-1].cost_usd == pytest.approx(0.75)
    assert report.by_day[-1].records == 2
    assert report.by_day[-2].cost_usd == pytest.approx(1.5)
    assert report.by_day[0].cost_usd == 0.0  # zero-filled, no gaps
    assert [bucket.provider for bucket in report.by_provider] == ["openrouter", "deepgram"]
    assert report.by_provider[0].cost_usd == pytest.approx(2.0)
    assert report.by_provider[0].records == 2
    assert report.by_provider[0].units == {"tokens_in": 1000.0, "tokens_out": 200.0}
    assert [bucket.profile for bucket in report.by_profile] == ["voice_fast", "stt_stream"]
    # the cap is month-to-date (December: 0.50 + 0.25), the totals cover the window
    assert report.cap.spent_usd == pytest.approx(0.75)
    assert report.cap.ratio == pytest.approx(0.0075)
    assert report.cap.state == "ok"
    assert report.window.days == 5
    assert report.window.to_utc == FROZEN

    payload = json.loads(report_as_json(report))
    assert payload["totals"]["cost_usd"] == pytest.approx(2.25)
    assert payload["window"]["days"] == 5
    assert "cost_brl_per_hour" in payload


async def test_report_includes_latency_by_voice_mode(session) -> None:
    turn = [
        spans.VoiceSpan(kind="llm_ttft", ms=250, mode="A"),
        spans.VoiceSpan(kind="llm_ttft", ms=350, mode="A"),
        spans.VoiceSpan(kind="stt", ms=120, mode="A"),
    ]
    with frozen_time(FROZEN):
        await _seed_cost(session, 1.0)
        report = await build_usage_report(days=5, session=session, spans=turn)
    assert report.latency["A"]["llm_ttft"].p50_ms == 250.0
    assert report.latency["A"]["llm_ttft"].p95_ms == 350.0
    assert report.latency["A"]["stt"].p95_ms == 120.0
    assert report.latency["B"] == {}


async def test_report_is_scoped_to_one_user(session) -> None:
    mine = VoiceSession(user_id=USER_ID, kind="conversation", engine="cascade")
    theirs = VoiceSession(user_id=OTHER_USER_ID, kind="conversation", engine="cascade")
    session.add_all([mine, theirs])
    await session.flush()

    with frozen_time(FROZEN):
        await _seed_usage(session, cost=1.0, session_id=mine.id)
        await _seed_usage(session, cost=3.0, session_id=theirs.id)
        await _seed_usage(session, cost=5.0, session_id=None)  # cluster-wide job: nobody's
        scoped = await build_usage_report(days=5, user_id=USER_ID, session=session)
        everyone = await build_usage_report(days=5, session=session)

    assert scoped.totals.cost_usd == pytest.approx(1.0)
    assert scoped.totals.records == 1
    assert everyone.totals.cost_usd == pytest.approx(9.0)


async def test_cost_per_active_speaking_hour_in_brl(session) -> None:
    voice = VoiceSession(user_id=USER_ID, kind="conversation", engine="cascade")
    session.add(voice)
    await session.flush()

    with frozen_time(FROZEN):
        for turn_index, duration_ms in enumerate((3_600_000, 3_600_000)):
            session.add(
                Utterance(
                    session_id=voice.id,
                    user_id=USER_ID,
                    turn_index=turn_index,
                    speaker="learner",
                    duration_ms=duration_ms,
                    created_at=FROZEN,
                )
            )
        session.add(
            Utterance(
                session_id=voice.id,
                user_id=USER_ID,
                turn_index=2,
                speaker="tutor",
                duration_ms=9_000_000,  # tutor audio is not speaking practice
                created_at=FROZEN,
            )
        )
        await session.flush()
        await _seed_usage(session, cost=2.0, session_id=voice.id)
        report = await build_usage_report(days=5, session=session, fx_brl_per_usd=5.57)

    assert report.speaking.active_seconds == pytest.approx(7200.0)
    assert report.speaking.active_hours == pytest.approx(2.0)
    assert report.fx_brl_per_usd == pytest.approx(5.57)
    assert report.cost_brl_total == pytest.approx(11.14)
    assert report.cost_brl_per_hour == pytest.approx(5.57)


async def test_report_has_no_brl_per_hour_without_speaking_time(session) -> None:
    with frozen_time(FROZEN):
        await _seed_cost(session, 1.0)
        report = await build_usage_report(days=5, session=session)
    assert report.speaking.active_hours == 0.0
    assert report.cost_brl_per_hour is None


async def test_report_rejects_an_empty_window(session) -> None:
    with pytest.raises(ValueError, match="days must be"):
        await build_usage_report(days=0, session=session)


# --------------------------------------------------------------------------- #
# HTTP seam: the route requires the upstream JWT (T3.3/issue #16)
# --------------------------------------------------------------------------- #


async def test_usage_route_requires_the_upstream_jwt() -> None:
    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("usage",)))
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://test"
    ) as client:
        unauthenticated = await client.get("/api/ext/usage")
        assert unauthenticated.status_code == 401
        pending_jwt = await client.get(
            "/api/ext/usage", headers={"Authorization": "Bearer test-token"}
        )
        assert pending_jwt.status_code == 401


async def test_usage_route_returns_the_report_once_the_user_is_known(session, monkeypatch) -> None:
    from app.ext.api import usage as usage_api
    from app.ext.api.deps import CurrentUser, current_user

    @asynccontextmanager
    async def scope() -> AsyncIterator[object]:
        yield session

    monkeypatch.setattr(usage_api, "session_scope", scope)
    voice = VoiceSession(user_id=USER_ID, kind="conversation", engine="cascade")
    session.add(voice)
    await session.flush()

    application = FastAPI()
    application.include_router(build_router(PUBLIC_PREFIX, ("usage",)))
    application.dependency_overrides[current_user] = lambda: CurrentUser(id=USER_ID)

    with frozen_time(FROZEN):
        await _seed_usage(session, cost=2.0, session_id=voice.id)
        async with AsyncClient(
            transport=ASGITransport(app=application), base_url="http://test"
        ) as client:
            response = await client.get(
                "/api/ext/usage?days=7", headers={"Authorization": "Bearer test-token"}
            )
    assert response.status_code == 200
    payload = response.json()
    assert payload["totals"]["cost_usd"] == pytest.approx(2.0)
    assert payload["window"]["days"] == 7
    assert payload["cap"]["state"] == "ok"
    assert payload["by_provider"][0]["provider"] == "openrouter"
    assert payload["cost_brl_per_hour"] is None

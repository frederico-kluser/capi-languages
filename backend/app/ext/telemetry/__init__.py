"""Telemetry of usage, cost, latency and the monthly cap (ROADMAP T2.3, §3.2).

Public surface of the package:

* :func:`app.ext.telemetry.usage.record_usage` — the single API that appends to
  ``ep.provider_usage``, used by LLM, STT, TTS and CAPT;
* :func:`app.ext.telemetry.spans.record_turn` — the p50/p95 per-turn voice spans
  by mode A/B;
* :class:`app.ext.telemetry.budget.BudgetGuard` — the monthly cap of
  ``config/flags.yaml`` as a callable gate;
* :func:`app.ext.telemetry.report.build_usage_report` — the aggregated report
  behind ``GET /api/ext/usage`` and ``scripts/usage_report.py``.

Metrics only: no audio and no transcript ever enter telemetry (§3.5, T2.3).
"""

from __future__ import annotations

from app.ext.telemetry.budget import (
    ALERT_MARKER,
    BudgetExceeded,
    BudgetGuard,
    BudgetState,
    alert_threshold,
    annotate_alert,
    budget_state,
    fx_brl_per_usd,
    is_optional_provider,
    is_provider_allowed,
    log_alert,
    month_start,
    month_to_date_usd,
    monthly_cap_usd,
    provider_enabled,
    reset_alert_state,
    state_for,
)
from app.ext.telemetry.report import (
    BudgetReport,
    DayUsage,
    LatencyBucket,
    ProfileUsageBucket,
    ProviderUsageBucket,
    SpeakingReport,
    UsageReport,
    UsageWindow,
    build_usage_report,
    report_as_json,
)
from app.ext.telemetry.spans import (
    SPAN_KINDS,
    VOICE_MODES,
    LatencySummary,
    SpanError,
    SpanRing,
    VoiceSpan,
    get_span_ring,
    latency_by_mode,
    latency_report,
    p50,
    p95,
    percentile,
    record_span,
    record_turn,
    reset_span_ring,
    span_meta,
)
from app.ext.telemetry.usage import (
    UNITS,
    LLMUsageLike,
    PriceNotFoundError,
    TelemetryError,
    UsageRecord,
    completion_usage_records,
    estimate_cost_usd,
    hourly_rate,
    normalise_unit,
    record_usage,
    sanitise_meta,
    usage_from_completion,
)

__all__ = [
    "ALERT_MARKER",
    "BudgetExceeded",
    "BudgetGuard",
    "BudgetReport",
    "BudgetState",
    "DayUsage",
    "LLMUsageLike",
    "LatencyBucket",
    "LatencySummary",
    "PriceNotFoundError",
    "ProfileUsageBucket",
    "ProviderUsageBucket",
    "SPAN_KINDS",
    "SpanError",
    "SpanRing",
    "SpeakingReport",
    "TelemetryError",
    "UNITS",
    "UsageRecord",
    "UsageReport",
    "UsageWindow",
    "VOICE_MODES",
    "VoiceSpan",
    "alert_threshold",
    "annotate_alert",
    "budget_state",
    "build_usage_report",
    "completion_usage_records",
    "estimate_cost_usd",
    "fx_brl_per_usd",
    "get_span_ring",
    "hourly_rate",
    "is_optional_provider",
    "is_provider_allowed",
    "latency_by_mode",
    "latency_report",
    "log_alert",
    "month_start",
    "month_to_date_usd",
    "monthly_cap_usd",
    "normalise_unit",
    "p50",
    "p95",
    "percentile",
    "provider_enabled",
    "record_span",
    "record_turn",
    "record_usage",
    "report_as_json",
    "reset_alert_state",
    "reset_span_ring",
    "sanitise_meta",
    "span_meta",
    "state_for",
    "usage_from_completion",
]

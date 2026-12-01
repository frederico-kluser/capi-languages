"""Usage and cost accounting for every paid provider call (ROADMAP T2.3, §3.5).

``ep.provider_usage`` is the single ledger of what the system spends.  The
canonical table carries one ``unit``/``qty`` pair per row, so one chat completion
whose prompt and completion tokens are both metered produces two rows whose
``cost_usd`` adds up to the cost the provider charged (see
:func:`completion_usage_records`).

Nothing here stores learner content: no audio, no transcript, no prompt text.
``meta`` accepts metrics only (latencies, token counts, ids, hashes) and
:func:`record_usage` **rejects** payload-like keys and oversized/opaque values
instead of writing them (task constraint: metrics only).

Prices always come from ``config/providers.yaml`` (§3.6) through
:mod:`app.ext.core.config`; nothing is hardcoded here.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Protocol

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core import config as ext_config
from app.ext.core.clock import utcnow
from app.ext.db.models import ProviderUsage
from app.ext.db.session import session_scope
from app.ext.telemetry import budget
from app.ext.telemetry.spans import VoiceSpan, span_meta

logger = logging.getLogger(__name__)

#: The five metered units of ROADMAP §3.5 (``unit`` column).
UNITS: tuple[str, ...] = (
    "tokens_in",
    "tokens_out",
    "audio_seconds",
    "characters",
    "units_15s",
)

_MILLION = Decimal("1000000")
_SIX_PLACES = Decimal("0.000001")

#: Longest string accepted in ``meta``; longer values are content, not metrics.
MAX_META_STRING = 512

#: Normalised ``meta`` keys that would smuggle audio or transcript into telemetry.
FORBIDDEN_META_KEYS = frozenset(
    {
        "audio",
        "audiob64",
        "audiobase64",
        "audioblob",
        "audiobytes",
        "audiodata",
        "audiopcm",
        "audiourl",
        "audiowav",
        "base64",
        "blob",
        "bytes",
        "content",
        "message",
        "messages",
        "pcm",
        "prompt",
        "prompttext",
        "quote",
        "responsetext",
        "spoken",
        "text",
        "transcripttext",
        "transcriptverbatim",
        "transcript",
        "rawtranscript",
        "utterancetext",
        "wav",
        "waveform",
    }
)

#: Prefixes banned in ``meta`` keys (``transcript_stream``, ``audio_s3_uri``…).
FORBIDDEN_META_PREFIXES: tuple[str, ...] = ("audio", "transcript")

_KEY_JUNK = re.compile(r"[^a-z0-9]")


class TelemetryError(ValueError):
    """A usage record does not satisfy the ``ep.provider_usage`` contract."""


class PriceNotFoundError(TelemetryError):
    """``config/providers.yaml`` has no per-unit price for that profile/unit."""


class LLMUsageLike(Protocol):
    """Structural type of :class:`llm_router.Usage` (imported lazily elsewhere).

    Declared as a protocol so the telemetry package never depends on the router
    package (``packages/llm_router``) at import time: workers, the CLI and the
    API can record usage without pulling an HTTP provider adapter in.
    """

    provider: str
    model: str
    profile: str
    tokens_in: int
    tokens_out: int
    cache_read_tokens: int
    cost_usd: float
    ttft_ms: int | None
    latency_ms: int | None
    meta: Mapping[str, Any]


@dataclass(frozen=True)
class UsageRecord:
    """One validated ``ep.provider_usage`` row, before it is written."""

    provider: str
    model: str
    unit: str
    qty: Decimal
    cost_usd: Decimal
    latency_ms: int | None = None
    session_id: uuid.UUID | None = None
    profile: str = ""
    meta: dict[str, Any] = field(default_factory=dict)

    def as_kwargs(self) -> dict[str, Any]:
        """Keyword arguments for :func:`record_usage`."""
        return {
            "provider": self.provider,
            "model": self.model,
            "unit": self.unit,
            "qty": self.qty,
            "cost_usd": self.cost_usd,
            "latency_ms": self.latency_ms,
            "session_id": self.session_id,
            "profile": self.profile,
            "meta": dict(self.meta),
        }


def normalise_unit(unit: str) -> str:
    """Validate the ``unit`` column against :data:`UNITS`."""
    value = str(unit).strip()
    if value not in UNITS:
        raise TelemetryError(f"unknown unit {unit!r}; expected one of {', '.join(UNITS)}")
    return value


def _as_decimal(value: float | int | str | Decimal, name: str) -> Decimal:
    """Convert a quantity to a non-negative ``Decimal`` with six decimals."""
    if isinstance(value, bool) or value is None:
        raise TelemetryError(f"{name} must be a number, got {value!r}")
    try:
        number = Decimal(str(value))
    except (ArithmeticError, ValueError) as error:
        raise TelemetryError(f"{name} must be a number, got {value!r}") from error
    if not number.is_finite():
        raise TelemetryError(f"{name} must be finite, got {value!r}")
    if number < 0:
        raise TelemetryError(f"{name} cannot be negative, got {value!r}")
    try:
        return number.quantize(_SIX_PLACES, rounding=ROUND_HALF_UP)
    except ArithmeticError as error:  # pragma: no cover - absurd magnitudes only
        raise TelemetryError(f"{name} is out of range: {value!r}") from error


def _as_cost(value: float | int | str | Decimal) -> Decimal:
    return _as_decimal(value, "cost_usd")


def _as_text(value: str, name: str, *, required: bool = True) -> str:
    text = str(value or "").strip()
    if required and not text:
        raise TelemetryError(f"{name} is required")
    return text


def _as_latency(latency_ms: int | float | None) -> int | None:
    if latency_ms is None:
        return None
    if isinstance(latency_ms, bool):
        raise TelemetryError(f"latency_ms must be an integer, got {latency_ms!r}")
    number = _as_decimal(latency_ms, "latency_ms")
    return int(number)


def _as_session_id(session_id: uuid.UUID | str | None) -> uuid.UUID | None:
    if session_id is None or session_id == "":
        return None
    if isinstance(session_id, uuid.UUID):
        return session_id
    try:
        return uuid.UUID(str(session_id))
    except (ValueError, AttributeError, TypeError) as error:
        raise TelemetryError(f"session_id must be a UUID, got {session_id!r}") from error


def _normalise_key(key: Any) -> str:
    return _KEY_JUNK.sub("", str(key).casefold())


def _check_key(key: Any, path: str) -> str:
    plain = str(key)
    if not plain:
        raise TelemetryError(f"meta keys must be non-empty ({path})")
    normalised = _normalise_key(plain)
    if normalised in FORBIDDEN_META_KEYS:
        raise TelemetryError(
            f"meta.{path} is not a metric: telemetry never stores audio or transcript "
            "(ROADMAP T2.3)"
        )
    for prefix in FORBIDDEN_META_PREFIXES:
        if normalised.startswith(prefix):
            raise TelemetryError(
                f"meta.{path} is not a metric: telemetry never stores audio or transcript "
                "(ROADMAP T2.3)"
            )
    return plain


def _jsonable(value: Any, path: str) -> Any:
    """Return a JSON-safe copy of a ``meta`` value, rejecting content payloads."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        raise TelemetryError(f"meta.{path} is binary: telemetry never stores audio (ROADMAP T2.3)")
    if isinstance(value, str):
        if len(value) > MAX_META_STRING:
            raise TelemetryError(
                f"meta.{path} is {len(value)} characters long; telemetry stores metrics, "
                f"not content (limit {MAX_META_STRING})"
            )
        return value
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, Mapping):
        return {
            _check_key(key, f"{path}.{key}" if path else str(key)): _jsonable(
                item, f"{path}.{key}" if path else str(key)
            )
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        return [
            _jsonable(item, f"{path}[{index}]") for index, item in enumerate(value)
        ]
    return str(value)


def sanitise_meta(meta: Mapping[str, Any] | None) -> dict[str, Any]:
    """Validate and JSON-normalise the ``meta`` column (metrics only)."""
    if not meta:
        return {}
    sanitised = _jsonable(dict(meta), "")
    if not isinstance(sanitised, dict):  # pragma: no cover - dict input stays a dict
        raise TelemetryError("meta must be a mapping")
    return sanitised


def _utc(instant: datetime | None) -> datetime:
    """UTC-normalise a timestamp; defaults to :func:`app.ext.core.clock.utcnow`."""
    if instant is None:
        return utcnow()
    if instant.tzinfo is None:
        return instant.replace(tzinfo=UTC)
    return instant.astimezone(UTC)


async def record_usage(
    provider: str,
    model: str,
    unit: str,
    qty: float | int | Decimal,
    cost_usd: float | int | Decimal,
    latency_ms: int | None = None,
    session_id: uuid.UUID | str | None = None,
    profile: str = "",
    meta: Mapping[str, Any] | None = None,
    *,
    session: AsyncSession | None = None,
    ts: datetime | None = None,
) -> int:
    """Append one row to ``ep.provider_usage`` and return its id (ROADMAP T2.3).

    The single entry point for LLM, STT, TTS and CAPT accounting.  ``profile`` is
    the *provider* profile of ``config/providers.yaml`` (``voice_fast``,
    ``stt_stream``, ``tts_reference``, ``capt_primary``…), the same value
    ``llm_router.Usage.profile`` carries; it is stored verbatim.

    ``session`` lets a caller join an existing transaction (tests, workers); when
    it is omitted the row is written in its own :func:`session_scope`.  While the
    month is at or above the alert threshold the row is marked with a
    ``meta["budget.alert"]`` block (ROADMAP §2.5) — telemetry itself never emits
    an event and never blocks a call.

    ``ts`` defaults to :func:`app.ext.core.clock.utcnow`, so tests freeze time.
    """
    row = ProviderUsage(
        ts=_utc(ts),
        provider=_as_text(provider, "provider"),
        model=_as_text(model, "model"),
        profile=_as_text(profile, "profile", required=False),
        unit=normalise_unit(unit),
        qty=_as_decimal(qty, "qty"),
        cost_usd=_as_cost(cost_usd),
        latency_ms=_as_latency(latency_ms),
        session_id=_as_session_id(session_id),
        meta=sanitise_meta(meta),
    )
    if session is not None:
        return await _write(session, row)
    async with session_scope() as owned:
        return await _write(owned, row)


async def _write(session: AsyncSession, row: ProviderUsage) -> int:
    """Insert ``row``, annotate the monthly budget state and return its id."""
    session.add(row)
    await session.flush()
    try:
        state = await budget.budget_state(session=session)
    except SQLAlchemyError:  # pragma: no cover - a broken budget query must not lose usage
        logger.warning("could not evaluate the monthly budget for this usage row", exc_info=True)
    else:
        if state.state != "ok":
            row.meta = budget.annotate_alert(row.meta or {}, state)
            await session.flush()
            budget.log_alert(state)
    return int(row.id)


def hourly_rate(profile: str) -> Decimal:
    """List price of one hour of ``profile``, in USD, read from providers.yaml."""
    spec = ext_config.profile(profile)
    raw = spec.get("cost_usd_per_hour")
    if raw is None:
        raise PriceNotFoundError(f"profile {profile!r} has no cost_usd_per_hour")
    if isinstance(raw, Mapping):
        total = Decimal(str(raw.get("base", 0)))
        if (spec.get("params") or {}).get("prosody"):
            total += Decimal(str(raw.get("prosody", 0)))
        return total
    return Decimal(str(raw))


def estimate_cost_usd(
    profile: str, unit: str, qty: float | int | Decimal
) -> Decimal:
    """Price ``qty`` of ``unit`` for a providers.yaml ``profile`` (no hardcoded prices).

    Supported price shapes of §3.6: ``cost_usd_per_1m`` (tokens), ``cost_usd_per_min``
    and ``cost_usd_per_hour`` (audio), ``cost_usd_per_1m_chars`` (TTS).  A range
    (``[...]``) resolves to its highest value: the budget guard must never
    underestimate real spend.  Fixed monthly plans (``capt_cefr``) have no
    per-unit price — callers record ``units_15s`` with ``cost_usd=0`` and track
    the subscription outside the ledger, so passing them here raises
    :class:`PriceNotFoundError`.
    """
    quantity = _as_decimal(qty, "qty")
    spec = ext_config.profile(profile)
    unit_name = normalise_unit(unit)

    if unit_name in {"tokens_in", "tokens_out"}:
        rates = spec.get("cost_usd_per_1m") or {}
        key = "in" if unit_name == "tokens_in" else "out"
        if key not in rates:
            raise PriceNotFoundError(f"profile {profile!r} has no cost_usd_per_1m[{key!r}]")
        return _as_cost(quantity / _MILLION * Decimal(str(rates[key])))

    if unit_name == "audio_seconds":
        if "cost_usd_per_min" in spec:
            return _as_cost(quantity / Decimal(60) * Decimal(str(spec["cost_usd_per_min"])))
        if "cost_usd_per_hour" in spec:
            return _as_cost(quantity / Decimal(3600) * hourly_rate(profile))
        raise PriceNotFoundError(
            f"profile {profile!r} has neither cost_usd_per_min nor cost_usd_per_hour"
        )

    if unit_name == "characters":
        rates = spec.get("cost_usd_per_1m_chars")
        if rates is None:
            raise PriceNotFoundError(f"profile {profile!r} has no cost_usd_per_1m_chars")
        if isinstance(rates, (list, tuple)):
            if not rates:
                raise PriceNotFoundError(f"profile {profile!r} has an empty price range")
            rate = Decimal(str(max(rates)))
        else:
            rate = Decimal(str(rates))
        return _as_cost(quantity / _MILLION * rate)

    raise PriceNotFoundError(
        f"profile {profile!r} has a fixed monthly price; record {unit_name!r} with an "
        "explicit cost_usd instead of deriving it"
    )


def _split_cost(
    profile: str, tokens_in: int, tokens_out: int, total: Decimal
) -> tuple[Decimal, Decimal]:
    """Split one completion's cost between ``tokens_in`` and ``tokens_out``.

    The router charges the provider's real cost (cache hits included), so the
    split is proportional to the *list price* of each side.  The two parts always
    add up to ``total`` (the second is the remainder), which keeps the ledger
    balanced even with six-decimal rounding.
    """
    if tokens_out <= 0:
        return total, Decimal(0)
    if tokens_in <= 0:
        return Decimal(0), total
    try:
        rates = ext_config.profile(profile).get("cost_usd_per_1m") or {}
        price_in = Decimal(str(rates.get("in", 0)))
        price_out = Decimal(str(rates.get("out", 0)))
    except ext_config.ConfigError:
        price_in = price_out = Decimal(0)
    weight_in = Decimal(tokens_in) * price_in
    weight_out = Decimal(tokens_out) * price_out
    if weight_in <= 0 and weight_out <= 0:
        return total, Decimal(0)
    share = weight_in / (weight_in + weight_out)
    return _as_cost(total * share), total - _as_cost(total * share)


def completion_usage_records(
    usage: LLMUsageLike,
    *,
    session_id: uuid.UUID | str | None = None,
    latency_ms: int | None = None,
    profile: str | None = None,
    meta: Mapping[str, Any] | None = None,
    spans: Sequence[VoiceSpan] | None = None,
) -> list[UsageRecord]:
    """Shape one ``llm_router.Usage`` into its ``ep.provider_usage`` rows.

    Pure function: no database, no clock.  ``tokens_in`` and ``tokens_out`` are
    separate units in §3.5, so a completion yields up to two rows; ``ttft_ms``,
    the cached prompt tokens, the cache-hit flag and the voice spans of the turn
    (``meta["latency"]``, see :func:`app.ext.telemetry.spans.span_meta`) travel in
    ``meta`` because the canonical table has no column for them (§3.5, §R4.1).
    """
    provider = _as_text(str(getattr(usage, "provider", "") or ""), "provider")
    model = _as_text(str(getattr(usage, "model", "") or ""), "model")
    profile_name = _as_text(
        str(profile or getattr(usage, "profile", "") or ""), "profile", required=False
    )
    tokens_in = int(getattr(usage, "tokens_in", 0) or 0)
    tokens_out = int(getattr(usage, "tokens_out", 0) or 0)
    if tokens_in < 0 or tokens_out < 0:
        raise TelemetryError("token counts cannot be negative")
    cache_read = int(getattr(usage, "cache_read_tokens", 0) or 0)
    total = _as_cost(getattr(usage, "cost_usd", 0) or 0)
    call_latency = latency_ms if latency_ms is not None else getattr(usage, "latency_ms", None)

    call_meta: dict[str, Any] = sanitise_meta(getattr(usage, "meta", None))
    ttft = getattr(usage, "ttft_ms", None)
    if ttft is not None:
        call_meta["ttft_ms"] = int(ttft)
    if cache_read > 0:
        call_meta["tokens_in_cached"] = cache_read
        call_meta["cache_hit"] = True
    if meta:
        call_meta.update(sanitise_meta(meta))
    if spans:
        call_meta.update(span_meta(spans))

    cost_in, cost_out = _split_cost(profile_name, tokens_in, tokens_out, total)
    row_latency = _as_latency(call_latency)
    row_session = _as_session_id(session_id)
    records: list[UsageRecord] = []
    if tokens_in > 0 or tokens_out <= 0:
        records.append(
            UsageRecord(
                provider=provider,
                model=model,
                unit="tokens_in",
                qty=Decimal(tokens_in),
                cost_usd=cost_in,
                latency_ms=row_latency,
                session_id=row_session,
                profile=profile_name,
                meta=call_meta,
            )
        )
    if tokens_out > 0:
        records.append(
            UsageRecord(
                provider=provider,
                model=model,
                unit="tokens_out",
                qty=Decimal(tokens_out),
                cost_usd=cost_out,
                latency_ms=row_latency,
                session_id=row_session,
                profile=profile_name,
                meta=call_meta,
            )
        )
    return records


async def usage_from_completion(
    usage: LLMUsageLike,
    *,
    session_id: uuid.UUID | str | None = None,
    latency_ms: int | None = None,
    profile: str | None = None,
    meta: Mapping[str, Any] | None = None,
    spans: Sequence[VoiceSpan] | None = None,
    session: AsyncSession | None = None,
) -> list[int]:
    """Record the usage of one completion and return the new row ids.

    ``usage`` is an :class:`llm_router.Usage` (structurally: provider, model,
    profile, token counts, cost and latencies).  ``spans`` are the voice spans of
    the same turn, persisted durably in ``meta["latency"]`` (T2.3).
    """
    records = completion_usage_records(
        usage,
        session_id=session_id,
        latency_ms=latency_ms,
        profile=profile,
        meta=meta,
        spans=spans,
    )
    return [
        await record_usage(**record.as_kwargs(), session=session) for record in records
    ]


__all__ = [
    "FORBIDDEN_META_KEYS",
    "FORBIDDEN_META_PREFIXES",
    "LLMUsageLike",
    "MAX_META_STRING",
    "PriceNotFoundError",
    "TelemetryError",
    "UNITS",
    "UsageRecord",
    "completion_usage_records",
    "estimate_cost_usd",
    "hourly_rate",
    "normalise_unit",
    "record_usage",
    "sanitise_meta",
    "usage_from_completion",
]

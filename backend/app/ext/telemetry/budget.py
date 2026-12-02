"""Monthly spending cap, alert state and paid-provider gating (ROADMAP T2.3, §2.5).

``config/flags.yaml`` (§3.6) owns the cap: ``monthly_cap_usd`` and
``alert_threshold``.  The environment overrides them (``EP_MONTHLY_CAP_USD``,
``EP_ALERT_THRESHOLD``, ``EP_FX_BRL_PER_USD``), which is how a deployment tightens
the budget without editing a generated file.

Rules implemented here, verbatim from §2.5 and the T2.3 acceptance criteria:

* month-to-date spend comes from ``ep.provider_usage`` for the current UTC month;
* at ``alert_threshold`` (80% by default) the system **alerts**: a log line and a
  ``meta["budget.alert"]`` block on the usage rows written from then on.  No new
  event type is invented (§3.7 owns the event catalogue);
* at 100% **optional** paid providers are blocked while the ``lite`` profile keeps
  working: :func:`is_provider_allowed` answers the policy question and
  :class:`BudgetGuard` raises :class:`BudgetExceeded` at the call site.

Which providers are *optional* is not hardcoded: a provider profile of
``config/providers.yaml`` is optional when it carries a ``flag`` (§3.6), and a
provider *kind* (``llm``, ``stt``, ``tts``, ``capt``, ``realtime``…) is optional
only when **every** profile behind it is flag-gated.  That is why ``capt`` (with
the always-on ``capt_primary``) keeps working while ``capt_cefr`` does not.

Every instant comes from :func:`app.ext.core.clock.utcnow`, so tests freeze time
with ``frozen_time`` and no code path depends on ``datetime.now``.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ext.core import config as ext_config
from app.ext.core.clock import utcnow
from app.ext.core.settings import get_settings
from app.ext.db.models import ProviderUsage
from app.ext.db.session import session_scope

logger = logging.getLogger(__name__)

#: ``meta`` key carried by usage rows written while the cap is under alert/blocked.
ALERT_MARKER = "budget.alert"

#: Budget states, in severity order.
STATES: tuple[str, ...] = ("ok", "alert", "blocked")

#: Prefix of each ``providers.yaml`` profile name → provider kind (umbrella kinds).
_KIND_PREFIXES: tuple[tuple[str, str], ...] = (
    ("voice_", "llm"),
    ("llm_", "llm"),
    ("diagnostic_", "llm"),
    ("stt_", "stt"),
    ("tts_", "tts"),
    ("capt_", "capt"),
    ("realtime", "realtime"),
    ("embedding", "embeddings"),
    ("lexicon", "lexicon"),
)

#: Last state logged per month, so an alert is emitted once per transition.
_alerted: dict[str, str] = {}


def _env_override(name: str) -> bool:
    """True when the environment (not flags.yaml) supplied ``name``."""
    return name in get_settings().model_fields_set


def monthly_cap_usd() -> float:
    """Monthly cap in USD: ``EP_MONTHLY_CAP_USD`` wins over ``flags.yaml``."""
    settings = get_settings()
    if _env_override("EP_MONTHLY_CAP_USD"):
        return float(settings.EP_MONTHLY_CAP_USD)
    return float(ext_config.flags().get("monthly_cap_usd", 0.0))


def alert_threshold() -> float:
    """Alert ratio (0.8 = 80%): ``EP_ALERT_THRESHOLD`` wins over ``flags.yaml``."""
    settings = get_settings()
    if _env_override("EP_ALERT_THRESHOLD"):
        return float(settings.EP_ALERT_THRESHOLD)
    return float(ext_config.flags().get("alert_threshold", 0.8))


def fx_brl_per_usd() -> float:
    """BRL per USD: ``EP_FX_BRL_PER_USD`` wins over ``providers.yaml`` (§3.6)."""
    settings = get_settings()
    if _env_override("EP_FX_BRL_PER_USD"):
        return float(settings.EP_FX_BRL_PER_USD)
    return float(ext_config.providers().get("fx_brl_per_usd", 5.57))


def month_start(now: datetime | None = None) -> datetime:
    """First instant of the UTC month that contains ``now``."""
    instant = _utc(now)
    return instant.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _utc(instant: datetime | None) -> datetime:
    if instant is None:
        return utcnow()
    if instant.tzinfo is None:
        return instant.replace(tzinfo=UTC)
    return instant.astimezone(UTC)


@dataclass(frozen=True)
class BudgetState:
    """Spending snapshot of the current month (T2.3)."""

    cap_usd: float
    spent_usd: float
    ratio: float
    state: str
    alert_threshold: float
    month_start: datetime
    as_of: datetime

    @property
    def remaining_usd(self) -> float:
        return max(self.cap_usd - self.spent_usd, 0.0)

    @property
    def blocked(self) -> bool:
        return self.state == "blocked"

    @property
    def alert(self) -> bool:
        return self.state == "alert"

    def marker(self) -> dict[str, Any]:
        """The ``meta["budget.alert"]`` payload written on usage rows."""
        return {
            "state": self.state,
            "ratio": round(self.ratio, 6),
            "spent_usd": round(self.spent_usd, 6),
            "cap_usd": self.cap_usd,
            "threshold": self.alert_threshold,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "cap_usd": self.cap_usd,
            "spent_usd": round(self.spent_usd, 6),
            "ratio": round(self.ratio, 6),
            "state": self.state,
            "alert_threshold": self.alert_threshold,
            "month_start": self.month_start.isoformat(),
            "as_of": self.as_of.isoformat(),
            "remaining_usd": round(self.remaining_usd, 6),
        }


def state_for(
    spent_usd: float | Decimal,
    *,
    cap_usd: float | None = None,
    threshold: float | None = None,
    now: datetime | None = None,
) -> BudgetState:
    """Classify a month-to-date spend as ``ok`` / ``alert`` / ``blocked``.

    Pure function (no database, no clock read beyond ``now``) used by
    :func:`budget_state` and by the tests that pin the thresholds.
    """
    instant = _utc(now)
    cap = float(monthly_cap_usd() if cap_usd is None else cap_usd)
    limit = float(alert_threshold() if threshold is None else threshold)
    spent = Decimal(str(spent_usd))
    cap_decimal = Decimal(str(cap)) if cap > 0 else Decimal(0)
    if cap_decimal > 0:
        ratio_decimal = spent / cap_decimal
    else:
        ratio_decimal = Decimal(0) if spent <= 0 else Decimal(1)
    ratio = float(ratio_decimal)
    if ratio_decimal >= 1:
        state = "blocked"
    elif ratio_decimal >= Decimal(str(limit)):
        state = "alert"
    else:
        state = "ok"
    return BudgetState(
        cap_usd=cap,
        spent_usd=float(spent),
        ratio=ratio,
        state=state,
        alert_threshold=limit,
        month_start=month_start(instant),
        as_of=instant,
    )


async def _spend_since(session: AsyncSession, since: datetime) -> Decimal:
    statement = select(func.coalesce(func.sum(ProviderUsage.cost_usd), 0)).where(
        ProviderUsage.ts >= since
    )
    value = (await session.execute(statement)).scalar_one()
    return Decimal(str(value))


async def month_to_date_usd(
    *, session: AsyncSession | None = None, now: datetime | None = None
) -> Decimal:
    """Spend of the current UTC month, read from ``ep.provider_usage``."""
    start = month_start(now)
    if session is not None:
        return await _spend_since(session, start)
    async with session_scope() as owned:
        return await _spend_since(owned, start)


async def budget_state(
    *, session: AsyncSession | None = None, now: datetime | None = None
) -> BudgetState:
    """Current ``ok|alert|blocked`` state of the monthly cap."""
    instant = _utc(now)
    spent = await month_to_date_usd(session=session, now=instant)
    return state_for(spent, now=instant)


def annotate_alert(meta: Mapping[str, Any], state: BudgetState) -> dict[str, Any]:
    """Return ``meta`` plus the ``budget.alert`` marker (pure)."""
    merged = dict(meta)
    merged[ALERT_MARKER] = state.marker()
    return merged


def log_alert(state: BudgetState) -> bool:
    """Log an alert once per month/state transition; return whether it logged."""
    key = state.month_start.strftime("%Y-%m")
    if _alerted.get(key) == state.state:
        return False
    _alerted[key] = state.state
    percent = state.ratio * 100
    if state.blocked:
        logger.error(
            "monthly budget exhausted: US$ %.2f of US$ %.2f (%.1f%%); optional paid "
            "providers are blocked and the lite profile keeps working",
            state.spent_usd,
            state.cap_usd,
            percent,
        )
    else:
        logger.warning(
            "monthly budget alert: US$ %.2f of US$ %.2f (%.1f%%); threshold %.0f%%",
            state.spent_usd,
            state.cap_usd,
            percent,
            state.alert_threshold * 100,
        )
    return True


def reset_alert_state() -> None:
    """Forget which alerts were already logged (tests, worker restart)."""
    _alerted.clear()


def _kind_of(profile_name: str) -> str:
    """Map a ``providers.yaml`` profile name to its provider kind."""
    lowered = profile_name.lower()
    for prefix, kind in _KIND_PREFIXES:
        if lowered.startswith(prefix):
            return kind
    return lowered


def matching_profiles(provider_kind: str) -> list[tuple[str, dict[str, Any]]]:
    """Profiles of ``providers.yaml`` behind a provider kind.

    ``provider_kind`` may be an exact profile name (``capt_cefr``) or an umbrella
    kind (``llm``, ``stt``, ``tts``, ``capt``…).  Unknown names resolve to nothing.
    """
    profiles = ext_config.providers().get("profiles") or {}
    name = str(provider_kind).strip()
    if name in profiles:
        return [(name, dict(profiles[name]))]
    kind = name.lower()
    return [
        (profile_name, dict(spec))
        for profile_name, spec in profiles.items()
        if _kind_of(profile_name) == kind
    ]


def is_optional_provider(provider_kind: str) -> bool:
    """True when *every* profile behind ``provider_kind`` is flag-gated (§3.6)."""
    specs = matching_profiles(provider_kind)
    if not specs:
        logger.warning(
            "unknown provider kind %r; treating it as required (always allowed)", provider_kind
        )
        return False
    return all(bool(spec.get("flag")) for _, spec in specs)


def _flag_enabled(flag: str, budget_profile: str) -> bool:
    """Is ``flag`` on for ``budget_profile`` (flags.yaml profiles, §2.5)?"""
    profile_flags = ext_config.profile_flags(budget_profile)
    if flag in profile_flags:
        return bool(profile_flags[flag])
    tiers = list((ext_config.flags().get("profiles") or {}).keys())
    if flag in tiers and budget_profile in tiers:
        return tiers.index(budget_profile) >= tiers.index(flag)
    return False


def provider_enabled(provider_kind: str, profile: str | None = None) -> bool:
    """Is this provider kind switched on by the given budget profile?

    A profile that ``providers.yaml`` disables (``provider: none`` /
    ``enabled: false`` — the CAPT engines after plan BYOK §0.5) is off for every
    budget profile: the flag can no longer switch on a provider the app does not
    run at all.
    """
    specs = matching_profiles(provider_kind)
    if not specs:
        return True
    if not any(ext_config.profile_enabled(spec) for _, spec in specs):
        return False
    budget_profile = profile or ext_config.active_profile()
    for _, spec in specs:
        flag = spec.get("flag")
        if not flag:
            return True
        if _flag_enabled(str(flag), budget_profile):
            return True
    return False


def is_provider_allowed(
    provider_kind: str,
    profile: str | None = None,
    *,
    state: BudgetState | None = None,
) -> bool:
    """May this provider kind be called (ROADMAP §2.5, T2.3)?

    Combines the two independent gates: the budget profile's feature flag and the
    monthly cap.  ``state`` is optional so the predicate stays pure; when it is
    omitted only the feature-flag gate is applied.  Required providers (LLM with
    ``voice_fast``, streaming STT, reference TTS, Azure CAPT) are never blocked by
    the cap, which is what keeps the ``lite`` profile working at 100%.
    """
    if not provider_enabled(provider_kind, profile):
        return False
    if state is not None and state.blocked and is_optional_provider(provider_kind):
        return False
    return True


class BudgetExceeded(RuntimeError):
    """A paid optional provider was called while the budget forbids it."""

    def __init__(
        self,
        provider_kind: str,
        state: BudgetState,
        *,
        reason: str = "cap",
        profile: str | None = None,
    ) -> None:
        self.provider_kind = provider_kind
        self.state = state
        self.reason = reason
        self.profile = profile
        if reason == "cap":
            message = (
                f"provider {provider_kind!r} is blocked: the monthly cap was reached "
                f"(US$ {state.spent_usd:.2f} of US$ {state.cap_usd:.2f}); "
                "the lite profile keeps working"
            )
        else:
            message = (
                f"provider {provider_kind!r} is not enabled for budget profile "
                f"{profile or ext_config.active_profile()!r}"
            )
        super().__init__(message)


class BudgetGuard:
    """Callable gate to place before every optional paid provider call (T2.3).

    ``await BudgetGuard()("realtime")`` raises :class:`BudgetExceeded` when the
    provider is disabled for the active profile or when the monthly cap is
    exhausted; required providers return immediately.  ``state_loader`` injects
    the budget snapshot (tests, or a caller that already fetched it), so the gate
    is usable without a database dependency in unit tests.
    """

    def __init__(
        self,
        profile: str | None = None,
        *,
        state_loader: Callable[[], Awaitable[BudgetState]] | None = None,
        session: AsyncSession | None = None,
    ) -> None:
        self._profile = profile
        self._state_loader = state_loader
        self._session = session

    async def state(self) -> BudgetState:
        """The current budget snapshot (one aggregate query unless injected)."""
        if self._state_loader is not None:
            return await self._state_loader()
        return await budget_state(session=self._session)

    async def allows(self, provider_kind: str = "llm", profile: str | None = None) -> bool:
        """Non-raising form of :meth:`__call__`."""
        resolved = profile or self._profile or ext_config.active_profile()
        if not is_optional_provider(provider_kind):
            return provider_enabled(provider_kind, resolved)
        if not provider_enabled(provider_kind, resolved):
            return False
        return not (await self.state()).blocked

    async def __call__(self, provider_kind: str = "llm", profile: str | None = None) -> None:
        resolved = profile or self._profile or ext_config.active_profile()
        if not is_optional_provider(provider_kind):
            return
        if not provider_enabled(provider_kind, resolved):
            raise BudgetExceeded(
                provider_kind, await self.state(), reason="flag", profile=resolved
            )
        state = await self.state()
        if state.blocked:
            raise BudgetExceeded(provider_kind, state, reason="cap", profile=resolved)


__all__ = [
    "ALERT_MARKER",
    "BudgetExceeded",
    "BudgetGuard",
    "BudgetState",
    "STATES",
    "alert_threshold",
    "annotate_alert",
    "budget_state",
    "fx_brl_per_usd",
    "is_optional_provider",
    "is_provider_allowed",
    "log_alert",
    "matching_profiles",
    "month_start",
    "month_to_date_usd",
    "monthly_cap_usd",
    "provider_enabled",
    "reset_alert_state",
    "state_for",
]

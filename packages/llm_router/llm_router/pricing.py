"""Token cost accounting fed by ``config/providers.yaml`` (ROADMAP T2.1, §3.6).

Every profile carries its own prices (``cost_usd_per_1m``); nothing here knows a
model id or a dollar figure. ``cache_read`` is optional: when a provider publishes
a discounted cache-read price the cached prefix is charged at that price, and
when it does not the cached tokens are charged at the regular input price — the
conservative reading, never an invented number (preâmbulo, rule 5).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

#: Prices in the catalog are quoted per million tokens.
TOKENS_PER_UNIT = 1_000_000.0


@dataclass(frozen=True)
class TokenPrice:
    """The three prices of a profile, in USD per million tokens."""

    input_per_1m: float = 0.0
    output_per_1m: float = 0.0
    cache_read_per_1m: float | None = None

    @property
    def priced(self) -> bool:
        """True when the catalog actually quoted a token price for this profile."""
        return self.input_per_1m > 0.0 or self.output_per_1m > 0.0

    @classmethod
    def from_profile(cls, spec: Mapping[str, Any]) -> TokenPrice:
        """Build the price of one ``providers.yaml`` profile (defaults to zero)."""
        raw = spec.get("cost_usd_per_1m")
        if not isinstance(raw, Mapping):
            return cls()
        return cls(
            input_per_1m=_as_price(raw.get("in")) or 0.0,
            output_per_1m=_as_price(raw.get("out")) or 0.0,
            cache_read_per_1m=_as_price(raw.get("cache_read")),
        )

    def cost_usd(
        self,
        *,
        tokens_in: int,
        tokens_out: int,
        cache_read_tokens: int = 0,
    ) -> float:
        """Cost of one call.

        ``tokens_in`` is the provider's total prompt-token count, which already
        includes ``cache_read_tokens`` (OpenAI and OpenRouter both report it that
        way), so the cached slice is charged once, at the cache-read price.
        """
        prompt_tokens = max(0, int(tokens_in))
        cached = max(0, min(int(cache_read_tokens), prompt_tokens))
        uncached = prompt_tokens - cached
        cached_price = self.cache_read_per_1m
        if cached_price is None:
            cached_price = self.input_per_1m
        total = uncached * self.input_per_1m
        total += cached * cached_price
        total += max(0, int(tokens_out)) * self.output_per_1m
        return total / TOKENS_PER_UNIT


def _as_price(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None

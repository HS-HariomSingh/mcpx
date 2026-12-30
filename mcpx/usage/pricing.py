"""Configurable per-model pricing table and cost estimation (local estimates only)."""

from dataclasses import dataclass

from mcpx.providers.base import TokenUsage


@dataclass(frozen=True)
class ModelPricing:
    """USD per 1M tokens."""

    input_per_1m_usd: float
    output_per_1m_usd: float


# Default reference pricing (USD per 1M tokens) — user-overridable.
DEFAULT_PRICING: dict[str, ModelPricing] = {
    "gpt-4o": ModelPricing(2.50, 10.00),
    "gpt-4o-mini": ModelPricing(0.15, 0.60),
    "o3-mini": ModelPricing(1.10, 4.40),
    "claude-3-5-sonnet-latest": ModelPricing(3.00, 15.00),
    "claude-3-5-haiku-latest": ModelPricing(0.80, 4.00),
    "gemini-2.5-flash": ModelPricing(0.15, 0.60),
    "gemini-2.5-pro": ModelPricing(1.25, 10.00),
}


class PricingTable:
    """Estimates request costs from token usage without fabricating provider balances."""

    def __init__(self, overrides: dict[str, ModelPricing] | None = None) -> None:
        self._prices: dict[str, ModelPricing] = dict(DEFAULT_PRICING)
        if overrides:
            self._prices.update(overrides)

    def get_pricing(self, model: str) -> ModelPricing | None:
        return self._prices.get(model)

    def estimate_cost(self, model: str, usage: TokenUsage) -> float:
        pricing = self.get_pricing(model)
        if pricing is None:
            return 0.0
        in_cost = (usage.input_tokens / 1_000_000.0) * pricing.input_per_1m_usd
        out_cost = (usage.output_tokens / 1_000_000.0) * pricing.output_per_1m_usd
        return round(in_cost + out_cost, 8)

    def estimate_unit_cost_per_1k(self, model: str) -> float:
        """Combined heuristic cost per 1K tokens (for cheapest-provider routing)."""
        pricing = self.get_pricing(model)
        if pricing is None:
            return float("inf")
        return (pricing.input_per_1m_usd + pricing.output_per_1m_usd) / 1000.0

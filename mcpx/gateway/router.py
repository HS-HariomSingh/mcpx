"""Provider routing engine supporting priority, cost, latency, manual, and capability strategies."""

from dataclasses import dataclass

from mcpx.config.settings import Settings
from mcpx.providers.base import BaseProvider, ProviderRequest
from mcpx.providers.registry import ProviderRegistry
from mcpx.usage.pricing import PricingTable


@dataclass(frozen=True)
class RouteCandidate:
    """A concrete (provider, model) candidate selected by the router."""

    provider: BaseProvider
    model: str


class ProviderRouter:
    """Selects and ranks eligible providers according to routing strategy and health."""

    def __init__(
        self,
        registry: ProviderRegistry,
        settings: Settings,
        pricing: PricingTable | None = None,
    ) -> None:
        self.registry = registry
        self.settings = settings
        self.pricing = pricing or PricingTable()
        self._ema_latency_ms: dict[str, float] = {}

    def default_model_for(self, provider_name: str) -> str:
        mapping = {
            "openai": self.settings.openai_default_model,
            "anthropic": self.settings.anthropic_default_model,
            "gemini": self.settings.gemini_default_model,
        }
        return mapping.get(provider_name.lower(), "")

    def record_latency(self, provider_name: str, latency_ms: float) -> None:
        key = provider_name.lower()
        prev = self._ema_latency_ms.get(key)
        self._ema_latency_ms[key] = latency_ms if prev is None else (0.3 * latency_ms + 0.7 * prev)

    def get_ema_latency(self, provider_name: str) -> float | None:
        return self._ema_latency_ms.get(provider_name.lower())

    async def select_candidates(
        self,
        strategy: str | None = None,
        preferred_provider: str | None = None,
        preferred_model: str | None = None,
        require_tools: bool = False,
        require_streaming: bool = False,
        min_context_tokens: int = 0,
        allow_manual_fallback: bool = False,
    ) -> list[RouteCandidate]:
        """Return ordered list of RouteCandidates for execution/failover."""
        active_strategy = (strategy or self.settings.routing_strategy).lower()

        if preferred_provider and active_strategy == "manual" and not allow_manual_fallback:
            prov = self.registry.get(preferred_provider)
            if prov is None:
                return []
            model = preferred_model or self.default_model_for(prov.name)
            return [RouteCandidate(provider=prov, model=model)]

        # Build base ordered list from configured priority + any extra registered providers
        ordered_names: list[str] = []
        if preferred_provider and preferred_provider.lower() in self.registry.list_available():
            ordered_names.append(preferred_provider.lower())

        for name in self.settings.provider_priority:
            if name not in ordered_names and self.registry.get(name) is not None:
                ordered_names.append(name)

        for name in self.registry.list_available():
            if name not in ordered_names:
                ordered_names.append(name)

        candidates: list[RouteCandidate] = []
        for name in ordered_names:
            prov = self.registry.get(name)
            if prov is None:
                continue
            model = (
                preferred_model
                if (preferred_model and preferred_provider and name == preferred_provider.lower())
                else self.default_model_for(name)
            )
            if not await self._meets_capabilities(
                prov, model, require_tools, require_streaming, min_context_tokens
            ):
                continue
            candidates.append(RouteCandidate(provider=prov, model=model))

        if active_strategy == "cheapest":
            candidates.sort(key=lambda c: self.pricing.estimate_unit_cost_per_1k(c.model))
        elif active_strategy == "fastest":
            candidates.sort(
                key=lambda c: self._ema_latency_ms.get(c.provider.name, float("inf"))
            )

        return candidates

    async def _meets_capabilities(
        self,
        provider: BaseProvider,
        model: str,
        require_tools: bool,
        require_streaming: bool,
        min_context_tokens: int,
    ) -> bool:
        if not (require_tools or require_streaming or min_context_tokens > 0):
            return True
        models = await provider.get_models()
        matched = next((m for m in models if m.id == model), models[0] if models else None)
        if matched is None:
            return True
        caps = matched.capabilities
        if require_tools and not caps.supports_tools:
            return False
        if require_streaming and not caps.supports_streaming:
            return False
        return not (min_context_tokens > 0 and caps.max_context_tokens < min_context_tokens)


def clone_request_for_candidate(request: ProviderRequest, model: str) -> ProviderRequest:
    """Return a copy of ProviderRequest targeting the candidate's model."""
    return request.model_copy(update={"model": model})

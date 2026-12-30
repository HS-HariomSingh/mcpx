"""Usage and routing event tracker."""

from sqlalchemy.ext.asyncio import AsyncSession

from mcpx.database.repositories.usage import UsageRepository
from mcpx.providers.base import NormalizedResponse
from mcpx.usage.pricing import PricingTable


class UsageTracker:
    """Records provider usage, estimated costs, latency, and failover routing events."""

    def __init__(self, session: AsyncSession, pricing: PricingTable | None = None) -> None:
        self.repo = UsageRepository(session)
        self.pricing = pricing or PricingTable()

    async def record_success(
        self,
        user_id: str,
        response: NormalizedResponse,
        conversation_id: str | None = None,
    ) -> float:
        cost = self.pricing.estimate_cost(response.model, response.usage)
        await self.repo.record_usage(
            user_id=user_id,
            conversation_id=conversation_id,
            request_id=response.request_id,
            provider=response.provider,
            model=response.model,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            estimated_cost_usd=cost,
            latency_ms=response.latency_ms,
            status="success",
        )
        return cost

    async def record_failure(
        self,
        user_id: str,
        request_id: str,
        provider: str,
        model: str,
        latency_ms: float = 0.0,
        conversation_id: str | None = None,
    ) -> None:
        await self.repo.record_usage(
            user_id=user_id,
            conversation_id=conversation_id,
            request_id=request_id,
            provider=provider,
            model=model,
            input_tokens=0,
            output_tokens=0,
            estimated_cost_usd=0.0,
            latency_ms=latency_ms,
            status="error",
        )

    async def record_failover(
        self,
        user_id: str,
        request_id: str,
        from_provider: str,
        to_provider: str | None,
        error_category: str,
        reason: str,
        attempt_number: int,
    ) -> None:
        await self.repo.record_routing_event(
            user_id=user_id,
            request_id=request_id,
            from_provider=from_provider,
            to_provider=to_provider,
            error_category=error_category,
            reason=reason,
            attempt_number=attempt_number,
        )

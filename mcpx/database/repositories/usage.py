"""Usage, RoutingEvent, and ProviderConfig repository."""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from mcpx.database.models import ProviderConfig, ProviderUsage, RoutingEvent


class UsageRepository:
    """Data access for provider usage metrics, routing events, and user provider configs."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def record_usage(
        self,
        user_id: str,
        request_id: str,
        provider: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        estimated_cost_usd: float,
        latency_ms: float,
        status: str = "success",
        conversation_id: str | None = None,
    ) -> ProviderUsage:
        usage = ProviderUsage(
            user_id=user_id,
            conversation_id=conversation_id,
            request_id=request_id,
            provider=provider,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            estimated_cost_usd=estimated_cost_usd,
            latency_ms=latency_ms,
            status=status,
        )
        self.session.add(usage)
        await self.session.flush()
        return usage

    async def record_routing_event(
        self,
        user_id: str,
        request_id: str,
        from_provider: str,
        to_provider: str | None,
        error_category: str,
        reason: str,
        attempt_number: int = 1,
    ) -> RoutingEvent:
        event = RoutingEvent(
            user_id=user_id,
            request_id=request_id,
            from_provider=from_provider,
            to_provider=to_provider,
            error_category=error_category,
            reason=reason,
            attempt_number=attempt_number,
        )
        self.session.add(event)
        await self.session.flush()
        return event

    async def get_usage_summary(
        self,
        user_id: str,
        days: int = 30,
        provider: str | None = None,
    ) -> list[dict[str, Any]]:
        since = datetime.now(UTC) - timedelta(days=days)
        stmt = (
            select(
                ProviderUsage.provider,
                func.count(ProviderUsage.id).label("request_count"),
                func.coalesce(func.sum(ProviderUsage.input_tokens), 0).label("input_tokens"),
                func.coalesce(func.sum(ProviderUsage.output_tokens), 0).label("output_tokens"),
                func.coalesce(func.sum(ProviderUsage.estimated_cost_usd), 0.0).label(
                    "estimated_cost_usd"
                ),
                func.coalesce(func.avg(ProviderUsage.latency_ms), 0.0).label("avg_latency_ms"),
            )
            .where(ProviderUsage.user_id == user_id, ProviderUsage.created_at >= since)
            .group_by(ProviderUsage.provider)
        )
        if provider is not None:
            stmt = stmt.where(ProviderUsage.provider == provider)

        rows = (await self.session.execute(stmt)).mappings().all()
        return [dict(row) for row in rows]

    async def get_recent_routing_events(
        self,
        user_id: str,
        limit: int = 20,
    ) -> list[RoutingEvent]:
        stmt = (
            select(RoutingEvent)
            .where(RoutingEvent.user_id == user_id)
            .order_by(RoutingEvent.created_at.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def upsert_provider_config(
        self,
        user_id: str,
        provider_name: str,
        priority: int,
        enabled: bool = True,
        default_model: str | None = None,
        settings: dict[str, Any] | None = None,
    ) -> ProviderConfig:
        stmt = select(ProviderConfig).where(
            ProviderConfig.user_id == user_id,
            ProviderConfig.provider_name == provider_name,
        )
        existing = (await self.session.execute(stmt)).scalar_one_or_none()
        if existing is not None:
            existing.priority = priority
            existing.enabled = enabled
            if default_model is not None:
                existing.default_model = default_model
            if settings is not None:
                existing.settings_json = settings
            await self.session.flush()
            return existing

        cfg = ProviderConfig(
            user_id=user_id,
            provider_name=provider_name,
            priority=priority,
            enabled=enabled,
            default_model=default_model,
            settings_json=settings or {},
        )
        self.session.add(cfg)
        await self.session.flush()
        return cfg

    async def list_provider_configs(self, user_id: str) -> list[ProviderConfig]:
        stmt = (
            select(ProviderConfig)
            .where(ProviderConfig.user_id == user_id)
            .order_by(ProviderConfig.priority.asc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

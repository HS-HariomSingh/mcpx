"""User-configured local spending limit enforcement."""

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from mcpx.database.models import ProviderUsage, User


class BudgetExceededError(Exception):
    """Raised when a user's locally tracked estimated spend reaches their configured cap."""

    def __init__(self, user_id: str, spent_usd: float, limit_usd: float) -> None:
        self.user_id = user_id
        self.spent_usd = spent_usd
        self.limit_usd = limit_usd
        super().__init__(
            f"Monthly local budget cap reached (${spent_usd:.4f} / ${limit_usd:.2f} USD)."
        )


class BudgetManager:
    """Checks user monthly budget limits against locally tracked estimated usage."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_monthly_spend(self, user_id: str) -> float:
        now = datetime.now(UTC)
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        stmt = select(func.coalesce(func.sum(ProviderUsage.estimated_cost_usd), 0.0)).where(
            ProviderUsage.user_id == user_id,
            ProviderUsage.created_at >= month_start,
        )
        return float((await self.session.execute(stmt)).scalar_one() or 0.0)

    async def check_budget(self, user_id: str) -> tuple[bool, float, float | None]:
        """Return (allowed, current_month_spend_usd, monthly_budget_usd)."""
        user_stmt = select(User.monthly_budget_usd).where(User.id == user_id)
        limit = (await self.session.execute(user_stmt)).scalar_one_or_none()
        spent = await self.get_monthly_spend(user_id)
        if limit is not None and spent >= limit:
            return False, spent, float(limit)
        return True, spent, float(limit) if limit is not None else None

    async def enforce_budget(self, user_id: str) -> None:
        allowed, spent, limit = await self.check_budget(user_id)
        if not allowed and limit is not None:
            raise BudgetExceededError(user_id=user_id, spent_usd=spent, limit_usd=limit)

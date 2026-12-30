"""User repository."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mcpx.database.models import User


class UserRepository:
    """Data access for User records."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, user_id: str) -> User | None:
        stmt = select(User).where(User.id == user_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_subject(self, external_subject: str) -> User | None:
        stmt = select(User).where(User.external_subject == external_subject)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_or_create(
        self,
        external_subject: str,
        display_name: str = "Local User",
    ) -> User:
        existing = await self.get_by_subject(external_subject)
        if existing is not None:
            return existing
        user = User(external_subject=external_subject, display_name=display_name)
        self.session.add(user)
        await self.session.flush()
        return user

    async def update_budget(self, user_id: str, monthly_budget_usd: float | None) -> User | None:
        user = await self.get_by_id(user_id)
        if user is None:
            return None
        user.monthly_budget_usd = monthly_budget_usd
        await self.session.flush()
        return user

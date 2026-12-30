"""Memory repository with strict user isolation."""

from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from mcpx.database.models import Memory


class MemoryRepository:
    """User-isolated CRUD and search for long-term, episodic, and working memories."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        user_id: str,
        content: str,
        memory_type: str = "long_term",
        scope: str = "user",
        conversation_id: str | None = None,
        importance: float = 0.5,
        metadata: dict[str, Any] | None = None,
        embedding: list[float] | None = None,
    ) -> Memory:
        memory = Memory(
            user_id=user_id,
            conversation_id=conversation_id,
            memory_type=memory_type,
            scope=scope,
            content=content,
            importance=max(0.0, min(1.0, importance)),
            metadata_json=metadata or {},
            embedding=embedding,
        )
        self.session.add(memory)
        await self.session.flush()
        return memory

    async def get(self, user_id: str, memory_id: str) -> Memory | None:
        stmt = select(Memory).where(
            Memory.id == memory_id,
            Memory.user_id == user_id,
            Memory.is_deleted.is_(False),
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_for_user(
        self,
        user_id: str,
        memory_type: str | None = None,
        limit: int = 50,
    ) -> list[Memory]:
        stmt = select(Memory).where(
            Memory.user_id == user_id,
            Memory.is_deleted.is_(False),
        )
        if memory_type is not None:
            stmt = stmt.where(Memory.memory_type == memory_type)
        stmt = stmt.order_by(Memory.updated_at.desc()).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def search_keyword(
        self,
        user_id: str,
        query: str,
        memory_type: str | None = None,
        limit: int = 10,
    ) -> list[Memory]:
        pattern = f"%{query.strip()}%"
        stmt = select(Memory).where(
            Memory.user_id == user_id,
            Memory.is_deleted.is_(False),
            Memory.content.ilike(pattern),
        )
        if memory_type is not None:
            stmt = stmt.where(Memory.memory_type == memory_type)
        stmt = stmt.order_by(Memory.importance.desc(), Memory.updated_at.desc()).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def update(
        self,
        user_id: str,
        memory_id: str,
        content: str | None = None,
        importance: float | None = None,
        metadata: dict[str, Any] | None = None,
        embedding: list[float] | None = None,
    ) -> Memory | None:
        memory = await self.get(user_id, memory_id)
        if memory is None:
            return None
        if content is not None:
            memory.content = content
        if importance is not None:
            memory.importance = max(0.0, min(1.0, importance))
        if metadata is not None:
            memory.metadata_json = metadata
        if embedding is not None:
            memory.embedding = embedding
        await self.session.flush()
        return memory

    async def delete(self, user_id: str, memory_id: str, hard_delete: bool = False) -> bool:
        if hard_delete:
            stmt = delete(Memory).where(Memory.id == memory_id, Memory.user_id == user_id)
            result = await self.session.execute(stmt)
            return bool(getattr(result, "rowcount", 0))

        memory = await self.get(user_id, memory_id)
        if memory is None:
            return False
        memory.is_deleted = True
        await self.session.flush()
        return True

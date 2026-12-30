"""High-level 4-tier memory manager with strict user isolation."""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from mcpx.database.models import ActiveTask, Memory
from mcpx.database.repositories.memories import MemoryRepository
from mcpx.database.repositories.tasks import TaskRepository
from mcpx.memory.embeddings import EmbeddingProvider, LocalHashEmbeddingProvider
from mcpx.memory.retrieval import HybridRetriever, ScoredMemory


class MemoryManager:
    """Manages short-term, long-term, episodic, and working memory operations."""

    def __init__(
        self,
        session: AsyncSession,
        embedder: EmbeddingProvider | None = None,
    ) -> None:
        self.session = session
        self.embedder = embedder or LocalHashEmbeddingProvider()
        self.repo = MemoryRepository(session)
        self.task_repo = TaskRepository(session)
        self.retriever = HybridRetriever(session, embedder=self.embedder)

    async def save_memory(
        self,
        user_id: str,
        content: str,
        memory_type: str = "long_term",
        scope: str = "user",
        conversation_id: str | None = None,
        importance: float = 0.5,
        metadata: dict[str, Any] | None = None,
    ) -> Memory:
        embedding = (await self.embedder.embed([content]))[0] if content.strip() else None
        return await self.repo.create(
            user_id=user_id,
            content=content,
            memory_type=memory_type,
            scope=scope,
            conversation_id=conversation_id,
            importance=importance,
            metadata=metadata,
            embedding=embedding,
        )

    async def get_user_memories(
        self,
        user_id: str,
        memory_type: str | None = None,
        limit: int = 50,
    ) -> list[Memory]:
        return await self.repo.list_for_user(
            user_id=user_id, memory_type=memory_type, limit=limit
        )

    async def search_memories(
        self,
        user_id: str,
        query: str,
        memory_type: str | None = None,
        limit: int = 8,
    ) -> list[ScoredMemory]:
        return await self.retriever.search(
            user_id=user_id, query=query, memory_type=memory_type, limit=limit
        )

    async def update_memory(
        self,
        user_id: str,
        memory_id: str,
        content: str | None = None,
        importance: float | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Memory | None:
        embedding: list[float] | None = None
        if content is not None and content.strip():
            embedding = (await self.embedder.embed([content]))[0]
        return await self.repo.update(
            user_id=user_id,
            memory_id=memory_id,
            content=content,
            importance=importance,
            metadata=metadata,
            embedding=embedding,
        )

    async def delete_memory(
        self,
        user_id: str,
        memory_id: str,
        hard_delete: bool = False,
    ) -> bool:
        return await self.repo.delete(
            user_id=user_id, memory_id=memory_id, hard_delete=hard_delete
        )

    async def get_active_task(
        self, user_id: str, conversation_id: str | None = None
    ) -> ActiveTask | None:
        return await self.task_repo.get_active_task(
            user_id=user_id, conversation_id=conversation_id
        )

    async def update_active_task(
        self,
        user_id: str,
        task_id: str | None = None,
        conversation_id: str | None = None,
        title: str | None = None,
        status: str | None = None,
        objective: str | None = None,
        intermediate_results: dict[str, Any] | None = None,
    ) -> ActiveTask:
        return await self.task_repo.create_or_update(
            user_id=user_id,
            task_id=task_id,
            conversation_id=conversation_id,
            title=title,
            status=status,
            objective=objective,
            intermediate_results=intermediate_results,
        )

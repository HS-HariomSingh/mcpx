"""Hybrid memory retrieval (semantic similarity, keyword overlap, importance, recency)."""

import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from mcpx.database.models import Memory
from mcpx.database.repositories.memories import MemoryRepository
from mcpx.memory.embeddings import EmbeddingProvider, cosine_similarity


@dataclass
class ScoredMemory:
    """A memory record paired with its hybrid retrieval score."""

    memory: Memory
    score: float


def _tokenize(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


class HybridRetriever:
    """Retrieves relevant long-term and episodic memories using hybrid scoring."""

    def __init__(
        self,
        session: AsyncSession,
        embedder: EmbeddingProvider | None = None,
    ) -> None:
        self.repo = MemoryRepository(session)
        self.embedder = embedder

    async def search(
        self,
        user_id: str,
        query: str,
        memory_type: str | None = None,
        limit: int = 8,
    ) -> list[ScoredMemory]:
        candidates = await self.repo.list_for_user(
            user_id=user_id,
            memory_type=memory_type,
            limit=200,
        )
        if not candidates:
            return []

        query_vec: list[float] | None = None
        if self.embedder is not None and query.strip():
            query_vec = (await self.embedder.embed([query]))[0]

        query_tokens = _tokenize(query)
        now = datetime.now(UTC)
        scored: list[ScoredMemory] = []

        for mem in candidates:
            # 1. Semantic or keyword relevance
            sem_score = 0.0
            if query_vec is not None and mem.embedding:
                sem_score = max(0.0, cosine_similarity(query_vec, mem.embedding))
            elif query_tokens:
                mem_tokens = _tokenize(mem.content)
                if mem_tokens:
                    overlap = len(query_tokens & mem_tokens)
                    sem_score = overlap / max(1, len(query_tokens))

            # 2. Recency decay (half-life ~14 days)
            updated = mem.updated_at
            if updated.tzinfo is None:
                updated = updated.replace(tzinfo=UTC)
            age_days = max(0.0, (now - updated).total_seconds() / 86400.0)
            recency_score = math.exp(-age_days / 14.0)

            # 3. Combined weighted score
            total = (0.60 * sem_score) + (0.25 * mem.importance) + (0.15 * recency_score)
            scored.append(ScoredMemory(memory=mem, score=total))

        scored.sort(key=lambda s: s.score, reverse=True)
        return scored[:limit]

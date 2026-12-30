"""Provider-independent context package builder with token budgeting."""

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from mcpx.database.repositories.conversations import ConversationRepository
from mcpx.memory.manager import MemoryManager
from mcpx.providers.base import CanonicalMessage, ToolCall


def estimate_tokens(text: str) -> int:
    """Fast heuristic token estimator (~4 chars per token)."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


class ContextPackage(BaseModel):
    """Provider-independent canonical context assembled from all 4 memory tiers."""

    user_id: str
    conversation_id: str
    system_prompt: str | None = None
    messages: list[CanonicalMessage] = Field(default_factory=list)
    retrieved_memory_ids: list[str] = Field(default_factory=list)
    summary_used: bool = False
    active_task_id: str | None = None
    estimated_input_tokens: int = 0


class ContextBuilder:
    """Assembles bounded, provider-independent ContextPackages from canonical storage."""

    def __init__(
        self,
        session: AsyncSession,
        memory_manager: MemoryManager | None = None,
    ) -> None:
        self.session = session
        self.conv_repo = ConversationRepository(session)
        self.memory_manager = memory_manager or MemoryManager(session)

    async def build(
        self,
        user_id: str,
        conversation_id: str,
        query: str,
        base_system_prompt: str | None = None,
        max_input_tokens: int = 24_000,
        recent_limit: int = 30,
        memory_limit: int = 6,
    ) -> ContextPackage:
        system_sections: list[str] = []
        if base_system_prompt:
            system_sections.append(base_system_prompt.strip())

        # 1. Working Memory (Active Task)
        active_task = await self.memory_manager.get_active_task(
            user_id=user_id, conversation_id=conversation_id
        )
        active_task_id: str | None = None
        if active_task is not None:
            active_task_id = active_task.id
            system_sections.append(
                f"[Active Task: {active_task.title} ({active_task.status})]\n"
                f"Objective: {active_task.objective}"
            )

        # 2. Long-Term & Episodic Memories (Hybrid Search)
        scored_memories = await self.memory_manager.search_memories(
            user_id=user_id, query=query, limit=memory_limit
        )
        memory_ids: list[str] = []
        if scored_memories:
            mem_lines = ["[Relevant Persistent Memory]"]
            mem_budget = int(max_input_tokens * 0.15)
            used_mem_tokens = 0
            for item in scored_memories:
                line = f"- ({item.memory.memory_type}) {item.memory.content}"
                tok = estimate_tokens(line)
                if used_mem_tokens + tok > mem_budget:
                    break
                mem_lines.append(line)
                memory_ids.append(item.memory.id)
                used_mem_tokens += tok
            if len(mem_lines) > 1:
                system_sections.append("\n".join(mem_lines))

        # 3. Conversation Summary (Episodic)
        summary = await self.conv_repo.get_latest_summary(user_id, conversation_id)
        summary_used = False
        if summary is not None and summary.summary_text.strip():
            summary_used = True
            system_sections.append(f"[Earlier Conversation Summary]\n{summary.summary_text}")

        merged_system = "\n\n".join(system_sections) if system_sections else None
        system_tokens = estimate_tokens(merged_system or "")

        # 4. Short-Term Memory (Recent canonical messages, fitted to remaining budget)
        remaining_budget = max(512, max_input_tokens - system_tokens)
        recent_rows = await self.conv_repo.get_recent_messages(
            user_id=user_id, conversation_id=conversation_id, limit=recent_limit
        )

        selected_msgs: list[CanonicalMessage] = []
        msg_tokens_used = 0
        for row in reversed(recent_rows):
            t_calls = (
                [ToolCall(**tc) for tc in row.tool_calls_json] if row.tool_calls_json else None
            )
            msg = CanonicalMessage(
                role=row.role,  # type: ignore[arg-type]
                content=row.content,
                tool_calls=t_calls,
                tool_call_id=row.tool_call_id,
            )
            tok = estimate_tokens(row.content) + 8
            if selected_msgs and msg_tokens_used + tok > remaining_budget:
                break
            selected_msgs.append(msg)
            msg_tokens_used += tok

        selected_msgs.reverse()

        return ContextPackage(
            user_id=user_id,
            conversation_id=conversation_id,
            system_prompt=merged_system,
            messages=selected_msgs,
            retrieved_memory_ids=memory_ids,
            summary_used=summary_used,
            active_task_id=active_task_id,
            estimated_input_tokens=system_tokens + msg_tokens_used,
        )

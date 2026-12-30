"""MCP resource endpoints for authorized user profile, conversations, and memories."""

import json

from mcp.server.mcpserver import MCPServer

from mcpx.database.repositories.conversations import ConversationRepository
from mcpx.mcp.context import MCPServiceContext
from mcpx.memory.manager import MemoryManager


def register_resources(mcp: MCPServer, ctx: MCPServiceContext) -> None:
    """Register read-only MCP resources scoped to the authenticated user."""

    @mcp.resource("mcpx://user/profile")
    async def user_profile_resource() -> str:
        """Authenticated user's profile, routing strategy, and budget cap (no secrets)."""
        async with ctx.db.session() as session:
            user = await ctx.resolve_user(session)
            return json.dumps(
                {
                    "user_id": user.id,
                    "display_name": user.display_name,
                    "monthly_budget_usd": user.monthly_budget_usd,
                    "routing_strategy": ctx.settings.routing_strategy,
                    "configured_providers": ctx.registry.list_available(),
                },
                indent=2,
            )

    @mcp.resource("mcpx://conversations/{conversation_id}")
    async def conversation_resource(conversation_id: str) -> str:
        """Canonical conversation metadata and latest summary."""
        async with ctx.db.session() as session:
            user = await ctx.resolve_user(session)
            repo = ConversationRepository(session)
            conv = await repo.get_conversation(user.id, conversation_id)
            if conv is None:
                return json.dumps({"found": False, "conversation_id": conversation_id})
            summary = await repo.get_latest_summary(user.id, conv.id)
            return json.dumps(
                {
                    "found": True,
                    "conversation_id": conv.id,
                    "title": conv.title,
                    "active_provider": conv.active_provider,
                    "active_model": conv.active_model,
                    "summary": summary.summary_text if summary else None,
                },
                indent=2,
            )

    @mcp.resource("mcpx://memories/{memory_type}")
    async def memories_by_type_resource(memory_type: str) -> str:
        """User memories filtered by type (long_term, episodic, working)."""
        async with ctx.db.session() as session:
            user = await ctx.resolve_user(session)
            mm = MemoryManager(session)
            memories = await mm.get_user_memories(user.id, memory_type=memory_type, limit=50)
            return json.dumps(
                {
                    "memory_type": memory_type,
                    "memories": [
                        {
                            "memory_id": m.id,
                            "content": m.content,
                            "importance": m.importance,
                        }
                        for m in memories
                    ],
                },
                indent=2,
            )

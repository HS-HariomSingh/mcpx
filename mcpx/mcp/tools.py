"""MCP tool registrations delegating cleanly to mcpX backend services."""

from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from mcpx.config.logging import redact_secrets
from mcpx.config.secrets import get_request_api_keys
from mcpx.database.repositories.conversations import ConversationRepository
from mcpx.database.repositories.usage import UsageRepository
from mcpx.gateway.request_manager import RequestManager
from mcpx.gateway.router import ProviderRouter
from mcpx.mcp.context import MCPServiceContext
from mcpx.memory.context_builder import ContextBuilder
from mcpx.memory.manager import MemoryManager


def register_tools(mcp: MCPServer, ctx: MCPServiceContext) -> None:
    """Register all 20 mcpX MCP tools on the MCPServer instance."""

    # =========================================================================
    # A. Conversation Tools (5)
    # =========================================================================

    @mcp.tool()
    async def get_conversation(
        conversation_id: str = Field(..., min_length=1),
        include_summary: bool = True,
    ) -> dict[str, Any]:
        """Retrieve canonical conversation metadata and optional rolling summary."""
        async with ctx.db.session() as session:
            user = await ctx.resolve_user(session)
            repo = ConversationRepository(session)
            conv = await repo.get_conversation(user.id, conversation_id)
            if conv is None:
                return {"found": False, "conversation_id": conversation_id}
            summary_text: str | None = None
            if include_summary:
                summary = await repo.get_latest_summary(user.id, conv.id)
                summary_text = summary.summary_text if summary else None
            return {
                "found": True,
                "conversation_id": conv.id,
                "title": conv.title,
                "active_provider": conv.active_provider,
                "active_model": conv.active_model,
                "summary": summary_text,
                "updated_at": conv.updated_at.isoformat(),
            }

    @mcp.tool()
    async def get_recent_messages(
        conversation_id: str = Field(..., min_length=1),
        limit: int = Field(default=20, ge=1, le=100),
    ) -> dict[str, Any]:
        """Retrieve recent ordered messages from a canonical conversation."""
        async with ctx.db.session() as session:
            user = await ctx.resolve_user(session)
            repo = ConversationRepository(session)
            conv = await repo.get_conversation(user.id, conversation_id)
            if conv is None:
                return {"found": False, "conversation_id": conversation_id, "messages": []}
            msgs = await repo.get_recent_messages(user.id, conversation_id, limit=limit)
            return {
                "found": True,
                "conversation_id": conversation_id,
                "messages": [
                    {
                        "id": m.id,
                        "sequence_num": m.sequence_num,
                        "role": m.role,
                        "content": m.content,
                        "provider": m.provider,
                        "model": m.model,
                        "tool_calls": m.tool_calls_json,
                        "created_at": m.created_at.isoformat(),
                    }
                    for m in msgs
                ],
            }

    @mcp.tool()
    async def search_conversation(
        query: str = Field(..., min_length=1),
        conversation_id: str | None = None,
        limit: int = Field(default=10, ge=1, le=50),
    ) -> dict[str, Any]:
        """Search historical messages across the user's conversations."""
        async with ctx.db.session() as session:
            user = await ctx.resolve_user(session)
            repo = ConversationRepository(session)
            matches = await repo.search_messages(
                user.id, query=query, conversation_id=conversation_id, limit=limit
            )
            return {
                "query": query,
                "count": len(matches),
                "matches": [
                    {
                        "message_id": m.id,
                        "conversation_id": m.conversation_id,
                        "sequence_num": m.sequence_num,
                        "role": m.role,
                        "content": m.content,
                        "created_at": m.created_at.isoformat(),
                    }
                    for m in matches
                ],
            }

    @mcp.tool()
    async def save_message(
        conversation_id: str = Field(..., min_length=1),
        role: Literal["system", "user", "assistant", "tool"] = "user",
        content: str = Field(..., min_length=1),
    ) -> dict[str, Any]:
        """Save a message into a canonical mcpX conversation."""
        async with ctx.db.session() as session:
            user = await ctx.resolve_user(session)
            repo = ConversationRepository(session)
            msg = await repo.add_message(
                user_id=user.id,
                conversation_id=conversation_id,
                role=role,
                content=content,
            )
            return {
                "message_id": msg.id,
                "conversation_id": msg.conversation_id,
                "sequence_num": msg.sequence_num,
                "role": msg.role,
            }

    @mcp.tool()
    async def get_session_context(
        conversation_id: str = Field(..., min_length=1),
        query: str | None = None,
        max_input_tokens: int = Field(default=16000, ge=512, le=128000),
    ) -> dict[str, Any]:
        """Build a provider-independent context package for the conversation."""
        async with ctx.db.session() as session:
            user = await ctx.resolve_user(session)
            builder = ContextBuilder(session)
            pkg = await builder.build(
                user_id=user.id,
                conversation_id=conversation_id,
                query=query or "",
                max_input_tokens=max_input_tokens,
            )
            return pkg.model_dump()

    # =========================================================================
    # B. Memory Tools (6)
    # =========================================================================

    @mcp.tool()
    async def search_memory(
        query: str = Field(..., min_length=1),
        memory_type: Literal["long_term", "episodic", "working"] | None = None,
        limit: int = Field(default=10, ge=1, le=50),
    ) -> dict[str, Any]:
        """Hybrid semantic and keyword search across the user's persistent memories."""
        async with ctx.db.session() as session:
            user = await ctx.resolve_user(session)
            mm = MemoryManager(session)
            scored = await mm.search_memories(
                user.id, query=query, memory_type=memory_type, limit=limit
            )
            return {
                "query": query,
                "results": [
                    {
                        "memory_id": s.memory.id,
                        "memory_type": s.memory.memory_type,
                        "content": s.memory.content,
                        "importance": s.memory.importance,
                        "score": round(s.score, 4),
                    }
                    for s in scored
                ],
            }

    @mcp.tool()
    async def get_user_memory(
        memory_type: Literal["long_term", "episodic", "working"] | None = None,
        limit: int = Field(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        """List stored memories for the authenticated user."""
        async with ctx.db.session() as session:
            user = await ctx.resolve_user(session)
            mm = MemoryManager(session)
            memories = await mm.get_user_memories(user.id, memory_type=memory_type, limit=limit)
            return {
                "count": len(memories),
                "memories": [
                    {
                        "memory_id": m.id,
                        "memory_type": m.memory_type,
                        "scope": m.scope,
                        "content": m.content,
                        "importance": m.importance,
                        "updated_at": m.updated_at.isoformat(),
                    }
                    for m in memories
                ],
            }

    @mcp.tool()
    async def save_conversation_memory(
        content: str = Field(..., min_length=1),
        memory_type: Literal["long_term", "episodic", "working"] = "long_term",
        conversation_id: str | None = None,
        importance: float = Field(default=0.5, ge=0.0, le=1.0),
    ) -> dict[str, Any]:
        """Save a persistent memory for the authenticated user."""
        async with ctx.db.session() as session:
            user = await ctx.resolve_user(session)
            mm = MemoryManager(session)
            mem = await mm.save_memory(
                user_id=user.id,
                content=content,
                memory_type=memory_type,
                conversation_id=conversation_id,
                importance=importance,
            )
            return {
                "memory_id": mem.id,
                "memory_type": mem.memory_type,
                "importance": mem.importance,
            }

    @mcp.tool()
    async def update_memory(
        memory_id: str = Field(..., min_length=1),
        content: str | None = None,
        importance: float | None = Field(default=None, ge=0.0, le=1.0),
    ) -> dict[str, Any]:
        """Update an existing memory owned by the authenticated user."""
        async with ctx.db.session() as session:
            user = await ctx.resolve_user(session)
            mm = MemoryManager(session)
            updated = await mm.update_memory(
                user_id=user.id, memory_id=memory_id, content=content, importance=importance
            )
            if updated is None:
                return {"updated": False, "memory_id": memory_id}
            return {
                "updated": True,
                "memory_id": updated.id,
                "content": updated.content,
                "importance": updated.importance,
            }

    @mcp.tool()
    async def delete_memory(
        memory_id: str = Field(..., min_length=1),
        hard_delete: bool = False,
    ) -> dict[str, Any]:
        """Soft-delete or permanently purge a user memory."""
        async with ctx.db.session() as session:
            user = await ctx.resolve_user(session)
            mm = MemoryManager(session)
            deleted = await mm.delete_memory(user.id, memory_id=memory_id, hard_delete=hard_delete)
            return {"deleted": deleted, "memory_id": memory_id, "hard_delete": hard_delete}

    @mcp.tool()
    async def retrieve_relevant_memory(
        query: str = Field(..., min_length=1),
        limit: int = Field(default=6, ge=1, le=20),
    ) -> dict[str, Any]:
        """Retrieve top relevant memories formatted for prompt context injection."""
        async with ctx.db.session() as session:
            user = await ctx.resolve_user(session)
            mm = MemoryManager(session)
            scored = await mm.search_memories(user.id, query=query, limit=limit)
            formatted = "\n".join(
                f"- ({s.memory.memory_type}) {s.memory.content}" for s in scored
            )
            return {
                "count": len(scored),
                "formatted_context": formatted,
                "memory_ids": [s.memory.id for s in scored],
            }

    # =========================================================================
    # C. Provider Tools (4)
    # =========================================================================

    @mcp.tool()
    async def get_provider_status() -> dict[str, Any]:
        """Return configured providers and circuit breaker states (never exposes API keys)."""
        available = ctx.registry.list_available()
        return {
            "configured_providers": available,
            "priority_order": ctx.settings.provider_priority,
            "circuits": {
                name: ctx.circuit_breakers.status_snapshot(name) for name in available
            },
        }

    @mcp.tool()
    async def get_available_models(provider: str | None = None) -> dict[str, Any]:
        """List available models and capability flags for configured providers."""
        targets = (
            [provider.lower()] if provider else ctx.registry.list_available()
        )
        models_out: list[dict[str, Any]] = []
        for name in targets:
            prov = ctx.registry.get(name)
            if prov is None:
                continue
            for m in await prov.get_models():
                models_out.append(m.model_dump())
        return {"models": models_out}

    @mcp.tool()
    async def get_usage_stats(
        days: int = Field(default=30, ge=1, le=365),
        provider: str | None = None,
    ) -> dict[str, Any]:
        """Return locally tracked token usage, latency, and estimated costs."""
        async with ctx.db.session() as session:
            user = await ctx.resolve_user(session)
            repo = UsageRepository(session)
            rows = await repo.get_usage_summary(user.id, days=days, provider=provider)
            return {
                "days": days,
                "note": "Values reflect locally tracked usage and configurable cost estimates.",
                "providers": rows,
            }

    @mcp.tool()
    async def request_provider_switch(
        conversation_id: str = Field(..., min_length=1),
        provider: str = Field(..., min_length=1),
        model: str | None = None,
    ) -> dict[str, Any]:
        """Switch a conversation's preferred provider/model while preserving canonical context."""
        prov_name = provider.lower().strip()
        if ctx.registry.get(prov_name) is None:
            return {
                "switched": False,
                "reason": f"Provider {prov_name!r} is not configured.",
            }
        async with ctx.db.session() as session:
            user = await ctx.resolve_user(session)
            repo = ConversationRepository(session)
            updated = await repo.update_active_provider(
                user.id, conversation_id, provider=prov_name, model=model
            )
            if updated is None:
                return {"switched": False, "reason": "Conversation not found."}
            return {
                "switched": True,
                "conversation_id": updated.id,
                "active_provider": updated.active_provider,
                "active_model": updated.active_model,
            }

    # =========================================================================
    # D. Gateway Tools (3)
    # =========================================================================

    @mcp.tool()
    async def ask_mcpx(
        prompt: str = Field(..., min_length=1),
        conversation_id: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        strategy: Literal["priority", "cheapest", "fastest", "manual", "capability"] | None = None,
        system_prompt: str | None = None,
        api_key: str | None = None,
        provider_api_keys: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Route a prompt through mcpX's gateway with universal memory and automatic failover.

        Optionally pass a per-request OpenAI (ChatGPT API) or other provider ``api_key``
        (or ``provider_api_keys`` mapping) without persisting credentials.
        """
        try:
            overrides = get_request_api_keys()
            if provider_api_keys:
                for k, v in provider_api_keys.items():
                    if v and v.strip():
                        overrides[k.lower().strip()] = v.strip()
            if api_key and api_key.strip():
                target_prov = (provider or "openai").lower().strip()
                overrides[target_prov] = api_key.strip()

            router = ctx.router
            if overrides:
                scoped_reg = ctx.registry.with_overrides(ctx.settings, overrides)
                router = ProviderRouter(scoped_reg, ctx.settings, pricing=ctx.router.pricing)

            async with ctx.db.session() as session:
                user = await ctx.resolve_user(session)
                manager = RequestManager(
                    session=session,
                    router=router,
                    failover=ctx.make_failover(),
                    settings=ctx.settings,
                )
                resp = await manager.process_chat(
                    user_id=user.id,
                    prompt=prompt,
                    conversation_id=conversation_id,
                    provider=provider,
                    model=model,
                    strategy=strategy,
                    system_prompt=system_prompt,
                )
                return resp.model_dump()
        except Exception as exc:
            return {"error": redact_secrets(str(exc))}

    @mcp.tool()
    async def get_routing_status() -> dict[str, Any]:
        """Return active routing strategy, priority order, and recent failover events."""
        async with ctx.db.session() as session:
            user = await ctx.resolve_user(session)
            events = await UsageRepository(session).get_recent_routing_events(user.id, limit=20)
            return {
                "routing_strategy": ctx.settings.routing_strategy,
                "provider_priority": ctx.settings.provider_priority,
                "recent_failovers": [
                    {
                        "request_id": e.request_id,
                        "from_provider": e.from_provider,
                        "to_provider": e.to_provider,
                        "error_category": e.error_category,
                        "attempt_number": e.attempt_number,
                        "created_at": e.created_at.isoformat(),
                    }
                    for e in events
                ],
            }

    @mcp.tool()
    async def get_provider_health(provider: str | None = None) -> dict[str, Any]:
        """Run health checks and report EMA latency for configured providers."""
        targets = [provider.lower()] if provider else ctx.registry.list_available()
        results: list[dict[str, Any]] = []
        for name in targets:
            prov = ctx.registry.get(name)
            if prov is None:
                continue
            res = await prov.health_check()
            data = res.model_dump()
            data["ema_latency_ms"] = ctx.router.get_ema_latency(name)
            data["circuit"] = ctx.circuit_breakers.status_snapshot(name)
            results.append(data)
        return {"health": results}

    # =========================================================================
    # E. Task (Working Memory) Tools (2)
    # =========================================================================

    @mcp.tool()
    async def get_active_task(conversation_id: str | None = None) -> dict[str, Any]:
        """Retrieve the user's active working task."""
        async with ctx.db.session() as session:
            user = await ctx.resolve_user(session)
            mm = MemoryManager(session)
            task = await mm.get_active_task(user.id, conversation_id=conversation_id)
            if task is None:
                return {"found": False}
            return {
                "found": True,
                "task_id": task.id,
                "conversation_id": task.conversation_id,
                "title": task.title,
                "status": task.status,
                "objective": task.objective,
                "intermediate_results": task.intermediate_results_json,
                "updated_at": task.updated_at.isoformat(),
            }

    @mcp.tool()
    async def update_active_task(
        task_id: str | None = None,
        conversation_id: str | None = None,
        title: str | None = None,
        status: Literal["pending", "in_progress", "blocked", "completed"] | None = None,
        objective: str | None = None,
        intermediate_results: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create or update the user's active working task."""
        async with ctx.db.session() as session:
            user = await ctx.resolve_user(session)
            mm = MemoryManager(session)
            task = await mm.update_active_task(
                user_id=user.id,
                task_id=task_id,
                conversation_id=conversation_id,
                title=title,
                status=status,
                objective=objective,
                intermediate_results=intermediate_results,
            )
            return {
                "task_id": task.id,
                "title": task.title,
                "status": task.status,
                "objective": task.objective,
                "updated_at": task.updated_at.isoformat(),
            }

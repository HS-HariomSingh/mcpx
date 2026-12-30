"""Gateway request lifecycle orchestrator."""

from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from mcpx.config.settings import Settings
from mcpx.database.repositories.conversations import ConversationRepository
from mcpx.gateway.failover import CircuitBreakerRegistry, FailoverEngine
from mcpx.gateway.response_normalizer import GatewayResponse, to_gateway_response
from mcpx.gateway.router import ProviderRouter, clone_request_for_candidate
from mcpx.memory.context_builder import ContextBuilder
from mcpx.memory.manager import MemoryManager
from mcpx.memory.summarizer import ConversationSummarizer
from mcpx.providers.base import (
    CanonicalMessage,
    NormalizedStreamChunk,
    ProviderRequest,
    TokenUsage,
    ToolDefinition,
)
from mcpx.usage.budget import BudgetManager
from mcpx.usage.tracker import UsageTracker


class RequestManager:
    """Orchestrates canonical conversation persistence, routing, failover, and usage tracking."""

    def __init__(
        self,
        session: AsyncSession,
        router: ProviderRouter,
        failover: FailoverEngine,
        settings: Settings,
    ) -> None:
        self.session = session
        self.router = router
        self.failover = failover
        self.settings = settings
        self.conv_repo = ConversationRepository(session)
        self.budget = BudgetManager(session)
        self.usage_tracker = UsageTracker(session, pricing=router.pricing)
        self.memory_manager = MemoryManager(session)
        self.context_builder = ContextBuilder(session, memory_manager=self.memory_manager)
        self.summarizer = ConversationSummarizer(session)

    async def process_chat(
        self,
        user_id: str,
        prompt: str,
        conversation_id: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        strategy: str | None = None,
        system_prompt: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        tools: list[ToolDefinition] | None = None,
        request_id: str | None = None,
        context_messages: list[CanonicalMessage] | None = None,
    ) -> GatewayResponse:
        req_id = request_id or str(uuid4())

        # 1. Enforce user budget cap
        await self.budget.enforce_budget(user_id)

        # 2. Resolve or create canonical conversation
        if conversation_id is not None:
            conv = await self.conv_repo.get_conversation(user_id, conversation_id)
            if conv is None:
                raise ValueError(f"Conversation {conversation_id!r} not found for user.")
        else:
            conv = await self.conv_repo.create_conversation(
                user_id=user_id,
                title=prompt[:80] if prompt else "New Conversation",
                active_provider=provider,
                active_model=model,
            )

        # 3. Idempotency check: return existing assistant message if request_id already completed
        existing = await self.conv_repo.get_by_request_id(
            user_id=user_id,
            conversation_id=conv.id,
            request_id=req_id,
            role="assistant",
        )
        if existing is not None:
            return GatewayResponse(
                request_id=req_id,
                conversation_id=conv.id,
                provider=existing.provider or "unknown",
                model=existing.model or "unknown",
                content=existing.content,
                usage=TokenUsage(
                    input_tokens=existing.input_tokens,
                    output_tokens=existing.output_tokens,
                    total_tokens=existing.input_tokens + existing.output_tokens,
                ),
                deduplicated=True,
            )

        # 4. Save incoming user message to canonical store
        await self.conv_repo.add_message(
            user_id=user_id,
            conversation_id=conv.id,
            role="user",
            content=prompt,
        )

        # 5. Build provider-independent ContextPackage from Universal Memory Engine
        resolved_system_prompt = system_prompt
        if context_messages is not None:
            canonical_msgs = context_messages
        else:
            ctx_pkg = await self.context_builder.build(
                user_id=user_id,
                conversation_id=conv.id,
                query=prompt,
                base_system_prompt=system_prompt,
            )
            canonical_msgs = ctx_pkg.messages
            resolved_system_prompt = ctx_pkg.system_prompt

        # 6. Select provider candidates
        preferred_provider = provider or conv.active_provider
        preferred_model = model or conv.active_model
        candidates = await self.router.select_candidates(
            strategy=strategy,
            preferred_provider=preferred_provider,
            preferred_model=preferred_model,
            require_tools=bool(tools),
            allow_manual_fallback=False,
        )

        # 7. Execute via FailoverEngine
        prov_req = ProviderRequest(
            request_id=req_id,
            model=candidates[0].model if candidates else (model or ""),
            messages=canonical_msgs,
            system_prompt=resolved_system_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            tools=tools,
            timeout_seconds=self.settings.request_timeout_seconds,
        )
        result = await self.failover.execute(prov_req, candidates)
        resp = result.response

        # 8. Persist assistant response, routing events, and usage
        tool_calls_payload: list[dict[str, Any]] | None = (
            [tc.model_dump() for tc in resp.tool_calls] if resp.tool_calls else None
        )
        await self.conv_repo.add_message(
            user_id=user_id,
            conversation_id=conv.id,
            role="assistant",
            content=resp.content,
            tool_calls=tool_calls_payload,
            provider=resp.provider,
            model=resp.model,
            request_id=req_id,
            input_tokens=resp.usage.input_tokens,
            output_tokens=resp.usage.output_tokens,
        )
        await self.conv_repo.update_active_provider(user_id, conv.id, resp.provider, resp.model)

        self.router.record_latency(resp.provider, resp.latency_ms)
        cost = await self.usage_tracker.record_success(
            user_id=user_id, response=resp, conversation_id=conv.id
        )

        for ev in result.routing_events:
            await self.usage_tracker.record_failover(
                user_id=user_id,
                request_id=req_id,
                from_provider=ev.from_provider,
                to_provider=ev.to_provider,
                error_category=ev.error_category.value,
                reason=ev.reason,
                attempt_number=ev.attempt_number,
            )

        # 9. Non-destructive rolling summarization check
        await self.summarizer.summarize_if_needed(
            user_id=user_id,
            conversation_id=conv.id,
            provider_name=resp.provider,
        )

        return to_gateway_response(
            resp,
            conversation_id=conv.id,
            estimated_cost_usd=cost,
            failover_occurred=result.failover_occurred,
            attempts=result.attempts,
        )

    async def stream_chat(
        self,
        user_id: str,
        prompt: str,
        conversation_id: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        strategy: str | None = None,
        system_prompt: str | None = None,
        request_id: str | None = None,
    ) -> AsyncIterator[NormalizedStreamChunk]:
        """Stream a response from the top eligible provider without mid-stream replay."""
        req_id = request_id or str(uuid4())
        await self.budget.enforce_budget(user_id)

        if conversation_id is not None:
            conv = await self.conv_repo.get_conversation(user_id, conversation_id)
            if conv is None:
                raise ValueError(f"Conversation {conversation_id!r} not found for user.")
        else:
            conv = await self.conv_repo.create_conversation(
                user_id=user_id, title=prompt[:80] if prompt else "New Conversation"
            )

        await self.conv_repo.add_message(
            user_id=user_id, conversation_id=conv.id, role="user", content=prompt
        )
        recent = await self.conv_repo.get_recent_messages(user_id, conv.id, limit=20)
        canonical_msgs = [
            CanonicalMessage(role=m.role, content=m.content)  # type: ignore[arg-type]
            for m in recent
        ]

        candidates = await self.router.select_candidates(
            strategy=strategy,
            preferred_provider=provider or conv.active_provider,
            preferred_model=model or conv.active_model,
            require_streaming=True,
        )
        eligible = [
            c for c in candidates if self.failover.circuit_breakers.is_available(c.provider.name)
        ] or candidates
        if not eligible:
            raise RuntimeError("No eligible streaming providers configured.")

        target = eligible[0]
        prov_req = clone_request_for_candidate(
            ProviderRequest(
                request_id=req_id,
                model=target.model,
                messages=canonical_msgs,
                system_prompt=system_prompt,
                stream=True,
                timeout_seconds=self.settings.request_timeout_seconds,
            ),
            target.model,
        )

        collected_text: list[str] = []
        final_usage = TokenUsage()
        async for chunk in target.provider.stream(prov_req):
            if chunk.delta_text:
                collected_text.append(chunk.delta_text)
            if chunk.usage is not None:
                final_usage = chunk.usage
            yield chunk

        await self.conv_repo.add_message(
            user_id=user_id,
            conversation_id=conv.id,
            role="assistant",
            content="".join(collected_text),
            provider=target.provider.name,
            model=target.model,
            request_id=req_id,
            input_tokens=final_usage.input_tokens,
            output_tokens=final_usage.output_tokens,
        )


def build_circuit_breakers(settings: Settings) -> CircuitBreakerRegistry:
    return CircuitBreakerRegistry(
        failure_threshold=settings.circuit_breaker_threshold,
        default_cooldown_seconds=float(settings.circuit_breaker_cooldown_seconds),
    )

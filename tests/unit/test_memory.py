"""Unit & integration tests for Universal Memory Engine and cross-provider continuity."""

from typing import Any

from mcpx.config.settings import Settings
from mcpx.database.connection import DatabaseManager
from mcpx.database.repositories.conversations import ConversationRepository
from mcpx.database.repositories.users import UserRepository
from mcpx.gateway.failover import CircuitBreakerRegistry, FailoverEngine
from mcpx.gateway.request_manager import RequestManager
from mcpx.gateway.router import ProviderRouter
from mcpx.memory.context_builder import ContextBuilder
from mcpx.memory.manager import MemoryManager
from mcpx.memory.summarizer import ConversationSummarizer
from mcpx.providers.base import (
    BaseProvider,
    ClassifiedError,
    ErrorCategory,
    ModelInfo,
    NormalizedResponse,
    NormalizedStreamChunk,
    ProviderCapabilities,
    ProviderHealthResult,
    ProviderRequest,
    TokenUsage,
)
from mcpx.providers.registry import ProviderRegistry


class RecordingProvider(BaseProvider):
    """Fake provider that records every ProviderRequest it receives."""

    def __init__(self, name: str, model_id: str) -> None:
        self.name = name
        self.model_id = model_id
        self.received_requests: list[ProviderRequest] = []

    async def generate(self, request: ProviderRequest) -> NormalizedResponse:
        self.received_requests.append(request)
        return NormalizedResponse(
            request_id=request.request_id,
            provider=self.name,
            model=request.model,
            content=f"Reply from {self.name}",
            usage=TokenUsage(input_tokens=20, output_tokens=10, total_tokens=30),
            latency_ms=25.0,
        )

    async def stream(self, request: ProviderRequest):  # type: ignore[override]
        yield NormalizedStreamChunk(
            request_id=request.request_id,
            provider=self.name,
            model=request.model,
            delta_text="ok",
            is_final=True,
        )

    async def get_models(self) -> list[ModelInfo]:
        return [
            ModelInfo(
                id=self.model_id,
                provider=self.name,
                capabilities=ProviderCapabilities(max_context_tokens=128_000),
            )
        ]

    async def health_check(self) -> ProviderHealthResult:
        return ProviderHealthResult(provider=self.name, healthy=True)

    def format_messages(self, request: ProviderRequest) -> Any:
        return request.messages

    def normalize_response(
        self, raw_response: Any, request: ProviderRequest, latency_ms: float
    ) -> NormalizedResponse:
        return raw_response

    def classify_error(self, exc: Exception) -> ClassifiedError:
        return ClassifiedError(category=ErrorCategory.UNKNOWN, provider=self.name, message=str(exc))


async def test_memory_manager_hybrid_search_and_crud(db_manager: DatabaseManager) -> None:
    async with db_manager.session() as session:
        user = await UserRepository(session).get_or_create("mem_user")
        mm = MemoryManager(session)

        m1 = await mm.save_memory(
            user.id, "User prefers FastAPI with async SQLAlchemy.", importance=0.9
        )
        await mm.save_memory(user.id, "User likes dark roast coffee.", importance=0.4)

        results = await mm.search_memories(user.id, "SQLAlchemy async framework", limit=2)
        assert len(results) == 2
        assert results[0].memory.id == m1.id

        updated = await mm.update_memory(user.id, m1.id, content="User prefers FastAPI 0.115+")
        assert updated is not None and "0.115+" in updated.content

        assert await mm.delete_memory(user.id, m1.id, hard_delete=True) is True
        remaining = await mm.get_user_memories(user.id)
        assert len(remaining) == 1


async def test_non_destructive_summarization_and_context_budget(
    db_manager: DatabaseManager,
) -> None:
    async with db_manager.session() as session:
        user = await UserRepository(session).get_or_create("sum_user")
        convs = ConversationRepository(session)
        conv = await convs.create_conversation(user.id, title="Long chat")

        for i in range(12):
            role = "user" if i % 2 == 0 else "assistant"
            await convs.add_message(user.id, conv.id, role=role, content=f"Turn {i} message")

        summarizer = ConversationSummarizer(session, message_threshold=10)
        summary = await summarizer.summarize_if_needed(user.id, conv.id)
        assert summary is not None
        assert summary.covered_until_seq == 6

        # Original messages must NEVER be deleted
        all_msgs = await convs.get_recent_messages(user.id, conv.id, limit=50)
        assert len(all_msgs) == 12

        builder = ContextBuilder(session)
        pkg = await builder.build(user.id, conv.id, query="Turn 11", max_input_tokens=4000)
        assert pkg.summary_used is True
        assert pkg.system_prompt is not None and "Earlier Conversation Summary" in pkg.system_prompt
        assert len(pkg.messages) > 0


async def test_cross_provider_session_continuity(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    openai_rec = RecordingProvider("openai", "gpt-4o-mini")
    anthropic_rec = RecordingProvider("anthropic", "claude-3-5-sonnet-latest")
    gemini_rec = RecordingProvider("gemini", "gemini-2.5-flash")

    registry = ProviderRegistry()
    registry.register_instance(openai_rec)
    registry.register_instance(anthropic_rec)
    registry.register_instance(gemini_rec)

    router = ProviderRouter(registry, test_settings)
    failover = FailoverEngine(CircuitBreakerRegistry())

    async with db_manager.session() as session:
        user = await UserRepository(session).get_or_create("cont_user")
        mm = MemoryManager(session)
        await mm.save_memory(user.id, "Always answer in concise bullet points.", importance=0.95)
        await mm.update_active_task(
            user.id, title="Migrate API", objective="Port gateway endpoints cleanly"
        )

        mgr = RequestManager(session, router, failover, test_settings)

        # Turn 1 on OpenAI
        r1 = await mgr.process_chat(
            user.id,
            "My favorite language is Rust.",
            provider="openai",
            strategy="manual",
        )
        assert r1.provider == "openai"

        # Turn 2 switches to Anthropic on the SAME canonical conversation
        r2 = await mgr.process_chat(
            user.id,
            "What is my favorite language?",
            conversation_id=r1.conversation_id,
            provider="anthropic",
            strategy="manual",
        )
        assert r2.provider == "anthropic"
        anth_req = anthropic_rec.received_requests[0]
        assert any("Rust" in m.content for m in anth_req.messages)
        assert anth_req.system_prompt is not None
        assert "concise bullet points" in anth_req.system_prompt
        assert "Migrate API" in anth_req.system_prompt

        # Turn 3 switches to Gemini on the SAME canonical conversation
        r3 = await mgr.process_chat(
            user.id,
            "Summarize our progress.",
            conversation_id=r1.conversation_id,
            provider="gemini",
            strategy="manual",
        )
        assert r3.provider == "gemini"
        gem_req = gemini_rec.received_requests[0]
        assert len(gem_req.messages) == 5  # u1, a1(openai), u2, a2(anthropic), u3

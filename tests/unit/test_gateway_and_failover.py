"""Unit & integration tests for Gateway, Router, FailoverEngine, CircuitBreaker, and Budget."""

from typing import Any

import pytest

from mcpx.config.settings import Settings
from mcpx.database.connection import DatabaseManager
from mcpx.database.repositories.conversations import ConversationRepository
from mcpx.database.repositories.usage import UsageRepository
from mcpx.database.repositories.users import UserRepository
from mcpx.gateway.failover import CircuitBreakerRegistry, CircuitState, FailoverEngine
from mcpx.gateway.request_manager import RequestManager
from mcpx.gateway.router import ProviderRouter
from mcpx.providers.base import (
    BaseProvider,
    ClassifiedError,
    ErrorCategory,
    ModelInfo,
    NormalizedResponse,
    NormalizedStreamChunk,
    ProviderCapabilities,
    ProviderError,
    ProviderHealthResult,
    ProviderRequest,
    TokenUsage,
)
from mcpx.providers.registry import ProviderRegistry
from mcpx.usage.budget import BudgetExceededError


class FakeProvider(BaseProvider):
    """Configurable fake provider for deterministic failover & routing tests."""

    def __init__(
        self,
        name: str,
        model_id: str,
        reply: str = "ok",
        error_to_raise: ClassifiedError | None = None,
        latency_ms: float = 50.0,
    ) -> None:
        self.name = name
        self.model_id = model_id
        self.reply = reply
        self.error_to_raise = error_to_raise
        self.latency_ms = latency_ms
        self.calls = 0

    async def generate(self, request: ProviderRequest) -> NormalizedResponse:
        self.calls += 1
        if self.error_to_raise is not None:
            raise ProviderError(self.error_to_raise)
        return NormalizedResponse(
            request_id=request.request_id,
            provider=self.name,
            model=request.model,
            content=self.reply,
            usage=TokenUsage(input_tokens=100, output_tokens=50, total_tokens=150),
            latency_ms=self.latency_ms,
        )

    async def stream(self, request: ProviderRequest):  # type: ignore[override]
        yield NormalizedStreamChunk(
            request_id=request.request_id,
            provider=self.name,
            model=request.model,
            delta_text=self.reply,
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


async def _no_sleep(_seconds: float) -> None:
    return None


async def test_openai_to_claude_to_gemini_failover_and_persistence(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    openai_fake = FakeProvider(
        "openai",
        "gpt-4o-mini",
        error_to_raise=ClassifiedError(
            category=ErrorCategory.QUOTA_EXHAUSTED,
            provider="openai",
            message="insufficient_quota",
            should_failover=True,
            trip_circuit_immediately=True,
        ),
    )
    anthropic_fake = FakeProvider(
        "anthropic",
        "claude-3-5-sonnet-latest",
        error_to_raise=ClassifiedError(
            category=ErrorCategory.PROVIDER_UNAVAILABLE,
            provider="anthropic",
            message="529 overloaded",
            is_retryable=True,
            should_failover=True,
        ),
    )
    gemini_fake = FakeProvider("gemini", "gemini-2.5-flash", reply="Recovered via Gemini!")

    registry = ProviderRegistry()
    registry.register_instance(openai_fake)
    registry.register_instance(anthropic_fake)
    registry.register_instance(gemini_fake)

    cb = CircuitBreakerRegistry(failure_threshold=3, default_cooldown_seconds=60.0)
    router = ProviderRouter(registry, test_settings)
    failover = FailoverEngine(cb, max_retries=1, sleep_fn=_no_sleep)

    async with db_manager.session() as session:
        user = await UserRepository(session).get_or_create("u1")
        mgr = RequestManager(session, router, failover, test_settings)
        resp = await mgr.process_chat(user.id, "Hello gateway", request_id="req-failover-1")

        assert resp.provider == "gemini"
        assert resp.content == "Recovered via Gemini!"
        assert resp.failover_occurred is True
        assert openai_fake.calls == 1  # Quota exhausted -> immediate failover, no retry
        assert anthropic_fake.calls == 2  # 1 initial + 1 retry
        assert gemini_fake.calls == 1
        assert cb.get_state("openai") == CircuitState.OPEN

        # Verify canonical conversation has no duplicate messages
        convs = ConversationRepository(session)
        msgs = await convs.get_recent_messages(user.id, resp.conversation_id)
        assert [m.role for m in msgs] == ["user", "assistant"]
        assert msgs[1].provider == "gemini"

        # Verify routing_events & usage recorded
        usage_repo = UsageRepository(session)
        events = await usage_repo.get_recent_routing_events(user.id)
        assert len(events) == 2
        assert events[1].from_provider == "openai"
        assert events[1].to_provider == "anthropic"
        assert events[0].from_provider == "anthropic"
        assert events[0].to_provider == "gemini"

        # Idempotency check: re-sending same request_id returns cached response without calling LLMs
        dup = await mgr.process_chat(
            user.id,
            "Hello gateway",
            conversation_id=resp.conversation_id,
            request_id="req-failover-1",
        )
        assert dup.deduplicated is True
        assert dup.content == "Recovered via Gemini!"
        assert gemini_fake.calls == 1


async def test_non_recoverable_error_does_not_failover(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    openai_fake = FakeProvider(
        "openai",
        "gpt-4o-mini",
        error_to_raise=ClassifiedError(
            category=ErrorCategory.INVALID_REQUEST,
            provider="openai",
            message="bad parameter",
            is_retryable=False,
            should_failover=False,
        ),
    )
    gemini_fake = FakeProvider("gemini", "gemini-2.5-flash", reply="Should not be called")

    registry = ProviderRegistry()
    registry.register_instance(openai_fake)
    registry.register_instance(gemini_fake)

    cb = CircuitBreakerRegistry()
    router = ProviderRouter(registry, test_settings)
    failover = FailoverEngine(cb, max_retries=2, sleep_fn=_no_sleep)

    async with db_manager.session() as session:
        user = await UserRepository(session).get_or_create("u1")
        mgr = RequestManager(session, router, failover, test_settings)
        with pytest.raises(ProviderError) as exc_info:
            await mgr.process_chat(user.id, "Bad request")
        assert exc_info.value.classified.category == ErrorCategory.INVALID_REQUEST
        assert openai_fake.calls == 1
        assert gemini_fake.calls == 0


async def test_cheapest_and_fastest_routing_and_budget(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    openai_fake = FakeProvider("openai", "gpt-4o", reply="from-gpt4o", latency_ms=200.0)
    gemini_fake = FakeProvider("gemini", "gemini-2.5-flash", reply="from-flash", latency_ms=40.0)

    registry = ProviderRegistry()
    registry.register_instance(openai_fake)
    registry.register_instance(gemini_fake)

    cfg = test_settings.model_copy(
        update={
            "openai_default_model": "gpt-4o",
            "gemini_default_model": "gemini-2.5-flash",
        }
    )
    router = ProviderRouter(registry, cfg)
    cheapest = await router.select_candidates(strategy="cheapest")
    assert cheapest[0].provider.name == "gemini"

    router.record_latency("openai", 300.0)
    router.record_latency("gemini", 45.0)
    fastest = await router.select_candidates(strategy="fastest")
    assert fastest[0].provider.name == "gemini"

    # Budget enforcement
    cb = CircuitBreakerRegistry()
    failover = FailoverEngine(cb, sleep_fn=_no_sleep)
    async with db_manager.session() as session:
        users = UserRepository(session)
        user = await users.get_or_create("budget_user")
        await users.update_budget(user.id, monthly_budget_usd=0.00001)
        await UsageRepository(session).record_usage(
            user_id=user.id,
            request_id="r0",
            provider="openai",
            model="gpt-4o",
            input_tokens=100,
            output_tokens=100,
            estimated_cost_usd=0.01,
            latency_ms=100.0,
        )
        mgr = RequestManager(session, router, failover, cfg)
        with pytest.raises(BudgetExceededError):
            await mgr.process_chat(user.id, "Blocked by budget")

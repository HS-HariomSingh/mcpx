"""Unit tests for SQLAlchemy models and user-isolated repositories."""

from mcpx.database.connection import DatabaseManager
from mcpx.database.repositories.conversations import ConversationRepository
from mcpx.database.repositories.memories import MemoryRepository
from mcpx.database.repositories.tasks import TaskRepository
from mcpx.database.repositories.usage import UsageRepository
from mcpx.database.repositories.users import UserRepository


async def test_user_isolation_and_conversation_idempotency(db_manager: DatabaseManager) -> None:
    async with db_manager.session() as session:
        users = UserRepository(session)
        alice = await users.get_or_create("alice_sub", "Alice")
        bob = await users.get_or_create("bob_sub", "Bob")

        convs = ConversationRepository(session)
        alice_conv = await convs.create_conversation(alice.id, title="Alice Chat")

        # Bob cannot access Alice's conversation
        assert await convs.get_conversation(bob.id, alice_conv.id) is None

        # Adding message with same request_id is idempotent (no duplicate)
        m1 = await convs.add_message(
            alice.id,
            alice_conv.id,
            role="assistant",
            content="Hello Alice",
            provider="openai",
            model="gpt-4o-mini",
            request_id="req-123",
        )
        m2 = await convs.add_message(
            alice.id,
            alice_conv.id,
            role="assistant",
            content="Hello Alice duplicate",
            provider="anthropic",
            model="claude-3-5-sonnet-latest",
            request_id="req-123",
        )
        assert m1.id == m2.id
        assert m2.content == "Hello Alice"


async def test_memory_crud_and_isolation(db_manager: DatabaseManager) -> None:
    async with db_manager.session() as session:
        users = UserRepository(session)
        alice = await users.get_or_create("alice_sub")
        bob = await users.get_or_create("bob_sub")

        mem_repo = MemoryRepository(session)
        mem = await mem_repo.create(alice.id, "Prefers concise Python code.", importance=0.9)

        # Bob cannot read, update, or delete Alice's memory
        assert await mem_repo.get(bob.id, mem.id) is None
        assert await mem_repo.update(bob.id, mem.id, content="hacked") is None
        assert await mem_repo.delete(bob.id, mem.id) is False

        # Alice can search and soft-delete
        found = await mem_repo.search_keyword(alice.id, "Python")
        assert len(found) == 1
        assert await mem_repo.delete(alice.id, mem.id) is True
        assert await mem_repo.get(alice.id, mem.id) is None


async def test_task_and_usage_repositories(db_manager: DatabaseManager) -> None:
    async with db_manager.session() as session:
        user = await UserRepository(session).get_or_create("u1")
        tasks = TaskRepository(session)
        task = await tasks.create_or_update(
            user.id, title="Build Phase 1", objective="Verify DB layer"
        )
        assert task.status == "in_progress"

        usage = UsageRepository(session)
        await usage.record_usage(
            user_id=user.id,
            request_id="req-1",
            provider="openai",
            model="gpt-4o-mini",
            input_tokens=100,
            output_tokens=50,
            estimated_cost_usd=0.001,
            latency_ms=120.5,
        )
        summary = await usage.get_usage_summary(user.id, days=7)
        assert len(summary) == 1
        assert summary[0]["provider"] == "openai"
        assert summary[0]["input_tokens"] == 100

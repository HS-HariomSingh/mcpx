"""Shared backend service container for MCP tools and resources."""

from sqlalchemy.ext.asyncio import AsyncSession

from mcpx.config.settings import Settings, get_settings
from mcpx.database.connection import DatabaseManager, get_db_manager
from mcpx.database.models import User
from mcpx.database.repositories.users import UserRepository
from mcpx.gateway.failover import CircuitBreakerRegistry, FailoverEngine
from mcpx.gateway.request_manager import build_circuit_breakers
from mcpx.gateway.router import ProviderRouter
from mcpx.mcp.auth import get_current_user_subject
from mcpx.providers.registry import ProviderRegistry, create_default_registry


class MCPServiceContext:
    """Holds initialized backend services used by MCP tools and resources."""

    def __init__(
        self,
        settings: Settings | None = None,
        db: DatabaseManager | None = None,
        registry: ProviderRegistry | None = None,
        circuit_breakers: CircuitBreakerRegistry | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._db = db
        if registry is None:
            registry = create_default_registry()
            registry.initialize_from_settings(self.settings)
        self.registry = registry
        self.circuit_breakers = circuit_breakers or build_circuit_breakers(self.settings)
        self.router = ProviderRouter(self.registry, self.settings)

    @property
    def db(self) -> DatabaseManager:
        if self._db is None:
            self._db = get_db_manager(self.settings)
        return self._db

    def make_failover(self) -> FailoverEngine:
        return FailoverEngine(
            circuit_breakers=self.circuit_breakers,
            max_retries=self.settings.max_retries,
        )

    async def resolve_user(self, session: AsyncSession) -> User:
        subject = get_current_user_subject(self.settings.default_user_subject)
        return await UserRepository(session).get_or_create(subject)

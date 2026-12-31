"""FastAPI application entrypoint and health checks."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel

from mcpx import __version__
from mcpx.config.logging import configure_logging
from mcpx.config.secrets import SecretStore, get_request_api_keys
from mcpx.config.settings import Settings, get_settings
from mcpx.database.connection import get_db_manager
from mcpx.database.repositories.users import UserRepository
from mcpx.gateway.failover import AllProvidersFailedError, FailoverEngine
from mcpx.gateway.request_manager import RequestManager, build_circuit_breakers
from mcpx.gateway.response_normalizer import GatewayResponse
from mcpx.gateway.router import ProviderRouter
from mcpx.mcp.auth import BearerAuthMiddleware
from mcpx.mcp.context import MCPServiceContext
from mcpx.mcp.oauth import create_oauth_router
from mcpx.mcp.server import create_mcp_server
from mcpx.providers.base import ProviderError
from mcpx.providers.registry import create_default_registry
from mcpx.usage.budget import BudgetExceededError


class ChatRequest(BaseModel):
    prompt: str
    conversation_id: str | None = None
    provider: str | None = None
    model: str | None = None
    strategy: str | None = None
    system_prompt: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    request_id: str | None = None
    api_key: str | None = None
    provider_api_keys: dict[str, str] | None = None


def _ensure_gateway_state(app: FastAPI, cfg: Settings) -> None:
    """Ensure registry, circuit breakers, and router exist (for serverless cold starts)."""
    if not hasattr(app.state, "registry"):
        registry = create_default_registry()
        registry.initialize_from_settings(cfg)
        app.state.registry = registry
    if not hasattr(app.state, "circuit_breakers"):
        app.state.circuit_breakers = build_circuit_breakers(cfg)
    if not hasattr(app.state, "router"):
        app.state.router = ProviderRouter(app.state.registry, cfg)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Initialize database, provider registry, and circuit breakers on startup."""
    settings: Settings = getattr(app.state, "settings", None) or get_settings()
    configure_logging(settings.log_level)
    settings.ensure_data_dir()

    db = get_db_manager(settings)
    await db.create_tables()

    async with db.session() as session:
        user_repo = UserRepository(session)
        await user_repo.get_or_create(settings.default_user_subject, display_name="Local User")

    app.state.settings = settings
    app.state.db = db
    _ensure_gateway_state(app, settings)
    mcp_server = getattr(app.state, "mcp_server", None)
    try:
        if mcp_server is not None:
            async with mcp_server.session_manager.run():
                yield
        else:
            yield
    finally:
        await db.close()


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application."""
    cfg = settings or get_settings()
    configure_logging(cfg.log_level)

    app = FastAPI(
        title="mcpX",
        description="Universal LLM Gateway & Persistent MCP Memory Server",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.settings = cfg
    app.add_middleware(BearerAuthMiddleware, settings=cfg)
    app.include_router(create_oauth_router(cfg))

    # Mount stateless Streamable HTTP MCP server at /mcp (for serverless & remote clients)
    mcp_ctx = MCPServiceContext(settings=cfg)
    mcp_server, _ = create_mcp_server(mcp_ctx)
    mcp_http_app = mcp_server.streamable_http_app(
        streamable_http_path="/",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    app.state.mcp_server = mcp_server
    app.mount("/mcp", mcp_http_app)

    @app.get("/health", tags=["system"])
    async def health() -> dict[str, object]:
        db = get_db_manager(cfg)
        db_ok = await db.health_check()
        secrets = SecretStore()
        configured_providers = [
            name for name in cfg.provider_priority if secrets.has_api_key(name)
        ]
        return {
            "status": "ok" if db_ok else "degraded",
            "version": __version__,
            "database": "connected" if db_ok else "unavailable",
            "configured_providers": configured_providers,
            "routing_strategy": cfg.routing_strategy,
        }

    @app.get("/v1/providers", tags=["gateway"])
    async def list_providers() -> dict[str, object]:
        _ensure_gateway_state(app, cfg)
        cb = app.state.circuit_breakers
        reg = app.state.registry
        return {
            "routing_strategy": cfg.routing_strategy,
            "providers": [
                {"name": name, "circuit": cb.status_snapshot(name)}
                for name in reg.list_available()
            ],
        }

    @app.post("/v1/chat", response_model=GatewayResponse, tags=["gateway"])
    async def chat(body: ChatRequest) -> GatewayResponse:
        _ensure_gateway_state(app, cfg)
        db = get_db_manager(cfg)
        failover = FailoverEngine(
            circuit_breakers=app.state.circuit_breakers,
            max_retries=cfg.max_retries,
        )
        overrides = get_request_api_keys()
        if body.provider_api_keys:
            for k, v in body.provider_api_keys.items():
                if v and v.strip():
                    overrides[k.lower().strip()] = v.strip()
        if body.api_key and body.api_key.strip():
            target_prov = (body.provider or "openai").lower().strip()
            overrides[target_prov] = body.api_key.strip()

        router = app.state.router
        if overrides:
            scoped_reg = app.state.registry.with_overrides(cfg, overrides)
            router = ProviderRouter(scoped_reg, cfg, pricing=app.state.router.pricing)

        try:
            async with db.session() as session:
                user = await UserRepository(session).get_or_create(cfg.default_user_subject)
                manager = RequestManager(
                    session=session,
                    router=router,
                    failover=failover,
                    settings=cfg,
                )
                return await manager.process_chat(
                    user_id=user.id,
                    prompt=body.prompt,
                    conversation_id=body.conversation_id,
                    provider=body.provider,
                    model=body.model,
                    strategy=body.strategy,
                    system_prompt=body.system_prompt,
                    temperature=body.temperature,
                    max_tokens=body.max_tokens,
                    request_id=body.request_id,
                )
        except BudgetExceededError as exc:
            raise HTTPException(status_code=402, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ProviderError, AllProvidersFailedError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    return app


app = create_app()

"""Tests for mcpX MCP server: tool discovery, execution, auth, and user isolation."""

import json
from typing import Any

from fastapi.testclient import TestClient

from mcpx.config.settings import Settings
from mcpx.database.connection import DatabaseManager, reset_db_manager
from mcpx.main import create_app
from mcpx.mcp.auth import set_current_user_subject
from mcpx.mcp.context import MCPServiceContext
from mcpx.mcp.server import create_mcp_server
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


class FakeMCPProvider(BaseProvider):
    def __init__(self, name: str = "openai", model: str = "gpt-4o-mini") -> None:
        self.name = name
        self.model = model

    async def generate(self, request: ProviderRequest) -> NormalizedResponse:
        return NormalizedResponse(
            request_id=request.request_id,
            provider=self.name,
            model=request.model,
            content="MCP Gateway Reply",
            usage=TokenUsage(input_tokens=15, output_tokens=10, total_tokens=25),
            latency_ms=30.0,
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
                id=self.model,
                provider=self.name,
                capabilities=ProviderCapabilities(),
            )
        ]

    async def health_check(self) -> ProviderHealthResult:
        return ProviderHealthResult(provider=self.name, healthy=True, latency_ms=12.0)

    def format_messages(self, request: ProviderRequest) -> Any:
        return request.messages

    def normalize_response(
        self, raw_response: Any, request: ProviderRequest, latency_ms: float
    ) -> NormalizedResponse:
        return raw_response

    def classify_error(self, exc: Exception) -> ClassifiedError:
        return ClassifiedError(category=ErrorCategory.UNKNOWN, provider=self.name, message=str(exc))


async def test_mcp_tool_and_resource_discovery(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    registry = ProviderRegistry()
    registry.register_instance(FakeMCPProvider("openai", "gpt-4o-mini"))
    ctx = MCPServiceContext(settings=test_settings, db=db_manager, registry=registry)
    mcp, _ = create_mcp_server(ctx)

    tools = await mcp.list_tools()
    tool_names = {t.name for t in tools}
    expected = {
        "get_conversation",
        "get_recent_messages",
        "search_conversation",
        "save_message",
        "get_session_context",
        "search_memory",
        "get_user_memory",
        "save_conversation_memory",
        "update_memory",
        "delete_memory",
        "retrieve_relevant_memory",
        "get_provider_status",
        "get_available_models",
        "get_usage_stats",
        "request_provider_switch",
        "ask_mcpx",
        "get_routing_status",
        "get_provider_health",
        "get_active_task",
        "update_active_task",
    }
    assert expected.issubset(tool_names)
    assert len(tool_names) == 20

    resources = await mcp.list_resources()
    templates = await mcp.list_resource_templates()
    uris = {str(r.uri) for r in resources} | {str(t.uri_template) for t in templates}
    assert "mcpx://user/profile" in uris
    assert "mcpx://conversations/{conversation_id}" in uris
    assert "mcpx://memories/{memory_type}" in uris


async def test_mcp_memory_gateway_and_user_isolation(
    db_manager: DatabaseManager, test_settings: Settings
) -> None:
    registry = ProviderRegistry()
    registry.register_instance(FakeMCPProvider("openai", "gpt-4o-mini"))
    ctx = MCPServiceContext(settings=test_settings, db=db_manager, registry=registry)
    mcp, _ = create_mcp_server(ctx)

    # Alice saves a memory and asks mcpX
    set_current_user_subject("alice")
    try:
        mem_res = await mcp.call_tool(
            "save_conversation_memory",
            {"content": "Alice's secret project is Project Apollo.", "importance": 0.9},
        )
        assert mem_res is not None

        ask_res = await mcp.call_tool("ask_mcpx", {"prompt": "Hello via MCP"})
        # Extract JSON text from MCP tool response
        raw_text = ask_res[0].text if isinstance(ask_res, list) else ask_res.content[0].text
        payload = json.loads(raw_text)
        assert payload["content"] == "MCP Gateway Reply"
        assert payload["provider"] == "openai"

        # Bob cannot see Alice's memory
        set_current_user_subject("bob")
        bob_mems = await mcp.call_tool("get_user_memory", {})
        bob_text = bob_mems[0].text if isinstance(bob_mems, list) else bob_mems.content[0].text
        assert json.loads(bob_text)["count"] == 0
    finally:
        set_current_user_subject(None)


def test_remote_bearer_auth_middleware(tmp_path) -> None:
    reset_db_manager()
    cfg = Settings(
        environment="test",
        data_dir=tmp_path,
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'auth.db').as_posix()}",
        api_token="super-secret-token",
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        # /health remains accessible
        assert client.get("/health").status_code == 200
        # /v1/providers and /mcp require Bearer token
        assert client.get("/v1/providers").status_code == 401
        assert client.post("/mcp", json={}).status_code == 401
        # Valid Bearer token succeeds on /v1/providers
        ok = client.get(
            "/v1/providers",
            headers={"Authorization": "Bearer super-secret-token"},
        )
        assert ok.status_code == 200
    reset_db_manager()

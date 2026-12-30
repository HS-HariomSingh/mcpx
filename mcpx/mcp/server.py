"""MCP Server entrypoint supporting stdio and Streamable HTTP transports."""

import asyncio

from mcp.server.mcpserver import MCPServer

from mcpx.config.logging import configure_logging
from mcpx.mcp.context import MCPServiceContext
from mcpx.mcp.resources import register_resources
from mcpx.mcp.tools import register_tools


def create_mcp_server(ctx: MCPServiceContext | None = None) -> tuple[MCPServer, MCPServiceContext]:
    """Create and configure the mcpX MCPServer with all tools and resources."""
    service_ctx = ctx or MCPServiceContext()
    mcp = MCPServer("mcpX")
    register_tools(mcp, service_ctx)
    register_resources(mcp, service_ctx)
    return mcp, service_ctx


async def _init_and_run_stdio() -> None:
    mcp, ctx = create_mcp_server()
    configure_logging(ctx.settings.log_level)
    ctx.settings.ensure_data_dir()
    await ctx.db.create_tables()
    try:
        await mcp.run_stdio_async()
    finally:
        await ctx.db.close()


def run_stdio() -> None:
    """Run mcpX MCP server over local stdio transport."""
    asyncio.run(_init_and_run_stdio())


if __name__ == "__main__":
    run_stdio()

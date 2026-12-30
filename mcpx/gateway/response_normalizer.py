"""Canonical gateway response DTOs and normalization helpers."""

from pydantic import BaseModel, Field

from mcpx.providers.base import NormalizedResponse, TokenUsage, ToolCall


class GatewayResponse(BaseModel):
    """Response returned by mcpX's gateway including routing & cost metadata."""

    request_id: str
    conversation_id: str
    provider: str
    model: str
    content: str
    tool_calls: list[ToolCall] = Field(default_factory=list)
    finish_reason: str = "stop"
    usage: TokenUsage = Field(default_factory=TokenUsage)
    estimated_cost_usd: float = 0.0
    latency_ms: float = 0.0
    failover_occurred: bool = False
    attempts: int = 1
    deduplicated: bool = False


def to_gateway_response(
    normalized: NormalizedResponse,
    conversation_id: str,
    estimated_cost_usd: float = 0.0,
    failover_occurred: bool = False,
    attempts: int = 1,
    deduplicated: bool = False,
) -> GatewayResponse:
    """Convert a provider NormalizedResponse into a GatewayResponse."""
    return GatewayResponse(
        request_id=normalized.request_id,
        conversation_id=conversation_id,
        provider=normalized.provider,
        model=normalized.model,
        content=normalized.content,
        tool_calls=normalized.tool_calls,
        finish_reason=normalized.finish_reason,
        usage=normalized.usage,
        estimated_cost_usd=estimated_cost_usd,
        latency_ms=normalized.latency_ms,
        failover_occurred=failover_occurred,
        attempts=attempts,
        deduplicated=deduplicated,
    )

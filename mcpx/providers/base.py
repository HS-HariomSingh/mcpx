"""Common provider interface, canonical DTOs, and error classification."""

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from enum import StrEnum
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field


class ErrorCategory(StrEnum):
    """Canonical provider error categories for deterministic failover decisions."""

    AUTH_FAILURE = "auth_failure"
    QUOTA_EXHAUSTED = "quota_exhausted"
    RATE_LIMITED = "rate_limited"
    SERVER_ERROR = "server_error"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    TIMEOUT = "timeout"
    NETWORK_ERROR = "network_error"
    INVALID_REQUEST = "invalid_request"
    CONTEXT_EXCEEDED = "context_exceeded"
    UNSUPPORTED_MODEL = "unsupported_model"
    UNKNOWN = "unknown"


class ClassifiedError(BaseModel):
    """Structured classification of a provider exception."""

    category: ErrorCategory
    provider: str
    message: str
    status_code: int | None = None
    retry_after_seconds: float | None = None
    is_retryable: bool = False
    should_failover: bool = False
    trip_circuit_immediately: bool = False


class ProviderError(Exception):
    """Exception raised by provider adapters wrapping a ClassifiedError."""

    def __init__(self, classified: ClassifiedError) -> None:
        self.classified = classified
        super().__init__(f"[{classified.provider}:{classified.category}] {classified.message}")


class ToolCall(BaseModel):
    """Canonical representation of a model tool call."""

    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class ToolDefinition(BaseModel):
    """Canonical tool/function schema passed to providers."""

    name: str
    description: str = ""
    parameters: dict[str, Any] = Field(default_factory=dict)


class CanonicalMessage(BaseModel):
    """Provider-independent message format."""

    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    tool_calls: list[ToolCall] | None = None
    tool_call_id: str | None = None
    name: str | None = None


class TokenUsage(BaseModel):
    """Normalized token usage metrics."""

    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    cached_tokens: int = 0


class ProviderCapabilities(BaseModel):
    """Explicit capability flags per model/provider."""

    supports_streaming: bool = True
    supports_tools: bool = True
    supports_system_message: bool = True
    supports_vision: bool = False
    supports_json_mode: bool = True
    max_context_tokens: int = 128_000
    requires_max_tokens: bool = False


class ModelInfo(BaseModel):
    """Metadata and capabilities for a provider model."""

    id: str
    provider: str
    display_name: str | None = None
    capabilities: ProviderCapabilities = Field(default_factory=ProviderCapabilities)


class ProviderHealthResult(BaseModel):
    """Result of a lightweight provider health/connectivity check."""

    provider: str
    healthy: bool
    latency_ms: float = 0.0
    error_category: ErrorCategory | None = None
    detail: str | None = None


class ProviderRequest(BaseModel):
    """Canonical request sent to a provider adapter."""

    request_id: str = Field(default_factory=lambda: str(uuid4()))
    model: str
    messages: list[CanonicalMessage]
    system_prompt: str | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, gt=0)
    tools: list[ToolDefinition] | None = None
    stream: bool = False
    timeout_seconds: float = Field(default=60.0, gt=0.0)
    metadata: dict[str, Any] = Field(default_factory=dict)


class NormalizedResponse(BaseModel):
    """Canonical non-streaming response returned by all provider adapters."""

    request_id: str
    provider: str
    model: str
    content: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    finish_reason: Literal[
        "stop", "length", "tool_calls", "content_filter", "error", "unknown"
    ] = "stop"
    usage: TokenUsage = Field(default_factory=TokenUsage)
    latency_ms: float = 0.0
    raw_provider_id: str | None = None


class NormalizedStreamChunk(BaseModel):
    """Canonical streaming delta chunk."""

    request_id: str
    provider: str
    model: str
    delta_text: str = ""
    finish_reason: str | None = None
    usage: TokenUsage | None = None
    is_final: bool = False


class BaseProvider(ABC):
    """Abstract base class all LLM provider adapters must implement."""

    name: str

    @abstractmethod
    async def generate(self, request: ProviderRequest) -> NormalizedResponse:
        """Execute a non-streaming completion request."""

    @abstractmethod
    def stream(self, request: ProviderRequest) -> AsyncIterator[NormalizedStreamChunk]:
        """Execute a streaming completion request."""

    @abstractmethod
    async def get_models(self) -> list[ModelInfo]:
        """Return known/available models and their capabilities."""

    @abstractmethod
    async def health_check(self) -> ProviderHealthResult:
        """Lightweight connectivity & credential check."""

    @abstractmethod
    def format_messages(self, request: ProviderRequest) -> Any:
        """Convert canonical messages/system prompt into provider-native payload."""

    @abstractmethod
    def normalize_response(
        self, raw_response: Any, request: ProviderRequest, latency_ms: float
    ) -> NormalizedResponse:
        """Convert provider-native response into NormalizedResponse."""

    @abstractmethod
    def classify_error(self, exc: Exception) -> ClassifiedError:
        """Map provider SDK/HTTP exception into canonical ClassifiedError."""

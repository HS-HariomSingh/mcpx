# mcpX Provider Interface & Adapter Design

## 1. Design Goals

1. **Zero Gateway Coupling**: `mcpx/gateway/` interacts exclusively with `BaseProvider` and canonical DTOs. No OpenAI, Anthropic, or Gemini types leak outside `mcpx/providers/`.
2. **Explicit Capability Modeling**: Providers differ (e.g., system prompt handling, tool-calling formats, streaming usage reporting, JSON mode). Capabilities are declared explicitly via `ProviderCapabilities` rather than assumed identical.
3. **Gateway-Owned Retries**: All official SDKs have built-in retry defaults (`max_retries=2`). mcpX configures SDK clients with `max_retries=0` so the **Failover Engine** has deterministic control over retries, backoff, circuit breakers, and cross-provider fallback.
4. **Strict Error Classification**: Every provider exception is mapped into a canonical `ErrorCategory` with an explicit `is_retryable` and `should_failover` policy.

---

## 2. Canonical Data Transfer Objects (DTOs)

### `CanonicalMessage`
- `role`: `Literal["system", "user", "assistant", "tool"]`
- `content`: `str | list[ContentPart]` (text, structured blocks)
- `tool_calls`: `list[ToolCall] | None` (`id`, `name`, `arguments: dict`)
- `tool_call_id`: `str | None` (for `role="tool"`)
- `name`: `str | None`

### `ProviderRequest`
- `request_id`: `str` (UUID for tracing & idempotency)
- `model`: `str` (canonical or provider-specific model ID)
- `messages`: `list[CanonicalMessage]`
- `system_prompt`: `str | None`
- `temperature`: `float | None`
- `max_tokens`: `int | None`
- `tools`: `list[ToolDefinition] | None`
- `stream`: `bool = False`
- `timeout_seconds`: `float = 60.0`
- `metadata`: `dict[str, Any]`

### `NormalizedResponse`
- `request_id`: `str`
- `provider`: `str` (`"openai" | "anthropic" | "gemini" | ...`)
- `model`: `str` (actual model used)
- `content`: `str`
- `tool_calls`: `list[ToolCall]`
- `finish_reason`: `Literal["stop", "length", "tool_calls", "content_filter", "error", "unknown"]`
- `usage`: `TokenUsage` (`input_tokens`, `output_tokens`, `total_tokens`, `cached_tokens`)
- `latency_ms`: `float`
- `raw_provider_id`: `str | None` (provider response ID for debugging)

### `NormalizedStreamChunk`
- `request_id`: `str`
- `provider`: `str`
- `model`: `str`
- `delta_text`: `str`
- `delta_tool_calls`: `list[ToolCallDelta]`
- `finish_reason`: `str | None`
- `usage`: `TokenUsage | None` (populated on final chunk where supported)
- `is_final`: `bool = False`

### `ProviderCapabilities`
- `supports_streaming`: `bool`
- `supports_tools`: `bool`
- `supports_system_message`: `bool`
- `supports_vision`: `bool`
- `supports_json_mode`: `bool`
- `max_context_tokens`: `int` (per-model lookup)
- `requires_max_tokens`: `bool` (e.g., `True` for Anthropic)

---

## 3. Common Provider Interface (`BaseProvider`)

```python
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

class BaseProvider(ABC):
    name: str  # e.g., "openai", "anthropic", "gemini"

    @abstractmethod
    async def generate(self, request: ProviderRequest) -> NormalizedResponse:
        """Execute a non-streaming completion request."""

    @abstractmethod
    async def stream(self, request: ProviderRequest) -> AsyncIterator[NormalizedStreamChunk]:
        """Execute a streaming completion request."""

    @abstractmethod
    async def get_models(self) -> list[ModelInfo]:
        """Return available models and their capabilities/context limits."""

    @abstractmethod
    async def health_check(self) -> ProviderHealthResult:
        """Lightweight connectivity & credential check without expensive generation."""

    @abstractmethod
    def format_messages(self, request: ProviderRequest) -> Any:
        """Convert canonical messages/system prompt into provider-native payload."""

    @abstractmethod
    def normalize_response(self, raw_response: Any, request: ProviderRequest, latency_ms: float) -> NormalizedResponse:
        """Convert provider-native response into NormalizedResponse."""

    @abstractmethod
    def classify_error(self, exc: Exception) -> ClassifiedError:
        """Map provider SDK/HTTP exception into canonical ErrorCategory."""
```

---

## 4. Provider Adapter Specifications

### 4.1 OpenAI Adapter (`mcpx/providers/openai.py`)
- **Official SDK**: `openai` (`AsyncOpenAI(api_key=..., max_retries=0, timeout=...)`)
- **API**: `await client.chat.completions.create(...)` (with `stream=True, stream_options={"include_usage": True}` for streaming).
- **Message Formatting**:
  - `system_prompt` prepended as `{"role": "system", "content": ...}`.
  - `tool_calls` mapped to OpenAI `assistant.tool_calls` and `role="tool"` with `tool_call_id`.
- **Error Mapping**:
  - `openai.AuthenticationError` (401) -> `AUTH_FAILURE`
  - `openai.PermissionDeniedError` (403) -> `AUTH_FAILURE`
  - `openai.RateLimitError` (429):
    - Inspect error code/message for `"insufficient_quota"` -> `QUOTA_EXHAUSTED`
    - Otherwise -> `RATE_LIMITED` (extract `Retry-After` header if present)
  - `openai.BadRequestError` (400):
    - Inspect for `"context_length_exceeded"` -> `CONTEXT_EXCEEDED`
    - Otherwise -> `INVALID_REQUEST`
  - `openai.NotFoundError` (404) -> `UNSUPPORTED_MODEL`
  - `openai.APITimeoutError` -> `TIMEOUT`
  - `openai.APIConnectionError` -> `NETWORK_ERROR`
  - `openai.InternalServerError` (5xx) -> `SERVER_ERROR`

### 4.2 Anthropic Adapter (`mcpx/providers/anthropic.py`)
- **Official SDK**: `anthropic` (`AsyncAnthropic(api_key=..., max_retries=0, timeout=...)`)
- **API**: `await client.messages.create(...)` and `async with client.messages.stream(...) as stream:`.
- **Provider Differences Handled Explicitly**:
  - `system_prompt` must be passed via the top-level `system=` parameter, **not** inside `messages`.
  - `max_tokens` is **required** by Anthropic; if omitted in `ProviderRequest`, adapter applies a safe configured default (e.g., `4096`).
  - Strict alternating `user` / `assistant` turn structure: consecutive same-role messages are merged cleanly by `format_messages()`.
  - Tool results are sent as `role="user"` content blocks of type `"tool_result"`.
- **Error Mapping**:
  - `anthropic.AuthenticationError` (401) -> `AUTH_FAILURE`
  - `anthropic.PermissionDeniedError` (403) -> `AUTH_FAILURE`
  - `anthropic.RateLimitError` (429):
    - Inspect body for `"credit_balance"` / billing exhaustion -> `QUOTA_EXHAUSTED`
    - Otherwise -> `RATE_LIMITED`
  - `anthropic.APIStatusError` with status `529` (`OverloadedError`) -> `PROVIDER_UNAVAILABLE`
  - `anthropic.BadRequestError` (400):
    - Inspect for `"prompt is too long"` / token limit -> `CONTEXT_EXCEEDED`
    - Otherwise -> `INVALID_REQUEST`
  - `anthropic.NotFoundError` (404) -> `UNSUPPORTED_MODEL`
  - `anthropic.APITimeoutError` -> `TIMEOUT`
  - `anthropic.APIConnectionError` -> `NETWORK_ERROR`
  - `anthropic.InternalServerError` (5xx) -> `SERVER_ERROR`

### 4.3 Google Gemini Adapter (`mcpx/providers/gemini.py`)
- **Official SDK**: `google-genai` (`genai.Client(api_key=...)`, async via `client.aio.models`)
- **API**:
  - Non-streaming: `await client.aio.models.generate_content(model=..., contents=..., config=...)`
  - Streaming: `async for chunk in await client.aio.models.generate_content_stream(...)` (note: coroutine must be awaited before `async for`).
- **Provider Differences Handled Explicitly**:
  - `system_prompt` passed via `types.GenerateContentConfig(system_instruction=...)`.
  - Roles use `"user"` and `"model"` (canonical `"assistant"` -> `"model"`).
  - Tool calls/results mapped to `types.Part.from_function_call` / `types.Part.from_function_response`.
  - Disable automatic function calling (`AutomaticFunctionCallingConfig(disable=True)`) so mcpX's gateway/caller controls tool execution rather than the SDK silently executing local callables.
  - Token usage extracted from `response.usage_metadata` (`prompt_token_count`, `candidates_token_count`, `total_token_count`).
- **Error Mapping**:
  - `google.genai.errors.APIError` (`e.code` / `e.status`):
    - `401` / `403` -> `AUTH_FAILURE`
    - `429` -> inspect message/details for `RESOURCE_EXHAUSTED` quota vs per-minute rate limit -> `QUOTA_EXHAUSTED` or `RATE_LIMITED`
    - `400` -> inspect for token/context limit -> `CONTEXT_EXCEEDED` else `INVALID_REQUEST`
    - `404` -> `UNSUPPORTED_MODEL`
    - `500`, `502`, `503` -> `SERVER_ERROR` / `PROVIDER_UNAVAILABLE`
  - `asyncio.TimeoutError` / `httpx.TimeoutException` -> `TIMEOUT`
  - `httpx.ConnectError` / `OSError` -> `NETWORK_ERROR`

---

## 5. Provider Registry (`mcpx/providers/registry.py`)

- Maps provider names (`"openai"`, `"anthropic"`, `"gemini"`) to configured `BaseProvider` instances.
- Supports dynamic registration of future providers (e.g., Ollama, OpenRouter, Mistral, Azure OpenAI) via a `@register_provider("name")` decorator or entry-point plugin hook without modifying gateway logic.
- Tracks which providers have valid configured credentials at startup and excludes unconfigured providers from routing candidates.

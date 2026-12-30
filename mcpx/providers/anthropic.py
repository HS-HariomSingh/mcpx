"""Anthropic Claude provider adapter built on AsyncAnthropic."""

import json
import time
from collections.abc import AsyncIterator
from typing import Any

import anthropic
from anthropic import AsyncAnthropic

from mcpx.config.logging import redact_secrets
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
    ToolCall,
)

_ANTHROPIC_MODELS: list[ModelInfo] = [
    ModelInfo(
        id="claude-3-5-sonnet-latest",
        provider="anthropic",
        display_name="Claude 3.5 Sonnet",
        capabilities=ProviderCapabilities(
            max_context_tokens=200_000, supports_vision=True, requires_max_tokens=True
        ),
    ),
    ModelInfo(
        id="claude-3-5-haiku-latest",
        provider="anthropic",
        display_name="Claude 3.5 Haiku",
        capabilities=ProviderCapabilities(
            max_context_tokens=200_000, supports_vision=True, requires_max_tokens=True
        ),
    ),
]


class AnthropicProvider(BaseProvider):
    """Adapter for the official Anthropic Python SDK."""

    name = "anthropic"
    default_max_tokens = 4096

    def __init__(
        self,
        api_key: str,
        timeout_seconds: float = 60.0,
        client: AsyncAnthropic | None = None,
    ) -> None:
        self.client = client or AsyncAnthropic(
            api_key=api_key,
            max_retries=0,
            timeout=timeout_seconds,
        )

    def format_messages(self, request: ProviderRequest) -> tuple[str | None, list[dict[str, Any]]]:
        """Extract system prompt and convert messages to Anthropic's alternating turn format."""
        system_parts: list[str] = []
        if request.system_prompt:
            system_parts.append(request.system_prompt)

        raw_turns: list[dict[str, Any]] = []
        for msg in request.messages:
            if msg.role == "system":
                if msg.content:
                    system_parts.append(msg.content)
                continue

            if msg.role == "tool":
                raw_turns.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": msg.tool_call_id or "",
                                "content": msg.content,
                            }
                        ],
                    }
                )
            elif msg.role == "assistant" and msg.tool_calls:
                blocks: list[dict[str, Any]] = []
                if msg.content:
                    blocks.append({"type": "text", "text": msg.content})
                for tc in msg.tool_calls:
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": tc.id,
                            "name": tc.name,
                            "input": tc.arguments,
                        }
                    )
                raw_turns.append({"role": "assistant", "content": blocks})
            else:
                raw_turns.append(
                    {"role": msg.role, "content": [{"type": "text", "text": msg.content}]}
                )

        # Merge consecutive same-role turns (Anthropic requires alternating user/assistant)
        merged: list[dict[str, Any]] = []
        for turn in raw_turns:
            if merged and merged[-1]["role"] == turn["role"]:
                merged[-1]["content"].extend(turn["content"])
            else:
                merged.append(turn)

        system_str = "\n\n".join(system_parts) if system_parts else None
        return system_str, merged

    def _build_kwargs(self, request: ProviderRequest) -> dict[str, Any]:
        system_str, messages = self.format_messages(request)
        kwargs: dict[str, Any] = {
            "model": request.model,
            "messages": messages,
            "max_tokens": request.max_tokens or self.default_max_tokens,
            "timeout": request.timeout_seconds,
        }
        if system_str:
            kwargs["system"] = system_str
        if request.temperature is not None:
            kwargs["temperature"] = request.temperature
        if request.tools:
            kwargs["tools"] = [
                {
                    "name": t.name,
                    "description": t.description,
                    "input_schema": t.parameters,
                }
                for t in request.tools
            ]
        return kwargs

    async def generate(self, request: ProviderRequest) -> NormalizedResponse:
        start = time.perf_counter()
        try:
            raw = await self.client.messages.create(**self._build_kwargs(request))
        except Exception as exc:
            raise ProviderError(self.classify_error(exc)) from exc
        latency_ms = (time.perf_counter() - start) * 1000.0
        return self.normalize_response(raw, request, latency_ms)

    async def stream(self, request: ProviderRequest) -> AsyncIterator[NormalizedStreamChunk]:
        try:
            async with self.client.messages.stream(**self._build_kwargs(request)) as stream:
                async for text in stream.text_stream:
                    yield NormalizedStreamChunk(
                        request_id=request.request_id,
                        provider=self.name,
                        model=request.model,
                        delta_text=text,
                        is_final=False,
                    )
                final_msg = await stream.get_final_message()
                usage_obj = getattr(final_msg, "usage", None)
                usage = TokenUsage(
                    input_tokens=getattr(usage_obj, "input_tokens", 0) or 0,
                    output_tokens=getattr(usage_obj, "output_tokens", 0) or 0,
                    total_tokens=(
                        (getattr(usage_obj, "input_tokens", 0) or 0)
                        + (getattr(usage_obj, "output_tokens", 0) or 0)
                    ),
                )
                yield NormalizedStreamChunk(
                    request_id=request.request_id,
                    provider=self.name,
                    model=getattr(final_msg, "model", None) or request.model,
                    delta_text="",
                    finish_reason=getattr(final_msg, "stop_reason", "end_turn"),
                    usage=usage,
                    is_final=True,
                )
        except Exception as exc:
            raise ProviderError(self.classify_error(exc)) from exc

    async def get_models(self) -> list[ModelInfo]:
        return list(_ANTHROPIC_MODELS)

    async def health_check(self) -> ProviderHealthResult:
        start = time.perf_counter()
        try:
            await self.client.models.list()
            return ProviderHealthResult(
                provider=self.name,
                healthy=True,
                latency_ms=(time.perf_counter() - start) * 1000.0,
            )
        except Exception as exc:
            classified = self.classify_error(exc)
            return ProviderHealthResult(
                provider=self.name,
                healthy=False,
                latency_ms=(time.perf_counter() - start) * 1000.0,
                error_category=classified.category,
                detail=classified.message,
            )

    def normalize_response(
        self, raw_response: Any, request: ProviderRequest, latency_ms: float
    ) -> NormalizedResponse:
        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []

        for block in getattr(raw_response, "content", []):
            block_type = getattr(block, "type", None)
            if block_type == "text":
                text_parts.append(getattr(block, "text", ""))
            elif block_type == "tool_use":
                raw_input = getattr(block, "input", {})
                if isinstance(raw_input, str):
                    try:
                        raw_input = json.loads(raw_input)
                    except json.JSONDecodeError:
                        raw_input = {"raw": raw_input}
                tool_calls.append(
                    ToolCall(
                        id=getattr(block, "id", ""),
                        name=getattr(block, "name", ""),
                        arguments=raw_input if isinstance(raw_input, dict) else {},
                    )
                )

        usage_obj = getattr(raw_response, "usage", None)
        input_toks = getattr(usage_obj, "input_tokens", 0) or 0
        output_toks = getattr(usage_obj, "output_tokens", 0) or 0
        usage = TokenUsage(
            input_tokens=input_toks,
            output_tokens=output_toks,
            total_tokens=input_toks + output_toks,
        )

        stop_map = {
            "end_turn": "stop",
            "stop_sequence": "stop",
            "max_tokens": "length",
            "tool_use": "tool_calls",
        }
        finish_reason = stop_map.get(getattr(raw_response, "stop_reason", "") or "", "unknown")

        return NormalizedResponse(
            request_id=request.request_id,
            provider=self.name,
            model=getattr(raw_response, "model", None) or request.model,
            content="".join(text_parts),
            tool_calls=tool_calls,
            finish_reason=finish_reason,  # type: ignore[arg-type]
            usage=usage,
            latency_ms=latency_ms,
            raw_provider_id=getattr(raw_response, "id", None),
        )

    def classify_error(self, exc: Exception) -> ClassifiedError:
        msg = redact_secrets(str(exc))
        lower = msg.lower()

        if isinstance(exc, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
            return ClassifiedError(
                category=ErrorCategory.AUTH_FAILURE,
                provider=self.name,
                message=msg,
                status_code=getattr(exc, "status_code", 401),
                trip_circuit_immediately=True,
            )

        if isinstance(exc, anthropic.RateLimitError):
            if "credit balance" in lower or "billing" in lower or "quota" in lower:
                return ClassifiedError(
                    category=ErrorCategory.QUOTA_EXHAUSTED,
                    provider=self.name,
                    message=msg,
                    status_code=429,
                    should_failover=True,
                    trip_circuit_immediately=True,
                )
            return ClassifiedError(
                category=ErrorCategory.RATE_LIMITED,
                provider=self.name,
                message=msg,
                status_code=429,
                is_retryable=True,
                should_failover=True,
            )

        if isinstance(exc, anthropic.BadRequestError):
            if "prompt is too long" in lower or "too many tokens" in lower:
                return ClassifiedError(
                    category=ErrorCategory.CONTEXT_EXCEEDED,
                    provider=self.name,
                    message=msg,
                    status_code=400,
                )
            return ClassifiedError(
                category=ErrorCategory.INVALID_REQUEST,
                provider=self.name,
                message=msg,
                status_code=400,
            )

        if isinstance(exc, anthropic.NotFoundError):
            return ClassifiedError(
                category=ErrorCategory.UNSUPPORTED_MODEL,
                provider=self.name,
                message=msg,
                status_code=404,
            )

        if isinstance(exc, anthropic.APITimeoutError):
            return ClassifiedError(
                category=ErrorCategory.TIMEOUT,
                provider=self.name,
                message=msg,
                is_retryable=True,
                should_failover=True,
            )

        if isinstance(exc, anthropic.APIConnectionError):
            return ClassifiedError(
                category=ErrorCategory.NETWORK_ERROR,
                provider=self.name,
                message=msg,
                is_retryable=True,
                should_failover=True,
            )

        if isinstance(exc, anthropic.APIStatusError):
            status = getattr(exc, "status_code", None)
            if status == 529:
                return ClassifiedError(
                    category=ErrorCategory.PROVIDER_UNAVAILABLE,
                    provider=self.name,
                    message=msg,
                    status_code=529,
                    is_retryable=True,
                    should_failover=True,
                )
            is_5xx = status is not None and status >= 500
            return ClassifiedError(
                category=ErrorCategory.SERVER_ERROR if is_5xx else ErrorCategory.UNKNOWN,
                provider=self.name,
                message=msg,
                status_code=status,
                is_retryable=is_5xx,
                should_failover=is_5xx,
            )

        return ClassifiedError(category=ErrorCategory.UNKNOWN, provider=self.name, message=msg)

"""OpenAI provider adapter built on AsyncOpenAI."""

import json
import time
from collections.abc import AsyncIterator
from typing import Any

import openai
from openai import AsyncOpenAI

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

_OPENAI_MODELS: list[ModelInfo] = [
    ModelInfo(
        id="gpt-4o",
        provider="openai",
        display_name="GPT-4o",
        capabilities=ProviderCapabilities(max_context_tokens=128_000, supports_vision=True),
    ),
    ModelInfo(
        id="gpt-4o-mini",
        provider="openai",
        display_name="GPT-4o Mini",
        capabilities=ProviderCapabilities(max_context_tokens=128_000, supports_vision=True),
    ),
    ModelInfo(
        id="o3-mini",
        provider="openai",
        display_name="o3-mini",
        capabilities=ProviderCapabilities(max_context_tokens=200_000, supports_vision=False),
    ),
]


class OpenAIProvider(BaseProvider):
    """Adapter for the official OpenAI Python SDK."""

    name = "openai"

    def __init__(
        self,
        api_key: str,
        timeout_seconds: float = 60.0,
        client: AsyncOpenAI | None = None,
    ) -> None:
        self.client = client or AsyncOpenAI(
            api_key=api_key,
            max_retries=0,
            timeout=timeout_seconds,
        )

    def format_messages(self, request: ProviderRequest) -> list[dict[str, Any]]:
        formatted: list[dict[str, Any]] = []
        if request.system_prompt:
            formatted.append({"role": "system", "content": request.system_prompt})

        for msg in request.messages:
            if msg.role == "tool":
                formatted.append(
                    {
                        "role": "tool",
                        "content": msg.content,
                        "tool_call_id": msg.tool_call_id or "",
                    }
                )
            elif msg.role == "assistant" and msg.tool_calls:
                formatted.append(
                    {
                        "role": "assistant",
                        "content": msg.content or None,
                        "tool_calls": [
                            {
                                "id": tc.id,
                                "type": "function",
                                "function": {
                                    "name": tc.name,
                                    "arguments": json.dumps(tc.arguments),
                                },
                            }
                            for tc in msg.tool_calls
                        ],
                    }
                )
            else:
                formatted.append({"role": msg.role, "content": msg.content})
        return formatted

    def _build_kwargs(self, request: ProviderRequest, stream: bool = False) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": request.model,
            "messages": self.format_messages(request),
            "timeout": request.timeout_seconds,
        }
        if request.temperature is not None:
            kwargs["temperature"] = request.temperature
        if request.max_tokens is not None:
            kwargs["max_tokens"] = request.max_tokens
        if request.tools:
            kwargs["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in request.tools
            ]
        if stream:
            kwargs["stream"] = True
            kwargs["stream_options"] = {"include_usage": True}
        return kwargs

    async def generate(self, request: ProviderRequest) -> NormalizedResponse:
        start = time.perf_counter()
        try:
            raw = await self.client.chat.completions.create(**self._build_kwargs(request))
        except Exception as exc:
            raise ProviderError(self.classify_error(exc)) from exc
        latency_ms = (time.perf_counter() - start) * 1000.0
        return self.normalize_response(raw, request, latency_ms)

    async def stream(self, request: ProviderRequest) -> AsyncIterator[NormalizedStreamChunk]:
        try:
            stream = await self.client.chat.completions.create(
                **self._build_kwargs(request, stream=True)
            )
            async for chunk in stream:
                delta_text = ""
                finish_reason: str | None = None
                if chunk.choices:
                    choice = chunk.choices[0]
                    delta_text = choice.delta.content or ""
                    finish_reason = choice.finish_reason

                usage: TokenUsage | None = None
                is_final = finish_reason is not None
                if getattr(chunk, "usage", None) is not None:
                    u = chunk.usage
                    usage = TokenUsage(
                        input_tokens=u.prompt_tokens or 0,
                        output_tokens=u.completion_tokens or 0,
                        total_tokens=u.total_tokens or 0,
                    )
                    is_final = True

                yield NormalizedStreamChunk(
                    request_id=request.request_id,
                    provider=self.name,
                    model=getattr(chunk, "model", None) or request.model,
                    delta_text=delta_text,
                    finish_reason=finish_reason,
                    usage=usage,
                    is_final=is_final,
                )
        except Exception as exc:
            raise ProviderError(self.classify_error(exc)) from exc

    async def get_models(self) -> list[ModelInfo]:
        return list(_OPENAI_MODELS)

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
        choice = raw_response.choices[0]
        message = choice.message
        tool_calls: list[ToolCall] = []
        if getattr(message, "tool_calls", None):
            for tc in message.tool_calls:
                raw_args = tc.function.arguments or "{}"
                try:
                    parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                except json.JSONDecodeError:
                    parsed_args = {"raw": raw_args}
                tool_calls.append(
                    ToolCall(id=tc.id, name=tc.function.name, arguments=parsed_args)
                )

        usage_obj = getattr(raw_response, "usage", None)
        usage = TokenUsage(
            input_tokens=getattr(usage_obj, "prompt_tokens", 0) or 0,
            output_tokens=getattr(usage_obj, "completion_tokens", 0) or 0,
            total_tokens=getattr(usage_obj, "total_tokens", 0) or 0,
        )

        finish_map = {
            "stop": "stop",
            "length": "length",
            "tool_calls": "tool_calls",
            "content_filter": "content_filter",
        }
        finish_reason = finish_map.get(choice.finish_reason or "", "unknown")

        return NormalizedResponse(
            request_id=request.request_id,
            provider=self.name,
            model=getattr(raw_response, "model", None) or request.model,
            content=message.content or "",
            tool_calls=tool_calls,
            finish_reason=finish_reason,  # type: ignore[arg-type]
            usage=usage,
            latency_ms=latency_ms,
            raw_provider_id=getattr(raw_response, "id", None),
        )

    def classify_error(self, exc: Exception) -> ClassifiedError:
        msg = redact_secrets(str(exc))
        lower = msg.lower()

        if isinstance(exc, (openai.AuthenticationError, openai.PermissionDeniedError)):
            return ClassifiedError(
                category=ErrorCategory.AUTH_FAILURE,
                provider=self.name,
                message=msg,
                status_code=getattr(exc, "status_code", 401),
                trip_circuit_immediately=True,
            )

        if isinstance(exc, openai.RateLimitError):
            retry_after = self._extract_retry_after(exc)
            if "insufficient_quota" in lower or "exceeded your current quota" in lower:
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
                retry_after_seconds=retry_after,
                is_retryable=True,
                should_failover=True,
            )

        if isinstance(exc, openai.BadRequestError):
            if "context_length_exceeded" in lower or "maximum context length" in lower:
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

        if isinstance(exc, openai.NotFoundError):
            return ClassifiedError(
                category=ErrorCategory.UNSUPPORTED_MODEL,
                provider=self.name,
                message=msg,
                status_code=404,
            )

        if isinstance(exc, openai.APITimeoutError):
            return ClassifiedError(
                category=ErrorCategory.TIMEOUT,
                provider=self.name,
                message=msg,
                is_retryable=True,
                should_failover=True,
            )

        if isinstance(exc, openai.APIConnectionError):
            return ClassifiedError(
                category=ErrorCategory.NETWORK_ERROR,
                provider=self.name,
                message=msg,
                is_retryable=True,
                should_failover=True,
            )

        if isinstance(exc, openai.InternalServerError):
            return ClassifiedError(
                category=ErrorCategory.SERVER_ERROR,
                provider=self.name,
                message=msg,
                status_code=getattr(exc, "status_code", 500),
                is_retryable=True,
                should_failover=True,
            )

        if isinstance(exc, openai.APIStatusError):
            status = getattr(exc, "status_code", None)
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

    @staticmethod
    def _extract_retry_after(exc: Exception) -> float | None:
        response = getattr(exc, "response", None)
        headers = getattr(response, "headers", None)
        if headers and "retry-after" in headers:
            try:
                return float(headers["retry-after"])
            except (TypeError, ValueError):
                return None
        return None

"""Google Gemini provider adapter built on google-genai."""

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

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

_GEMINI_MODELS: list[ModelInfo] = [
    ModelInfo(
        id="gemini-2.5-flash",
        provider="gemini",
        display_name="Gemini 2.5 Flash",
        capabilities=ProviderCapabilities(max_context_tokens=1_000_000, supports_vision=True),
    ),
    ModelInfo(
        id="gemini-2.5-pro",
        provider="gemini",
        display_name="Gemini 2.5 Pro",
        capabilities=ProviderCapabilities(max_context_tokens=1_000_000, supports_vision=True),
    ),
]


class GeminiProvider(BaseProvider):
    """Adapter for the official google-genai Python SDK."""

    name = "gemini"

    def __init__(
        self,
        api_key: str,
        timeout_seconds: float = 60.0,
        client: genai.Client | None = None,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.client = client or genai.Client(api_key=api_key)

    def format_messages(self, request: ProviderRequest) -> tuple[str | None, list[types.Content]]:
        system_parts: list[str] = []
        if request.system_prompt:
            system_parts.append(request.system_prompt)

        contents: list[types.Content] = []
        for msg in request.messages:
            if msg.role == "system":
                if msg.content:
                    system_parts.append(msg.content)
                continue

            if msg.role == "tool":
                contents.append(
                    types.Content(
                        role="user",
                        parts=[
                            types.Part.from_function_response(
                                name=msg.name or "tool",
                                response={"result": msg.content},
                            )
                        ],
                    )
                )
            elif msg.role == "assistant":
                parts: list[types.Part] = []
                if msg.content:
                    parts.append(types.Part.from_text(text=msg.content))
                if msg.tool_calls:
                    for tc in msg.tool_calls:
                        parts.append(
                            types.Part.from_function_call(name=tc.name, args=tc.arguments)
                        )
                if parts:
                    contents.append(types.Content(role="model", parts=parts))
            else:
                contents.append(
                    types.Content(role="user", parts=[types.Part.from_text(text=msg.content)])
                )

        system_instruction = "\n\n".join(system_parts) if system_parts else None
        return system_instruction, contents

    def _build_config(
        self, request: ProviderRequest, system_instruction: str | None
    ) -> types.GenerateContentConfig:
        tools_arg: list[Any] | None = None
        if request.tools:
            declarations = [
                types.FunctionDeclaration(
                    name=t.name,
                    description=t.description,
                    parameters_json_schema=t.parameters,
                )
                for t in request.tools
            ]
            tools_arg = [types.Tool(function_declarations=declarations)]

        return types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=request.temperature,
            max_output_tokens=request.max_tokens,
            tools=tools_arg,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )

    async def generate(self, request: ProviderRequest) -> NormalizedResponse:
        start = time.perf_counter()
        system_instruction, contents = self.format_messages(request)
        config = self._build_config(request, system_instruction)
        try:
            raw = await asyncio.wait_for(
                self.client.aio.models.generate_content(
                    model=request.model,
                    contents=contents,
                    config=config,
                ),
                timeout=request.timeout_seconds,
            )
        except Exception as exc:
            raise ProviderError(self.classify_error(exc)) from exc
        latency_ms = (time.perf_counter() - start) * 1000.0
        return self.normalize_response(raw, request, latency_ms)

    async def stream(self, request: ProviderRequest) -> AsyncIterator[NormalizedStreamChunk]:
        system_instruction, contents = self.format_messages(request)
        config = self._build_config(request, system_instruction)
        try:
            async for chunk in await self.client.aio.models.generate_content_stream(
                model=request.model,
                contents=contents,
                config=config,
            ):
                delta_text = getattr(chunk, "text", None) or ""
                usage_meta = getattr(chunk, "usage_metadata", None)
                usage: TokenUsage | None = None
                if usage_meta is not None:
                    usage = TokenUsage(
                        input_tokens=getattr(usage_meta, "prompt_token_count", 0) or 0,
                        output_tokens=getattr(usage_meta, "candidates_token_count", 0) or 0,
                        total_tokens=getattr(usage_meta, "total_token_count", 0) or 0,
                    )
                yield NormalizedStreamChunk(
                    request_id=request.request_id,
                    provider=self.name,
                    model=request.model,
                    delta_text=delta_text,
                    usage=usage,
                    is_final=usage is not None,
                )
        except Exception as exc:
            raise ProviderError(self.classify_error(exc)) from exc

    async def get_models(self) -> list[ModelInfo]:
        return list(_GEMINI_MODELS)

    async def health_check(self) -> ProviderHealthResult:
        start = time.perf_counter()
        try:
            await self.client.aio.models.list()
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
        text = getattr(raw_response, "text", None) or ""
        tool_calls: list[ToolCall] = []

        candidates = getattr(raw_response, "candidates", None) or []
        finish_reason = "stop"
        if candidates:
            cand = candidates[0]
            content_obj = getattr(cand, "content", None)
            for idx, part in enumerate(getattr(content_obj, "parts", None) or []):
                fc = getattr(part, "function_call", None)
                if fc is not None:
                    tool_calls.append(
                        ToolCall(
                            id=f"gemini_tc_{idx}",
                            name=getattr(fc, "name", ""),
                            arguments=dict(getattr(fc, "args", {}) or {}),
                        )
                    )
            raw_finish = str(getattr(cand, "finish_reason", "") or "").upper()
            if "MAX_TOKENS" in raw_finish:
                finish_reason = "length"
            elif "SAFETY" in raw_finish:
                finish_reason = "content_filter"
            elif tool_calls:
                finish_reason = "tool_calls"

        usage_meta = getattr(raw_response, "usage_metadata", None)
        usage = TokenUsage(
            input_tokens=getattr(usage_meta, "prompt_token_count", 0) or 0,
            output_tokens=getattr(usage_meta, "candidates_token_count", 0) or 0,
            total_tokens=getattr(usage_meta, "total_token_count", 0) or 0,
        )

        return NormalizedResponse(
            request_id=request.request_id,
            provider=self.name,
            model=request.model,
            content=text,
            tool_calls=tool_calls,
            finish_reason=finish_reason,  # type: ignore[arg-type]
            usage=usage,
            latency_ms=latency_ms,
        )

    def classify_error(self, exc: Exception) -> ClassifiedError:
        msg = redact_secrets(str(exc))
        lower = msg.lower()

        if isinstance(exc, (asyncio.TimeoutError, httpx.TimeoutException)):
            return ClassifiedError(
                category=ErrorCategory.TIMEOUT,
                provider=self.name,
                message=msg,
                is_retryable=True,
                should_failover=True,
            )

        if isinstance(exc, (httpx.ConnectError, OSError)):
            return ClassifiedError(
                category=ErrorCategory.NETWORK_ERROR,
                provider=self.name,
                message=msg,
                is_retryable=True,
                should_failover=True,
            )

        if isinstance(exc, genai_errors.APIError):
            code = getattr(exc, "code", None)
            if code in (401, 403) or "api key not valid" in lower:
                return ClassifiedError(
                    category=ErrorCategory.AUTH_FAILURE,
                    provider=self.name,
                    message=msg,
                    status_code=code,
                    trip_circuit_immediately=True,
                )
            if code == 429:
                if "quota" in lower or "billing" in lower:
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
            if code == 400:
                if "token" in lower or "context" in lower or "too long" in lower:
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
            if code == 404:
                return ClassifiedError(
                    category=ErrorCategory.UNSUPPORTED_MODEL,
                    provider=self.name,
                    message=msg,
                    status_code=404,
                )
            if code in (500, 502, 503):
                return ClassifiedError(
                    category=ErrorCategory.SERVER_ERROR
                    if code != 503
                    else ErrorCategory.PROVIDER_UNAVAILABLE,
                    provider=self.name,
                    message=msg,
                    status_code=code,
                    is_retryable=True,
                    should_failover=True,
                )

        return ClassifiedError(category=ErrorCategory.UNKNOWN, provider=self.name, message=msg)

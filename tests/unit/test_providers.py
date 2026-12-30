"""Unit tests for OpenAI, Anthropic, Gemini adapters and ProviderRegistry (mocked)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import anthropic
import httpx
import openai
import pytest
from google.genai import errors as genai_errors

from mcpx.config.secrets import SecretStore
from mcpx.config.settings import Settings
from mcpx.providers.anthropic import AnthropicProvider
from mcpx.providers.base import (
    CanonicalMessage,
    ErrorCategory,
    ProviderError,
    ProviderRequest,
)
from mcpx.providers.gemini import GeminiProvider
from mcpx.providers.openai import OpenAIProvider
from mcpx.providers.registry import create_default_registry


def _make_request(model: str = "test-model") -> ProviderRequest:
    return ProviderRequest(
        request_id="req-unit-1",
        model=model,
        system_prompt="You are helpful.",
        messages=[CanonicalMessage(role="user", content="Hello!")],
    )


def _dummy_httpx_response(status_code: int) -> httpx.Response:
    req = httpx.Request("POST", "https://api.example.com/v1/test")
    return httpx.Response(status_code=status_code, request=req)


async def test_openai_generate_and_stream() -> None:
    mock_client = MagicMock()
    raw_resp = SimpleNamespace(
        id="chatcmpl-1",
        model="gpt-4o-mini",
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content="Hi from OpenAI", tool_calls=None),
                finish_reason="stop",
            )
        ],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
    )
    mock_client.chat.completions.create = AsyncMock(return_value=raw_resp)

    provider = OpenAIProvider(api_key="sk-test", client=mock_client)
    res = await provider.generate(_make_request("gpt-4o-mini"))
    assert res.provider == "openai"
    assert res.content == "Hi from OpenAI"
    assert res.usage.total_tokens == 15

    async def _fake_stream():
        yield SimpleNamespace(
            model="gpt-4o-mini",
            choices=[SimpleNamespace(delta=SimpleNamespace(content="Hi "), finish_reason=None)],
            usage=None,
        )
        yield SimpleNamespace(
            model="gpt-4o-mini",
            choices=[SimpleNamespace(delta=SimpleNamespace(content="there"), finish_reason="stop")],
            usage=SimpleNamespace(prompt_tokens=5, completion_tokens=2, total_tokens=7),
        )

    mock_client.chat.completions.create = AsyncMock(return_value=_fake_stream())
    chunks = [c async for c in provider.stream(_make_request("gpt-4o-mini"))]
    assert "".join(c.delta_text for c in chunks) == "Hi there"
    assert chunks[-1].is_final is True
    assert chunks[-1].usage is not None and chunks[-1].usage.total_tokens == 7


async def test_anthropic_generate_and_turn_merging() -> None:
    mock_client = MagicMock()
    raw_resp = SimpleNamespace(
        id="msg-1",
        model="claude-3-5-sonnet-latest",
        content=[SimpleNamespace(type="text", text="Hi from Claude")],
        stop_reason="end_turn",
        usage=SimpleNamespace(input_tokens=12, output_tokens=6),
    )
    mock_client.messages.create = AsyncMock(return_value=raw_resp)

    provider = AnthropicProvider(api_key="sk-ant-test", client=mock_client)
    req = ProviderRequest(
        model="claude-3-5-sonnet-latest",
        system_prompt="Be concise.",
        messages=[
            CanonicalMessage(role="user", content="First"),
            CanonicalMessage(role="user", content="Second"),
        ],
    )
    system_str, turns = provider.format_messages(req)
    assert system_str == "Be concise."
    assert len(turns) == 1 and turns[0]["role"] == "user"

    res = await provider.generate(req)
    assert res.provider == "anthropic"
    assert res.content == "Hi from Claude"
    assert res.usage.total_tokens == 18


async def test_gemini_generate_and_stream() -> None:
    mock_client = MagicMock()
    raw_resp = SimpleNamespace(
        text="Hi from Gemini",
        candidates=[
            SimpleNamespace(
                content=SimpleNamespace(parts=[SimpleNamespace(function_call=None)]),
                finish_reason="STOP",
            )
        ],
        usage_metadata=SimpleNamespace(
            prompt_token_count=8, candidates_token_count=4, total_token_count=12
        ),
    )
    mock_client.aio.models.generate_content = AsyncMock(return_value=raw_resp)

    provider = GeminiProvider(api_key="AIzaTest", client=mock_client)
    res = await provider.generate(_make_request("gemini-2.5-flash"))
    assert res.provider == "gemini"
    assert res.content == "Hi from Gemini"
    assert res.usage.total_tokens == 12

    async def _fake_gem_stream():
        yield SimpleNamespace(text="Hel", usage_metadata=None)
        yield SimpleNamespace(
            text="lo",
            usage_metadata=SimpleNamespace(
                prompt_token_count=3, candidates_token_count=2, total_token_count=5
            ),
        )

    mock_client.aio.models.generate_content_stream = AsyncMock(return_value=_fake_gem_stream())
    chunks = [c async for c in provider.stream(_make_request("gemini-2.5-flash"))]
    assert "".join(c.delta_text for c in chunks) == "Hello"
    assert chunks[-1].is_final is True


async def test_openai_error_classification() -> None:
    mock_client = MagicMock()
    provider = OpenAIProvider(api_key="sk-test", client=mock_client)

    auth_err = openai.AuthenticationError(
        "Invalid key sk-1234567890abcdef", response=_dummy_httpx_response(401), body=None
    )
    c_auth = provider.classify_error(auth_err)
    assert c_auth.category == ErrorCategory.AUTH_FAILURE
    assert c_auth.should_failover is False
    assert "sk-1234567890abcdef" not in c_auth.message

    quota_err = openai.RateLimitError(
        "You exceeded your current quota (insufficient_quota)",
        response=_dummy_httpx_response(429),
        body=None,
    )
    c_quota = provider.classify_error(quota_err)
    assert c_quota.category == ErrorCategory.QUOTA_EXHAUSTED
    assert c_quota.should_failover is True
    assert c_quota.is_retryable is False

    rate_err = openai.RateLimitError(
        "Rate limit reached for RPM",
        response=_dummy_httpx_response(429),
        body=None,
    )
    c_rate = provider.classify_error(rate_err)
    assert c_rate.category == ErrorCategory.RATE_LIMITED
    assert c_rate.is_retryable is True
    assert c_rate.should_failover is True

    mock_client.chat.completions.create = AsyncMock(side_effect=quota_err)
    with pytest.raises(ProviderError) as exc_info:
        await provider.generate(_make_request("gpt-4o-mini"))
    assert exc_info.value.classified.category == ErrorCategory.QUOTA_EXHAUSTED


def test_anthropic_and_gemini_error_classification() -> None:
    anth = AnthropicProvider(api_key="sk-ant-test", client=MagicMock())
    overloaded = anthropic.APIStatusError(
        "Overloaded", response=_dummy_httpx_response(529), body=None
    )
    c_over = anth.classify_error(overloaded)
    assert c_over.category == ErrorCategory.PROVIDER_UNAVAILABLE
    assert c_over.should_failover is True

    gem = GeminiProvider(api_key="AIzaTest", client=MagicMock())
    gem_quota = genai_errors.APIError(
        429, {"error": {"message": "Quota exceeded for quota metric"}}
    )
    c_gem_quota = gem.classify_error(gem_quota)
    assert c_gem_quota.category == ErrorCategory.QUOTA_EXHAUSTED
    assert c_gem_quota.should_failover is True

    c_timeout = gem.classify_error(TimeoutError("timed out"))
    assert c_timeout.category == ErrorCategory.TIMEOUT
    assert c_timeout.is_retryable is True


def test_registry_initializes_configured_providers(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-1234567890abcdef")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    settings = Settings(environment="test", data_dir=tmp_path)
    registry = create_default_registry()
    initialized = registry.initialize_from_settings(
        settings, secrets=SecretStore(use_keyring=False)
    )
    assert initialized == ["openai"]
    assert registry.get("openai") is not None
    assert registry.get("anthropic") is None

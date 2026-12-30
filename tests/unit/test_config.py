"""Unit tests for Settings, SecretStore, and secret-redacting logging."""

from mcpx.config.logging import redact_secrets
from mcpx.config.secrets import SecretStore
from mcpx.config.settings import Settings


def test_settings_parses_provider_priority_csv() -> None:
    settings = Settings(provider_priority="anthropic, gemini , openai")
    assert settings.provider_priority == ["anthropic", "gemini", "openai"]


def test_secret_store_env_precedence(monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-env-1234567890abcdef")
    store = SecretStore(use_keyring=False)
    assert store.get_api_key("openai") == "sk-test-env-1234567890abcdef"
    assert store.has_api_key("openai") is True
    assert store.has_api_key("anthropic") is False


def test_redact_secrets_masks_api_keys_and_tokens() -> None:
    raw = (
        "Failed calling OpenAI with sk-proj-abcdef1234567890 and "
        "Google AIzaSyDummyKey123456789012345 and Bearer secret_token_xyz123"
    )
    cleaned = redact_secrets(raw)
    assert "sk-proj-abcdef1234567890" not in cleaned
    assert "AIzaSyDummyKey123456789012345" not in cleaned
    assert "secret_token_xyz123" not in cleaned
    assert "[REDACTED]" in cleaned

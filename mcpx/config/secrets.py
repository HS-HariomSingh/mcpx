"""Secure credential storage using OS Keyring with environment-variable fallback."""

import os
from contextvars import ContextVar, Token
from typing import ClassVar

import keyring

SERVICE_NAME = "mcpx"

_request_api_keys: ContextVar[dict[str, str] | None] = ContextVar(
    "mcpx_request_api_keys", default=None
)


def get_request_api_keys() -> dict[str, str]:
    """Return per-request provider API key overrides for the current async context."""
    return dict(_request_api_keys.get() or {})


def set_request_api_keys(keys: dict[str, str] | None) -> Token[dict[str, str] | None]:
    """Bind per-request provider API key overrides to the current async context."""
    cleaned = (
        {k.lower().strip(): v.strip() for k, v in keys.items() if v and v.strip()}
        if keys
        else None
    )
    return _request_api_keys.set(cleaned)


def reset_request_api_keys(token: Token[dict[str, str] | None]) -> None:
    """Reset per-request provider API key overrides."""
    _request_api_keys.reset(token)

PROVIDER_ENV_VARS: dict[str, str] = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
}


class SecretStore:
    """Manages provider API keys without persisting plaintext secrets to the database."""

    service_name: ClassVar[str] = SERVICE_NAME

    def __init__(self, use_keyring: bool = True) -> None:
        self.use_keyring = use_keyring

    def get_api_key(self, provider: str) -> str | None:
        """Retrieve an API key from per-request overrides, env vars, or OS keyring."""
        provider_key = provider.lower().strip()
        req_keys = _request_api_keys.get()
        if req_keys and provider_key in req_keys and req_keys[provider_key].strip():
            return req_keys[provider_key].strip()

        env_var = PROVIDER_ENV_VARS.get(provider_key, f"{provider_key.upper()}_API_KEY")
        env_value = os.environ.get(env_var)
        if env_value and env_value.strip():
            return env_value.strip()

        if not self.use_keyring:
            return None

        try:
            stored = keyring.get_password(self.service_name, f"{provider_key}_api_key")
            return stored.strip() if stored and stored.strip() else None
        except Exception:
            return None

    def set_api_key(self, provider: str, api_key: str) -> bool:
        """Store an API key in the OS keyring. Returns False if keyring is unavailable."""
        provider_key = provider.lower().strip()
        cleaned = api_key.strip()
        if not cleaned:
            raise ValueError("API key must not be empty.")
        if not self.use_keyring:
            return False
        try:
            keyring.set_password(self.service_name, f"{provider_key}_api_key", cleaned)
            return True
        except Exception:
            return False

    def delete_api_key(self, provider: str) -> bool:
        """Delete an API key from the OS keyring."""
        provider_key = provider.lower().strip()
        if not self.use_keyring:
            return False
        try:
            keyring.delete_password(self.service_name, f"{provider_key}_api_key")
            return True
        except Exception:
            return False

    def has_api_key(self, provider: str) -> bool:
        """Return True if a non-empty API key is available for the provider."""
        return self.get_api_key(provider) is not None

"""Secure credential storage using OS Keyring with environment-variable fallback."""

import os
from typing import ClassVar

import keyring

SERVICE_NAME = "mcpx"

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
        """Retrieve an API key from environment variables first, then OS keyring."""
        provider_key = provider.lower().strip()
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

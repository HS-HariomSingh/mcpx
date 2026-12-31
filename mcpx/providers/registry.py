"""Dynamic registry for LLM provider adapters."""

from collections.abc import Callable

from mcpx.config.secrets import SecretStore
from mcpx.config.settings import Settings
from mcpx.providers.base import BaseProvider

ProviderFactory = Callable[[str, Settings], BaseProvider]


class ProviderRegistry:
    """Manages registered provider factories and active provider instances."""

    def __init__(self) -> None:
        self._factories: dict[str, ProviderFactory] = {}
        self._instances: dict[str, BaseProvider] = {}

    def register_factory(self, name: str, factory: ProviderFactory) -> None:
        self._factories[name.lower().strip()] = factory

    def register_instance(self, provider: BaseProvider) -> None:
        self._instances[provider.name.lower().strip()] = provider

    def get(self, name: str) -> BaseProvider | None:
        return self._instances.get(name.lower().strip())

    def list_available(self) -> list[str]:
        return list(self._instances.keys())

    def list_registered_factories(self) -> list[str]:
        return list(self._factories.keys())

    def initialize_from_settings(
        self,
        settings: Settings,
        secrets: SecretStore | None = None,
    ) -> list[str]:
        """Instantiate all registered providers that have valid API keys."""
        secret_store = secrets or SecretStore()
        initialized: list[str] = []
        for name, factory in self._factories.items():
            api_key = secret_store.get_api_key(name)
            if api_key:
                self._instances[name] = factory(api_key, settings)
                initialized.append(name)
        return initialized

    def with_overrides(
        self,
        settings: Settings,
        overrides: dict[str, str] | None = None,
    ) -> "ProviderRegistry":
        """Return a shallow-cloned registry with per-request API key overrides applied."""
        if not overrides:
            return self
        cloned = ProviderRegistry()
        cloned._factories = dict(self._factories)
        cloned._instances = dict(self._instances)
        for raw_name, raw_key in overrides.items():
            name = raw_name.lower().strip()
            key = raw_key.strip()
            if not key:
                continue
            factory = cloned._factories.get(name)
            if factory is not None:
                cloned._instances[name] = factory(key, settings)
        return cloned


def create_default_registry() -> ProviderRegistry:
    """Create a ProviderRegistry pre-loaded with built-in OpenAI, Anthropic, and Gemini."""
    from mcpx.providers.anthropic import AnthropicProvider
    from mcpx.providers.gemini import GeminiProvider
    from mcpx.providers.openai import OpenAIProvider

    registry = ProviderRegistry()
    registry.register_factory(
        "openai",
        lambda key, cfg: OpenAIProvider(
            api_key=key, timeout_seconds=cfg.request_timeout_seconds
        ),
    )
    registry.register_factory(
        "anthropic",
        lambda key, cfg: AnthropicProvider(
            api_key=key, timeout_seconds=cfg.request_timeout_seconds
        ),
    )
    registry.register_factory(
        "gemini",
        lambda key, cfg: GeminiProvider(
            api_key=key, timeout_seconds=cfg.request_timeout_seconds
        ),
    )
    return registry

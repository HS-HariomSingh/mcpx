"""Application settings loaded from environment variables and config files."""

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def default_data_dir() -> Path:
    """Return the default per-user mcpX data directory (or /tmp on serverless)."""
    if os.environ.get("VERCEL") == "1":
        return Path("/tmp/mcpx")
    return Path.home() / ".mcpx"


class Settings(BaseSettings):
    """Centralized configuration for mcpX."""

    model_config = SettingsConfigDict(
        env_prefix="MCPX_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Runtime
    environment: Literal["development", "production", "test"] = "development"
    host: str = "127.0.0.1"
    port: int = Field(default=8080, ge=1, le=65535)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    data_dir: Path = Field(default_factory=default_data_dir)

    # Database
    database_url: str = Field(
        default_factory=lambda: (
            f"sqlite+aiosqlite:///{(default_data_dir() / 'mcpx.db').as_posix()}"
        )
    )
    database_echo: bool = False

    # Optional Redis
    redis_url: str | None = None

    # Routing & Failover
    routing_strategy: Literal["priority", "cheapest", "fastest", "manual", "capability"] = (
        "priority"
    )
    provider_priority: list[str] = Field(default_factory=lambda: ["openai", "anthropic", "gemini"])
    max_retries: int = Field(default=2, ge=0, le=10)
    request_timeout_seconds: float = Field(default=60.0, gt=0.0, le=600.0)
    circuit_breaker_threshold: int = Field(default=3, ge=1, le=20)
    circuit_breaker_cooldown_seconds: int = Field(default=60, ge=5, le=3600)

    # Default models per provider
    openai_default_model: str = "gpt-4o-mini"
    anthropic_default_model: str = "claude-3-5-sonnet-latest"
    gemini_default_model: str = "gemini-2.5-flash"

    # Security / Auth
    api_token: str | None = None
    default_user_subject: str = "local_default"

    @field_validator("provider_priority", mode="before")
    @classmethod
    def _parse_provider_priority(cls, value: str | list[str]) -> list[str]:
        if isinstance(value, str):
            return [item.strip().lower() for item in value.split(",") if item.strip()]
        return [item.strip().lower() for item in value if item.strip()]

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgresql")

    def ensure_data_dir(self) -> Path:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        return self.data_dir


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance."""
    return Settings()

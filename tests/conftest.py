"""Shared pytest fixtures for mcpX tests."""

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from mcpx.config.settings import Settings
from mcpx.database.connection import DatabaseManager, reset_db_manager


@pytest.fixture
async def db_manager(tmp_path: Path) -> AsyncIterator[DatabaseManager]:
    """Provide a clean, isolated SQLite database for each test."""
    reset_db_manager()
    db_file = tmp_path / "test_omni.db"
    manager = DatabaseManager(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    await manager.create_tables()
    try:
        yield manager
    finally:
        await manager.close()
        reset_db_manager()


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    """Return isolated Settings pointing to a temporary directory."""
    return Settings(
        environment="test",
        data_dir=tmp_path,
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'settings_test.db').as_posix()}",
    )

"""Async SQLAlchemy engine and session lifecycle management."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from mcpx.config.settings import Settings, get_settings
from mcpx.database.models import Base


def _configure_sqlite_pragmas(engine: AsyncEngine) -> None:
    """Enable foreign keys and WAL mode on SQLite connections."""

    @event.listens_for(engine.sync_engine, "connect")
    def _set_sqlite_pragma(dbapi_conn, _connection_record) -> None:
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.close()


class DatabaseManager:
    """Manages async database engine, sessions, and schema initialization."""

    def __init__(self, database_url: str, echo: bool = False) -> None:
        self.database_url = database_url
        self._ensure_sqlite_parent_dir(database_url)
        self.engine: AsyncEngine = create_async_engine(
            database_url,
            echo=echo,
            future=True,
        )
        if database_url.startswith("sqlite"):
            _configure_sqlite_pragmas(self.engine)

        self.session_factory = async_sessionmaker(
            bind=self.engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )

    @staticmethod
    def _ensure_sqlite_parent_dir(database_url: str) -> None:
        if not database_url.startswith("sqlite") or ":memory:" in database_url:
            return
        # Extract path after sqlite+aiosqlite:///
        prefix = ":///"
        if prefix in database_url:
            raw_path = database_url.split(prefix, 1)[1]
            if raw_path and raw_path != ":memory:":
                Path(raw_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)

    async def create_tables(self) -> None:
        """Create all tables if they do not exist (useful for tests and quick local init)."""
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def health_check(self) -> bool:
        """Verify database connectivity with a lightweight query."""
        try:
            async with self.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return True
        except Exception:
            return False

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """Provide a transactional async session scope."""
        async with self.session_factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    async def close(self) -> None:
        await self.engine.dispose()


_db_manager: DatabaseManager | None = None


def get_db_manager(settings: Settings | None = None) -> DatabaseManager:
    """Return a singleton DatabaseManager for the configured settings."""
    global _db_manager
    if _db_manager is None:
        cfg = settings or get_settings()
        _db_manager = DatabaseManager(cfg.database_url, echo=cfg.database_echo)
    return _db_manager


def reset_db_manager() -> None:
    """Reset cached DatabaseManager (primarily for tests)."""
    global _db_manager
    _db_manager = None

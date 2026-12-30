"""Unit tests for FastAPI /health endpoint and Typer CLI."""

from pathlib import Path

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from mcpx.cli import app as cli_app
from mcpx.config.settings import Settings, default_data_dir
from mcpx.database.connection import reset_db_manager
from mcpx.main import create_app


def test_health_endpoint(tmp_path) -> None:
    reset_db_manager()
    cfg = Settings(
        environment="test",
        data_dir=tmp_path,
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'health.db').as_posix()}",
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        resp = client.get("/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        assert data["database"] == "connected"
    reset_db_manager()


def test_cli_version_and_providers() -> None:
    runner = CliRunner()
    res_ver = runner.invoke(cli_app, ["version"])
    assert res_ver.exit_code == 0
    assert "mcpX" in res_ver.stdout

    res_prov = runner.invoke(cli_app, ["providers"])
    assert res_prov.exit_code == 0
    assert "openai" in res_prov.stdout
    assert "anthropic" in res_prov.stdout
    assert "gemini" in res_prov.stdout


def test_vercel_serverless_defaults_and_lazy_state(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("VERCEL", "1")
    assert default_data_dir() == Path("/tmp/mcpx")

    reset_db_manager()
    cfg = Settings(
        environment="test",
        data_dir=tmp_path,
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'vercel.db').as_posix()}",
    )
    app = create_app(cfg)
    # Simulate serverless call without entering TestClient lifespan context
    client = TestClient(app)
    resp = client.get("/v1/providers")
    assert resp.status_code == 200
    assert "providers" in resp.json()
    reset_db_manager()

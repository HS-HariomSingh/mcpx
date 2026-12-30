"""Typer CLI for mcpX server and configuration management."""

import asyncio
import os
import signal
import subprocess
import sys
from pathlib import Path

import httpx
import typer
from rich.console import Console
from rich.table import Table

from mcpx import __version__
from mcpx.config.logging import configure_logging
from mcpx.config.secrets import SecretStore
from mcpx.config.settings import Settings, get_settings
from mcpx.database.connection import get_db_manager
from mcpx.database.repositories.usage import UsageRepository
from mcpx.database.repositories.users import UserRepository

app = typer.Typer(
    name="mcpx",
    help="mcpX — Universal LLM Gateway & Persistent MCP Memory Server",
    no_args_is_help=True,
)
mcp_app = typer.Typer(name="mcp", help="Run mcpX MCP server transports.")
app.add_typer(mcp_app, name="mcp")
console = Console()


@mcp_app.command("stdio")
def mcp_stdio() -> None:
    """Start the mcpX MCP server over local stdio transport."""
    from mcpx.mcp.server import run_stdio

    run_stdio()


def _pid_file(settings: Settings) -> Path:
    return settings.ensure_data_dir() / "mcpx.pid"


def _is_pid_running(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


@app.command()
def version() -> None:
    """Show mcpX version."""
    console.print(f"mcpX v{__version__}")


@app.command()
def setup(
    openai_key: str | None = typer.Option(None, "--openai-key", help="OpenAI API key"),
    anthropic_key: str | None = typer.Option(None, "--anthropic-key", help="Anthropic API key"),
    gemini_key: str | None = typer.Option(None, "--gemini-key", help="Google Gemini API key"),
    non_interactive: bool = typer.Option(
        False, "--non-interactive", help="Skip interactive prompts"
    ),
) -> None:
    """Initialize local database, data directory, and store provider API keys securely."""
    settings = get_settings()
    configure_logging(settings.log_level)
    data_dir = settings.ensure_data_dir()

    async def _init() -> None:
        db = get_db_manager(settings)
        await db.create_tables()
        async with db.session() as session:
            await UserRepository(session).get_or_create(
                settings.default_user_subject, display_name="Local User"
            )
        await db.close()

    asyncio.run(_init())
    console.print(f"[green]Database initialized[/green] at {settings.database_url}")
    console.print(f"Data directory: {data_dir}")

    secrets = SecretStore()
    provided = {
        "openai": openai_key,
        "anthropic": anthropic_key,
        "gemini": gemini_key,
    }

    for provider, key_val in provided.items():
        if key_val is None and not non_interactive and not secrets.has_api_key(provider):
            entered = typer.prompt(
                f"Enter {provider.capitalize()} API key (leave blank to skip)",
                default="",
                hide_input=True,
                show_default=False,
            )
            key_val = entered.strip() or None

        if key_val:
            saved = secrets.set_api_key(provider, key_val)
            if saved:
                console.print(f"[green]Stored {provider} API key in OS keyring.[/green]")
            else:
                console.print(
                    f"[yellow]OS keyring unavailable; set {provider.upper()}_API_KEY "
                    "in .env.[/yellow]"
                )


@app.command()
def start(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host"),
    port: int = typer.Option(8080, "--port", help="Bind port"),
    daemon: bool = typer.Option(False, "--daemon", "-d", help="Run server in background"),
) -> None:
    """Start the mcpX server."""
    settings = get_settings()
    pid_path = _pid_file(settings)

    if daemon:
        if pid_path.exists():
            try:
                old_pid = int(pid_path.read_text(encoding="utf-8").strip())
                if _is_pid_running(old_pid):
                    console.print(f"[yellow]mcpX already running (PID {old_pid}).[/yellow]")
                    raise typer.Exit(code=1)
            except ValueError:
                pass

        cmd = [
            sys.executable,
            "-m",
            "uvicorn",
            "mcpx.main:app",
            "--host",
            host,
            "--port",
            str(port),
        ]
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        pid_path.write_text(str(proc.pid), encoding="utf-8")
        console.print(
            f"[green]mcpX started in background[/green] (PID {proc.pid}) on {host}:{port}"
        )
        return

    import uvicorn

    pid_path.write_text(str(os.getpid()), encoding="utf-8")
    try:
        uvicorn.run("mcpx.main:app", host=host, port=port, log_level=settings.log_level.lower())
    finally:
        if pid_path.exists():
            pid_path.unlink(missing_ok=True)


@app.command()
def stop() -> None:
    """Stop a background mcpX server started with --daemon."""
    settings = get_settings()
    pid_path = _pid_file(settings)
    if not pid_path.exists():
        console.print("[yellow]No running mcpX PID file found.[/yellow]")
        return

    try:
        pid = int(pid_path.read_text(encoding="utf-8").strip())
    except ValueError:
        pid_path.unlink(missing_ok=True)
        console.print("[red]Invalid PID file removed.[/red]")
        return

    if not _is_pid_running(pid):
        pid_path.unlink(missing_ok=True)
        console.print("[yellow]Server process was not running; cleaned up stale PID file.[/yellow]")
        return

    os.kill(pid, signal.SIGTERM)
    pid_path.unlink(missing_ok=True)
    console.print(f"[green]Stopped mcpX server (PID {pid}).[/green]")


@app.command()
def status(
    url: str = typer.Option("http://127.0.0.1:8080/health", "--url", help="Server health URL"),
) -> None:
    """Check mcpX server status and database connectivity."""
    settings = get_settings()
    pid_path = _pid_file(settings)
    pid_info = "none"
    if pid_path.exists():
        try:
            pid = int(pid_path.read_text(encoding="utf-8").strip())
            pid_info = f"{pid} ({'running' if _is_pid_running(pid) else 'stale'})"
        except ValueError:
            pid_info = "invalid"

    try:
        resp = httpx.get(url, timeout=3.0)
        resp.raise_for_status()
        data = resp.json()
        console.print(f"[green]Server Online[/green] | v{data.get('version')} | PID: {pid_info}")
        console.print(
            f"Database: {data.get('database')} | Strategy: {data.get('routing_strategy')}"
        )
        providers_str = ", ".join(data.get("configured_providers", [])) or "none"
        console.print(f"Configured Providers: {providers_str}")
    except Exception as exc:
        console.print(f"[yellow]Server Offline[/yellow] (PID: {pid_info}) — {exc}")


@app.command()
def providers() -> None:
    """List supported providers, credential status, and routing priority."""
    settings = get_settings()
    secrets = SecretStore()

    table = Table(title="mcpX Providers")
    table.add_column("Priority", justify="right")
    table.add_column("Provider")
    table.add_column("Credentials")
    table.add_column("Default Model")

    default_models = {
        "openai": settings.openai_default_model,
        "anthropic": settings.anthropic_default_model,
        "gemini": settings.gemini_default_model,
    }

    for idx, name in enumerate(settings.provider_priority, start=1):
        has_key = secrets.has_api_key(name)
        cred_str = "[green]Configured[/green]" if has_key else "[red]Missing[/red]"
        table.add_row(str(idx), name, cred_str, default_models.get(name, "-"))

    console.print(table)


@app.command()
def usage(days: int = typer.Option(30, "--days", help="Lookback window in days")) -> None:
    """Show locally tracked provider usage and estimated costs."""
    settings = get_settings()

    async def _fetch() -> list[dict]:
        db = get_db_manager(settings)
        await db.create_tables()
        async with db.session() as session:
            user = await UserRepository(session).get_or_create(settings.default_user_subject)
            rows = await UsageRepository(session).get_usage_summary(user.id, days=days)
        await db.close()
        return rows

    rows = asyncio.run(_fetch())
    table = Table(title=f"mcpX Usage (Last {days} Days — Local Estimates)")
    table.add_column("Provider")
    table.add_column("Requests", justify="right")
    table.add_column("Input Tokens", justify="right")
    table.add_column("Output Tokens", justify="right")
    table.add_column("Est. Cost (USD)", justify="right")
    table.add_column("Avg Latency (ms)", justify="right")

    if not rows:
        console.print("[dim]No usage recorded yet.[/dim]")
        return

    for row in rows:
        table.add_row(
            str(row["provider"]),
            str(row["request_count"]),
            str(row["input_tokens"]),
            str(row["output_tokens"]),
            f"${float(row['estimated_cost_usd']):.4f}",
            f"{float(row['avg_latency_ms']):.1f}",
        )
    console.print(table)


if __name__ == "__main__":
    app()

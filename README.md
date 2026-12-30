# mcpX — Universal LLM Gateway & MCP Memory Server

**mcpX** is an open-source, self-hosted, provider-independent **Universal LLM Gateway** and **Persistent Memory Server** built with Python, FastAPI, SQLAlchemy, and the official Python MCP SDK.

> **Backend Infrastructure Only**: mcpX is a backend server, CLI, MCP interface, and provider gateway. It does not include a web UI, frontend dashboard, or chat application.

---

## 1. The Problem mcpX Solves

AI providers (OpenAI, Anthropic, Google Gemini) operate with separate APIs, billing, rate limits, and conversation storage:
- Running out of quota or hitting an outage on one provider stalls your workflow even when another provider is available.
- Conversation history and memory are typically locked inside a single application or provider.

**mcpX solves this by providing:**
1. **Universal LLM Gateway**: One canonical interface across OpenAI, Anthropic Claude, and Google Gemini.
2. **Automatic Provider Failover**: Controlled, error-classified failover (e.g., `OpenAI -> Anthropic -> Gemini`) with bounded retries, exponential backoff + jitter, circuit breakers, and idempotency.
3. **Universal Memory**: Application-managed 4-tier memory (Short-term, Long-term, Episodic, Working) stored in your own database so conversations continue seamlessly across provider switches.
4. **MCP Integration**: Exposes 20 tools and 3 resources over local `stdio` and remote `Streamable HTTP` (`/mcp`).
5. **Self-Hosted Control**: You control your API keys, database, routing strategy, and deployment.

---

## 2. Features

- **Isolated Provider Adapters**: `AsyncOpenAI`, `AsyncAnthropic`, and `google-genai` (`client.aio`) behind a common `BaseProvider` interface.
- **5 Routing Strategies**: `priority`, `cheapest`, `fastest` (EMA latency), `manual`, and `capability`.
- **Automatic Failover Engine**: Separates recoverable errors (`QUOTA_EXHAUSTED`, `RATE_LIMITED`, `SERVER_ERROR`, `PROVIDER_UNAVAILABLE`, `TIMEOUT`, `NETWORK_ERROR`) from non-recoverable client/auth errors (`AUTH_FAILURE`, `INVALID_REQUEST`, `CONTEXT_EXCEEDED`, `UNSUPPORTED_MODEL`).
- **4-Tier Universal Memory**: Hybrid semantic + keyword retrieval, non-destructive rolling summarization, token-budgeted `ContextBuilder`, and strict `user_id` isolation.
- **Honest Usage & Budget Tracking**: Local token/latency/cost estimation and per-user monthly budget caps (never fabricates provider balances).
- **Cross-Platform CLI**: `mcpx setup | start | stop | status | providers | usage | mcp stdio`.

---

## 3. Architecture Diagram

```mermaid
flowchart TB
    CLI["CLI (Typer)"] --> Gateway
    MCP_L["Local MCP (stdio)"] --> MCP["MCP Server (MCPServer)"]
    MCP_R["Remote MCP (/mcp Streamable HTTP)"] --> Auth["Bearer Auth"] --> MCP
    HTTP["HTTP Clients (/v1/chat)"] --> Auth --> Gateway

    MCP --> Gateway["LLM Gateway & RequestManager"]
    MCP --> Memory["Universal Memory Engine"]
    MCP --> Router["Router & Usage Tracker"]

    Gateway --> Memory
    Gateway --> Router
    Gateway --> Failover["Failover Engine + Circuit Breakers"]

    Failover --> OpenAI["OpenAI Adapter"]
    Failover --> Anthropic["Anthropic Adapter"]
    Failover --> Gemini["Gemini Adapter"]

    Memory --> DB["SQLite (Local) / PostgreSQL + pgvector (Prod)"]
    Router --> DB
    Gateway --> DB
```

---

## 4. How mcpX Works

1. A request arrives via MCP (`ask_mcpx`), HTTP (`POST /v1/chat`), or CLI.
2. `RequestManager` enforces the user's local budget cap, resolves the canonical `conversation_id`, and checks `request_id` idempotency.
3. `ContextBuilder` loads recent messages, relevant long-term/episodic memories, rolling conversation summary, and active working task into a provider-independent `ContextPackage`.
4. `ProviderRouter` ranks eligible providers; `FailoverEngine` executes the request, failing over automatically on recoverable quota/service errors.
5. The assistant response is saved to the **same canonical conversation**, and usage/routing events are recorded.

---

## 5. Installation

### Windows (PowerShell)
```powershell
git clone https://github.com/USERNAME/mcpx.git
cd mcpx
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
mcpx setup
```

### Linux / macOS
```bash
git clone https://github.com/USERNAME/mcpx.git
cd mcpx
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
mcpx setup
```

### Docker (Recommended for Remote / Production)
```bash
cp .env.example .env
# Edit .env with MCPX_API_TOKEN, POSTGRES_PASSWORD, and your provider API keys
docker compose up -d --build
curl http://127.0.0.1:8080/health
```
See [docs/deployment.md](docs/deployment.md) for full VPS, HTTPS (Caddy), and backup instructions, or [docs/vercel-deployment.md](docs/vercel-deployment.md) to deploy as a remote HTTPS MCP server on **Vercel**.

---

## 6. API-Key Configuration

mcpX never stores raw API keys in the database. Keys are resolved in this order:
1. **Environment variables** (`.env` or shell): `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`.
2. **OS Keyring** (stored securely via `mcpx setup` using Windows Credential Manager, macOS Keychain, or Linux Secret Service).

---

## 7. MCP Integration

### Local Integration (`stdio`)
Run `mcpx mcp stdio` as a subprocess from compatible desktop clients.

**Claude Desktop** (`examples/claude_desktop_config.json`):
- **Windows**: `%APPDATA%\Claude\claude_desktop_config.json`
- **macOS**: `~/Library/Application Support/Claude/claude_desktop_config.json`

```json
{
  "mcpServers": {
    "mcpx": {
      "command": "/path/to/.venv/bin/mcpx",
      "args": ["mcp", "stdio"]
    }
  }
}
```
*(On Windows, point `command` to `.venv\Scripts\mcpx.exe`.)*

### Remote Integration (`Streamable HTTP`)
Start the server with `MCPX_API_TOKEN` set behind HTTPS (see [docs/deployment.md](docs/deployment.md)), then connect MCP clients to:
`https://your-domain.com/mcp` with `Authorization: Bearer <MCPX_API_TOKEN>` (see `examples/mcp_remote_config.json`).

### Critical ChatGPT & External Client Limitations
- When ChatGPT or Claude Desktop connects to mcpX via MCP, it can invoke mcpX's tools (`ask_mcpx`, memory tools, provider status tools) and use the returned output as context.
- **MCP does NOT** automatically intercept native chat messages sent to ChatGPT's/Claude's built-in model, read their hidden internal memory, or replace their native model.
- **Automatic failover (`OpenAI -> Anthropic -> Gemini`) applies strictly to requests routed through mcpX's gateway** (`ask_mcpx` or `POST /v1/chat`).
- mcpX does **not** bypass provider quotas or convert consumer subscriptions into API access; you must supply your own API keys.

---

## 8. Configuration Reference

- **Provider Priority**: `MCPX_PROVIDER_PRIORITY=openai,anthropic,gemini`
- **Routing Strategy**: `MCPX_ROUTING_STRATEGY=priority` (`priority | cheapest | fastest | manual | capability`)
- **Database**: `MCPX_DATABASE_URL=sqlite+aiosqlite:///...` (local default) or `postgresql+asyncpg://...` (production)
- **Failover**: `MCPX_MAX_RETRIES=2`, `MCPX_CIRCUIT_BREAKER_THRESHOLD=3`, `MCPX_CIRCUIT_BREAKER_COOLDOWN_SECONDS=60`

See `examples/mcpx.yaml` and `.env.example`.

---

## 9. CLI Reference

| Command | Description |
| :--- | :--- |
| `mcpx setup` | Initialize database and store provider API keys in OS keyring |
| `mcpx start [--daemon]` | Start the FastAPI + Streamable HTTP MCP server |
| `mcpx stop` | Stop a background daemon server |
| `mcpx status` | Check server health, database connectivity, and configured providers |
| `mcpx providers` | Show routing priority, credential status, and default models |
| `mcpx usage [--days 30]` | View locally tracked tokens, latency, and estimated USD spend |
| `mcpx mcp stdio` | Run the MCP server over local `stdio` transport |

---

## 10. Security

- API keys are stored in OS keyring or environment variables — never in SQLite/PostgreSQL or committed to git.
- All logs and MCP error outputs pass through `SecretRedactingFilter`.
- Remote HTTP/MCP endpoints enforce constant-time `BearerAuthMiddleware` when `MCPX_API_TOKEN` is set.
- All database queries enforce strict `user_id` isolation.

---

## 11. Troubleshooting

- **OS Keyring unavailable in headless Linux/containers**: Set `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY` in `.env` or container environment variables.
- **401 Unauthorized on `/mcp` or `/v1/chat`**: Ensure `Authorization: Bearer <MCPX_API_TOKEN>` matches `MCPX_API_TOKEN`.
- **Database migrations**: Run `alembic upgrade head` or `mcpx setup`.

---

## 12. Contributing & Roadmap

1. Fork the repository and create a feature branch.
2. Run `pytest -v`, `ruff check mcpx tests`, and `mypy mcpx`.
3. See [docs/development-roadmap.md](docs/development-roadmap.md) and [docs/architecture.md](docs/architecture.md) for architecture details.

Licensed under the [MIT License](LICENSE).

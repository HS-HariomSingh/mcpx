# mcpX Architecture

## 1. Overview

**mcpX** is a self-hosted, provider-independent Universal LLM Gateway and Persistent Memory Server. It provides:

1. **Universal LLM Gateway**: A unified async interface (`generate`, `stream`, `get_models`, `health_check`) across OpenAI, Anthropic Claude, and Google Gemini, extensible to additional providers.
2. **Automatic Provider Failover**: Controlled, error-classified failover (e.g., `OpenAI -> Claude -> Gemini`) with bounded retries, exponential backoff + jitter, circuit breakers, and idempotency protection.
3. **Universal Memory Engine**: Canonical, provider-independent conversation history and 4-tier memory (Short-term, Long-term, Episodic, Working) stored in mcpX's own database so switching providers mid-conversation preserves full context.
4. **MCP Server**: Built with the official Python MCP SDK (`FastMCP`), supporting local `stdio` transport (Claude Desktop, local IDEs) and remote `Streamable HTTP` transport with authentication.
5. **Usage & Routing Manager**: Token/latency/error tracking, configurable cost estimation, budget guardrails, and multiple routing strategies (priority, cheapest, fastest, manual, capability-aware).
6. **CLI & Server Operations**: Typer-based CLI (`mcpx setup|start|stop|status|providers|usage`) for local and server management.

> [!IMPORTANT]
> **Scope & Honest Limitations**
> - mcpX is strictly backend infrastructure (server, CLI, MCP interface, provider gateway). There is no web UI, frontend dashboard, or chat app.
> - Connecting an external application (such as ChatGPT or Claude Desktop) via MCP allows that client to invoke mcpX's tools (`ask_mcpx`, memory tools, provider status tools). MCP does **not** intercept the external app's native chat messages, read its hidden internal state, or replace its built-in model. Automatic failover applies strictly to requests routed through mcpX's gateway.
> - mcpX does **not** bypass provider quotas or convert consumer subscriptions into API access. Users supply their own API keys.
> - Provider balances/remaining credits are **never fabricated**. Where an API does not expose remaining balance, mcpX clearly distinguishes confirmed quota exhaustion errors from locally tracked estimated usage and user-configured budget limits.

---

## 2. High-Level System Architecture

```mermaid
flowchart TB
    subgraph Clients["External Clients & Interfaces"]
        CLI["CLI (Typer)\nmcpx setup/start/status/usage"]
        MCP_Local["Local MCP Clients\n(Claude Desktop, IDEs via stdio)"]
        MCP_Remote["Remote MCP Clients\n(ChatGPT, Remote Agents via Streamable HTTP)"]
        HTTP_Client["Gateway API Clients\n(FastAPI HTTP / REST)"]
    end

    subgraph Server["mcpX Core Server (Python 3.12+ / FastAPI)"]
        Auth["Auth & Rate Limiter\n(Bearer / OAuth2 / User Isolation)"]
        MCP["MCP Server (FastMCP)\nTools & Resources"]
        Gateway["LLM Gateway\nRequest Manager & Normalizer"]
        Router["Routing & Usage Manager\nPriority / Cost / Latency / Budget"]
        Failover["Failover Engine\nError Classifier, Retries, Circuit Breaker"]
        Memory["Universal Memory Engine\nContext Builder, Retrieval, Summarizer"]
    end

    subgraph Adapters["Provider Adapters (Isolated)"]
        OpenAI["OpenAI Adapter\n(AsyncOpenAI)"]
        Anthropic["Anthropic Adapter\n(AsyncAnthropic)"]
        Gemini["Gemini Adapter\n(google-genai aio)"]
    end

    subgraph Storage["Persistence & Caching"]
        DB["SQLite (Local Default)\nor PostgreSQL + pgvector (Prod)"]
        Secrets["OS Keyring (Local)\nor Encrypted Env / Secret Store"]
        Redis["Redis (Optional)\nRate Limits, Cache, Circuit State"]
    end

    CLI --> Gateway
    CLI --> Router
    CLI --> Secrets
    MCP_Local --> MCP
    MCP_Remote --> Auth --> MCP
    HTTP_Client --> Auth --> Gateway

    MCP --> Gateway
    MCP --> Memory
    MCP --> Router

    Gateway --> Memory
    Gateway --> Router
    Gateway --> Failover
    Failover --> OpenAI
    Failover --> Anthropic
    Failover --> Gemini

    Memory --> DB
    Router --> DB
    Gateway --> DB
    Failover --> Redis
    OpenAI --> Secrets
    Anthropic --> Secrets
    Gemini --> Secrets
```

---

## 3. Core Modules & Separation of Concerns

| Module | Package Path | Primary Responsibility |
| :--- | :--- | :--- |
| **LLM Gateway** | `mcpx/gateway/` | Request lifecycle orchestration, canonical request/response normalization, streaming coordination, idempotency keys. |
| **Provider Adapters** | `mcpx/providers/` | Isolated SDK wrappers (`openai.py`, `anthropic.py`, `gemini.py`), `BaseProvider` ABC, provider registry, error mapping. |
| **Universal Memory** | `mcpx/memory/` | 4-tier memory management, hybrid retrieval, embeddings, summarization, context window budgeting, provider context formatting. |
| **MCP Server** | `mcpx/mcp/` | `FastMCP` server, Pydantic-validated tools & resources, `stdio` & `Streamable HTTP` transports, auth & user isolation. |
| **Usage & Routing** | `mcpx/usage/` | Token/cost/latency tracking, configurable pricing tables, budget enforcement, routing strategies, provider health scores. |
| **Database Layer** | `mcpx/database/` | Async SQLAlchemy 2.0 ORM models, Alembic migrations, repository pattern, SQLite & PostgreSQL/pgvector backends. |
| **Configuration & Secrets** | `mcpx/config/` | Pydantic `BaseSettings` config, OS keyring integration (`keyring`) for local secrets, redacting logger. |
| **CLI & Entrypoints** | `mcpx/cli.py`, `mcpx/main.py` | Typer CLI commands, FastAPI ASGI app factory, process lifecycle management. |

---

## 4. Proposed Folder Structure

```text
mcpx/
├── mcpx/
│   ├── __init__.py
│   ├── cli.py                      # Typer CLI (setup, start, stop, status, providers, usage)
│   ├── main.py                     # FastAPI app + mounted Streamable HTTP MCP + lifespan
│   ├── config/
│   │   ├── __init__.py
│   │   ├── settings.py             # Pydantic BaseSettings & YAML/TOML config loader
│   │   ├── secrets.py              # OS keyring / encrypted secret store / env fallback
│   │   └── logging.py              # Structured logging with API-key redaction filter
│   ├── database/
│   │   ├── __init__.py
│   │   ├── connection.py           # Async engine/session factory (SQLite & PostgreSQL)
│   │   ├── models.py               # SQLAlchemy 2.0 ORM models
│   │   ├── migrations/             # Alembic environment and versions
│   │   └── repositories/
│   │       ├── __init__.py
│   │       ├── users.py
│   │       ├── conversations.py
│   │       ├── memories.py
│   │       ├── tasks.py
│   │       └── usage.py
│   ├── providers/
│   │   ├── __init__.py
│   │   ├── base.py                 # BaseProvider ABC, canonical DTOs, ErrorCategory enum
│   │   ├── registry.py             # Dynamic provider registration & lookup
│   │   ├── openai.py               # OpenAI adapter (AsyncOpenAI)
│   │   ├── anthropic.py            # Anthropic adapter (AsyncAnthropic)
│   │   └── gemini.py               # Google Gemini adapter (google-genai client.aio)
│   ├── gateway/
│   │   ├── __init__.py
│   │   ├── request_manager.py      # End-to-end request lifecycle + memory + persistence
│   │   ├── router.py               # Routing strategies (priority, cheapest, fastest, manual, capability)
│   │   ├── failover.py             # Error classification, retry/backoff, circuit breaker, fallback loop
│   │   └── response_normalizer.py  # Canonical response & streaming chunk normalization
│   ├── memory/
│   │   ├── __init__.py
│   │   ├── manager.py              # High-level memory CRUD & user isolation enforcement
│   │   ├── retrieval.py            # Hybrid search (recency + vector/FTS + episodic + task)
│   │   ├── embeddings.py           # Pluggable embedding providers (local/API/fallback)
│   │   ├── summarizer.py           # Non-destructive conversation summarization
│   │   └── context_builder.py      # Token budgeting + provider-specific context formatters
│   ├── mcp/
│   │   ├── __init__.py
│   │   ├── server.py               # FastMCP instance, stdio & streamable-http runners
│   │   ├── tools.py                # Conversation, Memory, Provider, Gateway, Task MCP tools
│   │   ├── resources.py            # Authorized MCP resources (profile, metadata, memories)
│   │   └── auth.py                 # Token/OAuth verification & user_id context binding
│   └── usage/
│       ├── __init__.py
│       ├── tracker.py              # Usage, latency, and routing event recorder
│       ├── pricing.py              # Configurable model pricing table & cost estimator
│       └── budget.py               # User spending limits & enforcement
├── tests/
│   ├── conftest.py
│   ├── unit/
│   ├── integration/
│   └── mcp/
├── docs/
│   ├── architecture.md
│   ├── database-design.md
│   ├── provider-interface.md
│   ├── failover-design.md
│   ├── memory-design.md
│   ├── mcp-design.md
│   └── development-roadmap.md
├── examples/
│   ├── claude_desktop_config.json
│   ├── mcp_remote_config.json
│   └── mcpx.yaml
├── scripts/
├── .env.example
├── .gitignore
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
├── alembic.ini
├── README.md
└── LICENSE
```

---

## 5. End-to-End Request Lifecycle

1. **Ingress**: Request arrives via MCP tool (`ask_mcpx`), HTTP gateway endpoint, or CLI.
2. **Auth & Validation**: Authenticate caller, resolve `user_id`, validate input schema and rate limits, check/assign `request_id` (idempotency key).
3. **Context Assembly (Universal Memory)**:
   - Load or create canonical `conversation_id` owned by `user_id`.
   - Persist incoming user message to `messages` table (canonical source of truth).
   - Run hybrid retrieval: recent messages, conversation summary, semantic/keyword long-term memories, episodic events, and active working task.
   - Build provider-independent `ContextPackage`.
4. **Provider Selection (Router & Budget)**:
   - Check user budget limits.
   - Rank eligible, healthy (circuit-closed) providers according to configured routing strategy (`priority`, `cheapest`, `fastest`, `manual`, `capability`).
5. **Execution & Failover Loop**:
   - Format `ContextPackage` for the target provider (OpenAI / Anthropic / Gemini).
   - Execute `provider.generate()` or `provider.stream()` with configured timeout.
   - On error: classify via `provider.classify_error()`.
     - Non-recoverable (invalid key, malformed request, context-too-long, unsupported model): abort or handle without blind failover.
     - Transient (rate limit, 5xx, network timeout): bounded retry with exponential backoff + jitter; if exhausted, record failure, update circuit breaker, and fail over to next eligible provider.
     - Quota exhausted: mark provider cooldown/open circuit, immediately fail over to next eligible provider.
6. **Persistence & Response**:
   - Normalize response (`NormalizedResponse`).
   - Save assistant message (and any tool calls/results) to the **same** canonical `conversation_id` (idempotently, preventing duplicates).
   - Record `provider_usage` (tokens, latency, estimated cost) and any `routing_events` (failover switches).
   - Return normalized response to caller.

---

## 6. Local & Remote Deployment Design

### Local Installation (Windows, Linux, macOS)
- Installed via `pip install -e .` or `pipx` / `uv` inside Python 3.12+.
- API keys stored in OS Credential Store via `keyring` (Windows Credential Manager, macOS Keychain, Linux Secret Service) with `.env` fallback for headless environments.
- SQLite database at `~/.mcpx/mcpx.db` (or configurable path).
- Local MCP clients connect via `mcpx mcp stdio` (invoked as a subprocess by Claude Desktop / Cursor / etc.).
- Local HTTP server runs on `127.0.0.1:8080` via `mcpx start`.

### Remote Deployment (Docker / VPS)
- Containerized with multi-stage `Dockerfile` (non-root user) and `docker-compose.yml` (mcpX server + PostgreSQL with `pgvector` + optional Redis).
- Reverse proxy (Caddy or Nginx) terminates TLS (`https://your-domain.com/mcp` and `/v1/...`).
- Remote MCP clients authenticate via Bearer token / OAuth2 JWT mapped to `user_id` for strict multi-user data isolation.
- Health check endpoint (`/health`) reports server, DB, and provider circuit states without exposing secrets.

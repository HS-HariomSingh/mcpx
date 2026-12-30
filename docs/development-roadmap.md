# mcpX Development Roadmap & Risk Analysis

## 1. Phased Implementation Plan

| Phase | Name | Key Deliverables | Verification Gate |
| :--- | :--- | :--- | :--- |
| **Phase 0** | **Research & Architecture** *(Current)* | `docs/*.md` (architecture, DB, provider interface, failover, memory, MCP, roadmap) | User approval of Phase 0 design |
| **Phase 1** | **Backend Foundation** | `pyproject.toml`, settings, secret store, redacting logging, SQLAlchemy 2.0 models, Alembic migrations, repositories, FastAPI `/health`, Typer CLI skeleton | Unit tests for config, DB CRUD, user isolation, CLI `--help` & health check |
| **Phase 2** | **Provider Adapters** | `BaseProvider`, `ProviderRegistry`, `openai.py`, `anthropic.py`, `gemini.py`, normalized DTOs, error classification | Mocked unit tests for success, streaming, auth error, 429 rate limit vs quota, timeout, 5xx |
| **Phase 3** | **LLM Gateway** | `RequestManager`, `Router`, `ResponseNormalizer`, model selection, streaming, usage extraction | Unit & integration tests for gateway routing & response normalization |
| **Phase 4** | **Automatic Failover** | `FailoverEngine`, exponential backoff + jitter, `CircuitBreaker`, idempotency checks, `routing_events` & `provider_usage` tracking | Verified `OpenAI -> Claude -> Gemini` failover under mocked quota/5xx failures, no duplicate messages |
| **Phase 5** | **Universal Memory** | `MemoryManager`, `HybridRetriever`, `Summarizer`, `ContextBuilder`, provider-specific formatters, token budgeting | Cross-provider continuity test (`OpenAI -> Anthropic -> Gemini` on same `conversation_id`) |
| **Phase 6** | **MCP Server** | `FastMCP` server (`stdio` + `Streamable HTTP`), all 20 MCP tools, 3 MCP resources, Bearer/OAuth auth & user isolation | MCP Inspector & `pytest` MCP suite testing tool discovery, schemas, auth, and isolation |
| **Phase 7** | **Local Installation** | `mcpx setup/start/stop/status/providers/usage`, Windows/Linux/macOS keyring & SQLite setup, example Claude Desktop config | End-to-end local CLI tests on Windows (plus Linux/macOS compatibility checks) |
| **Phase 8** | **Remote Deployment** | `Dockerfile`, `docker-compose.yml` (App + Postgres/pgvector + Redis), TLS/reverse proxy docs, backup/restore scripts | Docker build, compose health check, authenticated remote Streamable HTTP test |
| **Phase 9** | **Advanced Features** | Cost-aware & capability-aware routing, budget enforcement, EMA latency scoring, advanced context compression | Unit/integration tests for budget caps, cheapest/fastest routing |
| **Phase 10** | **Final Quality & Release** | Full test suite, Ruff/Mypy/Bandit checks, GitHub Actions CI, complete `README.md`, `LICENSE`, release packaging | All tests green, CI passing, clean install verification |

---

## 2. Technical Risks & Recommended Solutions

| Risk | Impact | Recommended Mitigation |
| :--- | :--- | :--- |
| **1. SDK Built-in Retries Interfering with Failover** | Official `openai` and `anthropic` SDKs default to `max_retries=2`, causing hidden delays before mcpX's failover engine sees errors. | Explicitly initialize SDK clients with `max_retries=0` so mcpX's `FailoverEngine` owns all retry, backoff, and circuit-breaker decisions. |
| **2. Distinguishing Rate Limits vs. Quota Exhaustion (HTTP 429)** | Blindly retrying `insufficient_quota` wastes time; failing over on a brief burst without backoff may thrash providers. | Inspect provider error codes/messages (`insufficient_quota`, `credit_balance`, `RESOURCE_EXHAUSTED`) to separate `QUOTA_EXHAUSTED` (immediate failover + circuit open) from `RATE_LIMITED` (bounded retry or failover). |
| **3. Non-Idempotent Tool Calls During Failover** | Replaying a partially executed or tool-calling turn to a second provider can duplicate side effects or corrupt conversation order. | Attach `request_id` idempotency keys, enforce DB unique constraint `(conversation_id, request_id, role)`, and disallow mid-stream failover once output/tool calls have been committed. |
| **4. Provider Format Divergence** | Anthropic requires top-level `system` and alternating `user`/`assistant` turns; Gemini uses `"model"` role and `system_instruction`; OpenAI uses `system` messages. | Maintain a neutral `ContextPackage` in `mcpx/memory/` and isolate provider formatting inside each adapter's `format_messages()`. |
| **5. `google-genai` Async Streaming Quirks** | `client.aio.models.generate_content_stream(...)` returns a coroutine that must be `await`ed before `async for`. | Encapsulate inside `gemini.py` with dedicated mocked unit tests covering both `generate` and `stream`. |
| **6. SQLite vs. PostgreSQL Vector Search Parity** | SQLite lacks native `pgvector` HNSW indexes, which could break local installs if code assumes Postgres-only SQL. | Abstract vector/hybrid retrieval behind `MemoryRepository`: use `pgvector` on Postgres and FTS5 + Python cosine similarity fallback on SQLite. |
| **7. Secret Leakage in Logs or MCP Outputs** | API keys could leak via exception tracebacks, HTTP debug logs, or MCP tool error strings. | Store secrets in OS keyring/env only, install a regex-redacting `logging.Filter` globally, and sanitize all MCP error responses. |
| **8. Misconceptions About External App Integration** | Users may expect MCP to hijack ChatGPT's native model or bypass consumer subscription limits. | Document clearly in `README.md` and `docs/mcp-design.md` that failover only applies to requests routed through mcpX's gateway (`ask_mcpx` / REST API). |

# mcpX MCP Server Design

## 1. Overview & Transports

Built using the official Python MCP SDK (`mcp.server.fastmcp.FastMCP`), the MCP server is a thin integration layer that delegates all business logic to mcpX's backend services (`RequestManager`, `MemoryManager`, `Router`, `UsageTracker`).

### Supported Transports
1. **Local `stdio` Transport**:
   - Command: `mcpx mcp stdio` (or `python -m mcpx.mcp.server`).
   - Used by local desktop clients (Claude Desktop, Cursor, VS Code MCP, MCP Inspector).
   - Binds to the local user (`local_default`) configured in local settings/keyring.
2. **Remote `Streamable HTTP` Transport**:
   - Mounted into FastAPI at `/mcp` via `mcp.streamable_http_app()`.
   - Used by remote MCP clients (ChatGPT remote MCP connectors, cloud agents).
   - Protected by Bearer token / OAuth2 JWT middleware (`mcpx/mcp/auth.py`), resolving `user_id` per request for strict multi-user isolation.

> [!NOTE]
> **Critical Integration Limitation (ChatGPT & External Apps)**
> External apps connected via MCP can invoke mcpX's tools (`ask_mcpx`, memory tools, provider status tools) and use returned results as context. However, MCP does **not** intercept native chat messages sent directly to ChatGPT's or Claude Desktop's built-in UI model, nor does it read their hidden internal memory. Automatic failover applies only to requests sent through mcpX's gateway (`ask_mcpx` or mcpX HTTP API).

---

## 2. MCP Tools Specification

All tools use Pydantic-validated input/output schemas, enforce `user_id` authorization, and **never** include API keys or raw secrets in responses.

### A. Conversation Tools
| Tool Name | Key Inputs | Output |
| :--- | :--- | :--- |
| `get_conversation` | `conversation_id: str`, `include_summary: bool = True` | Conversation metadata, active provider/model, summary, message count. |
| `get_recent_messages` | `conversation_id: str`, `limit: int = 20` | Ordered list of recent `CanonicalMessage` records (including tool calls/results). |
| `search_conversation` | `query: str`, `conversation_id: str \| None`, `limit: int = 10` | Matching message excerpts with `conversation_id`, `sequence_num`, and timestamps. |
| `save_message` | `conversation_id: str`, `role: str`, `content: str`, `metadata: dict \| None` | Saved `message_id` and `sequence_num`. |
| `get_session_context` | `conversation_id: str`, `query: str \| None` | Full provider-independent `ContextPackage` summary (messages, memories, active task). |

### B. Memory Tools
| Tool Name | Key Inputs | Output |
| :--- | :--- | :--- |
| `search_memory` | `query: str`, `memory_type: str \| None`, `limit: int = 10` | Ranked matching memories with scores and metadata. |
| `get_user_memory` | `memory_type: str \| None`, `limit: int = 50` | List of user's stored memories (scoped strictly to authenticated `user_id`). |
| `save_conversation_memory` | `content: str`, `memory_type: str = "long_term"`, `conversation_id: str \| None`, `importance: float = 0.5` | Created `memory_id` and status. |
| `update_memory` | `memory_id: str`, `content: str \| None`, `importance: float \| None` | Updated memory record. |
| `delete_memory` | `memory_id: str`, `hard_delete: bool = False` | Deletion confirmation. |
| `retrieve_relevant_memory` | `query: str`, `conversation_id: str \| None`, `max_tokens: int = 1500` | Hybrid-retrieved memories formatted for prompt injection. |

### C. Provider Tools
| Tool Name | Key Inputs | Output |
| :--- | :--- | :--- |
| `get_provider_status` | *(none)* | Per-provider configured status, circuit breaker state (`closed`/`open`/`half_open`), last error category (sanitized). |
| `get_available_models` | `provider: str \| None` | Available models, context limits, and capability flags. |
| `get_usage_stats` | `days: int = 30`, `provider: str \| None` | Token counts, estimated cost (USD), average latency, and failover count (clearly labeled as local estimates). |
| `request_provider_switch` | `conversation_id: str`, `provider: str`, `model: str \| None` | Updates conversation's preferred `active_provider`/`active_model` while preserving canonical context. |

### D. Gateway Tools
| Tool Name | Key Inputs | Output |
| :--- | :--- | :--- |
| `ask_mcpx` | `prompt: str`, `conversation_id: str \| None`, `provider: str \| None`, `model: str \| None`, `strategy: str \| None` | `NormalizedResponse` (`content`, `provider`, `model`, `conversation_id`, `usage`, `failover_occurred`). |
| `get_routing_status` | *(none)* | Active routing strategy, provider priority order, recent `routing_events`. |
| `get_provider_health` | `provider: str \| None` | Live or cached health check result and EMA latency. |

### E. Task (Working Memory) Tools
| Tool Name | Key Inputs | Output |
| :--- | :--- | :--- |
| `get_active_task` | `conversation_id: str \| None` | Active task title, objective, status, and intermediate results. |
| `update_active_task` | `task_id: str \| None`, `conversation_id: str \| None`, `title: str \| None`, `status: str \| None`, `objective: str \| None`, `intermediate_results: dict \| None` | Created or updated `ActiveTask` record. |

---

## 3. MCP Resources

| Resource URI | Description |
| :--- | :--- |
| `mcpx://user/profile` | Authenticated user's display name, active routing preferences, and budget cap (no secrets). |
| `mcpx://conversations/{conversation_id}` | Read-only canonical conversation metadata and latest summary. |
| `mcpx://memories/{memory_type}` | Read-only view of user's memories filtered by type (`long_term`, `episodic`, `working`). |

---

## 4. Authentication & Security

- **Remote `Streamable HTTP`**: Requires `Authorization: Bearer <token>` (or OAuth2 access token). Middleware validates token signature/lookup and injects `user_id` into request context.
- **Authorization**: Every tool/resource checks `user_id` ownership before reading or mutating any conversation, memory, or task.
- **Secret Redaction**: Logging and error serializers strip `sk-...`, `AIza...`, `sk-ant-...`, and Bearer tokens before writing logs or returning MCP error payloads.

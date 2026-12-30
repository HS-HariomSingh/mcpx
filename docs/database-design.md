# mcpX Database Design

## 1. Storage Backends & Portability

mcpX uses **SQLAlchemy 2.0 (async)** + **Alembic** to support two first-class backends:

1. **SQLite (`sqlite+aiosqlite`)** — Default for local installation. Zero external services. Uses FTS5 virtual tables (or application-level cosine similarity over JSON/BLOB embeddings) for semantic/hybrid search.
2. **PostgreSQL (`postgresql+asyncpg`) + `pgvector`** — Production/remote multi-user deployment. Uses native `VECTOR(dimensions)` column and HNSW/IVFFlat index for fast semantic retrieval.

All tables enforce **user-level isolation** (`user_id` foreign key + mandatory `user_id` predicate in every repository query).

---

## 2. Entity-Relationship Diagram

```mermaid
erDiagram
    users ||--o{ conversations : owns
    users ||--o{ memories : owns
    users ||--o{ active_tasks : owns
    users ||--o{ provider_configs : configures
    users ||--o{ provider_usage : incurs
    users ||--o{ routing_events : triggers

    conversations ||--o{ messages : contains
    conversations ||--o{ conversation_events : logs
    conversations ||--o{ conversation_summaries : summarizes
    conversations ||--o{ active_tasks : tracks

    users {
        string id PK
        string external_subject UK
        string display_name
        float monthly_budget_usd
        datetime created_at
        datetime updated_at
    }

    conversations {
        string id PK
        string user_id FK
        string title
        string active_provider
        string active_model
        datetime created_at
        datetime updated_at
    }

    messages {
        string id PK
        string conversation_id FK
        string user_id FK
        int sequence_num
        string role
        text content
        json tool_calls_json
        string tool_call_id
        string provider
        string model
        string request_id
        int input_tokens
        int output_tokens
        datetime created_at
    }

    memories {
        string id PK
        string user_id FK
        string conversation_id FK
        string memory_type
        string scope
        text content
        json metadata_json
        float importance
        vector embedding
        bool is_deleted
        datetime created_at
        datetime updated_at
    }

    conversation_events {
        string id PK
        string conversation_id FK
        string user_id FK
        string event_type
        text description
        json payload_json
        datetime created_at
    }

    conversation_summaries {
        string id PK
        string conversation_id FK
        string user_id FK
        text summary_text
        int covered_until_seq
        string generated_by_provider
        datetime created_at
    }

    active_tasks {
        string id PK
        string user_id FK
        string conversation_id FK
        string title
        string status
        text objective
        json intermediate_results_json
        datetime updated_at
    }

    provider_configs {
        string id PK
        string user_id FK
        string provider_name
        int priority
        bool enabled
        string default_model
        json settings_json
        datetime updated_at
    }

    provider_usage {
        string id PK
        string user_id FK
        string conversation_id FK
        string request_id
        string provider
        string model
        int input_tokens
        int output_tokens
        float estimated_cost_usd
        float latency_ms
        string status
        datetime created_at
    }

    routing_events {
        string id PK
        string user_id FK
        string request_id
        string from_provider
        string to_provider
        string error_category
        string reason
        int attempt_number
        datetime created_at
    }
```

---

## 3. Table Specifications & Indexes

### `users`
- `id` (`String(36)` UUID PK)
- `external_subject` (`String(255)`, unique, indexed — maps to OAuth/token subject or `"local_default"`)
- `display_name` (`String(255)`)
- `monthly_budget_usd` (`Float`, nullable — `None` means no local budget cap)
- `is_active` (`Boolean`, default `True`)
- `created_at`, `updated_at` (`DateTime(timezone=True)`)

### `conversations`
- `id` (`String(36)` UUID PK)
- `user_id` (`String(36)` FK -> `users.id`, indexed)
- `title` (`String(500)`, nullable)
- `active_provider` (`String(64)`, nullable)
- `active_model` (`String(128)`, nullable)
- `metadata_json` (`JSON`, default `{}`)
- `created_at`, `updated_at`
- **Index**: `(user_id, updated_at DESC)`

### `messages`
- `id` (`String(36)` UUID PK)
- `conversation_id` (`String(36)` FK -> `conversations.id`, indexed)
- `user_id` (`String(36)` FK -> `users.id`, indexed)
- `sequence_num` (`Integer`, monotonically increasing per conversation)
- `role` (`String(32)` — `"system" | "user" | "assistant" | "tool"`)
- `content` (`Text`)
- `tool_calls_json` (`JSON`, nullable — structured tool calls)
- `tool_call_id` (`String(128)`, nullable — for `role="tool"` results)
- `provider` (`String(64)`, nullable — provider that generated this message)
- `model` (`String(128)`, nullable)
- `request_id` (`String(64)`, nullable — idempotency key)
- `input_tokens`, `output_tokens` (`Integer`, default `0`)
- `created_at`
- **Unique Constraints**:
  - `(conversation_id, sequence_num)` — guarantees strict canonical message ordering.
  - `(conversation_id, request_id, role)` (partial/nullable where `request_id IS NOT NULL`) — prevents duplicate assistant messages during failover/retries.
- **Index**: `(conversation_id, sequence_num ASC)`

### `memories`
- `id` (`String(36)` UUID PK)
- `user_id` (`String(36)` FK -> `users.id`, indexed)
- `conversation_id` (`String(36)` FK -> `conversations.id`, nullable, indexed)
- `memory_type` (`String(32)` — `"long_term" | "episodic" | "working"`)
- `scope` (`String(64)`, default `"user"` — `"user" | "conversation" | "project"`)
- `content` (`Text`)
- `metadata_json` (`JSON`, default `{}`)
- `importance` (`Float`, default `0.5`, range `0.0..1.0`)
- `embedding` (`Vector(1536)` on PostgreSQL / `JSON` float list on SQLite, nullable)
- `is_deleted` (`Boolean`, default `False` — supports soft delete and hard purge)
- `created_at`, `updated_at`
- **Indexes**: `(user_id, memory_type, is_deleted)`, `(user_id, updated_at DESC)`

### `conversation_events`
- Stores episodic milestones, provider switches visible to memory, decisions, and tool-execution summaries.
- `id`, `conversation_id`, `user_id`, `event_type` (`String(64)`), `description` (`Text`), `payload_json` (`JSON`), `created_at`.
- **Index**: `(user_id, conversation_id, created_at DESC)`

### `conversation_summaries`
- Non-destructive rolling summaries of older message ranges. **Original `messages` are never deleted.**
- `id`, `conversation_id`, `user_id`, `summary_text` (`Text`), `covered_until_seq` (`Integer`), `generated_by_provider` (`String(64)`), `created_at`.
- **Index**: `(conversation_id, covered_until_seq DESC)`

### `active_tasks`
- Working memory for active objectives and intermediate state.
- `id`, `user_id`, `conversation_id` (nullable), `title` (`String(255)`), `status` (`String(32)` — `"pending" | "in_progress" | "blocked" | "completed"`), `objective` (`Text`), `intermediate_results_json` (`JSON`), `created_at`, `updated_at`.
- **Index**: `(user_id, status)`

### `provider_configs`
- Per-user routing priority, enabled flags, and default models (**never stores raw API keys**).
- `id`, `user_id`, `provider_name`, `priority` (`Integer`), `enabled` (`Boolean`), `default_model` (`String(128)`), `settings_json` (`JSON`), `updated_at`.
- **Unique Constraint**: `(user_id, provider_name)`

### `provider_usage`
- Immutable usage ledger for cost estimation, latency, and health analytics.
- `id`, `user_id`, `conversation_id` (nullable), `request_id` (`String(64)`), `provider`, `model`, `input_tokens`, `output_tokens`, `estimated_cost_usd` (`Float`), `latency_ms` (`Float`), `status` (`String(32)` — `"success" | "error"`), `created_at`.
- **Indexes**: `(user_id, created_at DESC)`, `(provider, created_at DESC)`

### `routing_events`
- Audit trail of failovers and routing decisions.
- `id`, `user_id`, `request_id`, `from_provider`, `to_provider`, `error_category`, `reason` (`Text`), `attempt_number` (`Integer`), `created_at`.
- **Index**: `(user_id, created_at DESC)`

---

## 4. Security & Data Isolation

- **No Secrets in DB**: API keys live in OS Keyring (local) or environment/secret manager (remote), never in `provider_configs`.
- **Mandatory `user_id` Scoping**: Every repository method takes `user_id: str` as its first argument; cross-user queries are structurally impossible.
- **Secure Deletion**: `delete_memory(..., hard_delete=True)` permanently removes rows and embeddings; `purge_user_data(user_id)` cascades across all tables.
- **Backup & Recovery**: SQLite supports online backup via `sqlite3.Connection.backup()`; PostgreSQL uses `pg_dump`.

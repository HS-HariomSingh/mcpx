# mcpX Universal Memory Engine Design

## 1. Core Principle

The canonical conversation state and memory live **inside mcpX's database**, never inside a provider's proprietary thread/assistant state. If a conversation starts on OpenAI, fails over to Anthropic Claude, and later continues on Google Gemini, mcpX reconstructs the exact context package from its canonical store and formats it for whichever provider is selected next.

---

## 2. Four Memory Categories

| Category | Storage Table(s) | Lifecycle & Purpose |
| :--- | :--- | :--- |
| **1. Short-Term Memory** | `messages` | Recent ordered messages (`sequence_num`) + structured `tool_calls` and `tool` results in the active conversation. |
| **2. Long-Term Memory** | `memories` (`memory_type="long_term"`) | Persistent user preferences, facts, and explicitly approved information across conversations. |
| **3. Episodic Memory** | `conversation_events`, `memories` (`memory_type="episodic"`), `conversation_summaries` | Historical decisions, past conversation summaries, and notable interaction events. |
| **4. Working Memory** | `active_tasks` | Current task objective, status (`pending`/`in_progress`/`blocked`/`completed`), and intermediate results. |

---

## 3. Hybrid Retrieval & Context Assembly Pipeline

For every gateway request (`ask_mcpx` or `/v1/chat`), the Memory Engine executes this 13-step pipeline:

```mermaid
flowchart LR
    A["1. Identify user_id & conversation_id"] --> B["2. Save incoming user message"]
    B --> C["3. Load recent messages (short-term)"]
    B --> D["4. Load latest conversation summary"]
    B --> E["5. Hybrid search long-term & episodic memories"]
    B --> F["6. Load active working task & recent tool results"]
    C & D & E & F --> G["7. Build provider-independent ContextPackage"]
    G --> H["8. Apply token budget & context-window management"]
    H --> I["9. Format for selected provider (OpenAI / Anthropic / Gemini)"]
    I --> J["10. Execute via Gateway + Failover"]
    J --> K["11. Save assistant response to same conversation_id"]
    K --> L["12. Async check: trigger non-destructive summarization if threshold met"]
```

### Hybrid Search Scoring
When retrieving long-term and episodic memories for a query:
1. **Vector Similarity** (when embeddings are enabled): Cosine similarity via `pgvector` (PostgreSQL) or in-memory NumPy/Python cosine over recent user memories (SQLite).
2. **Keyword / Full-Text Fallback**: SQLite FTS5 or normalized token overlap when embeddings are disabled or unavailable (so memory search works offline with zero extra API keys).
3. **Recency & Importance Boost**: Combined score = `0.6 * semantic_score + 0.25 * importance + 0.15 * recency_decay`.

---

## 4. Context-Window Management & Non-Destructive Summarization

- **Token Budgeting**:
  - Target model's `max_context_tokens` is looked up from `ProviderCapabilities`.
  - Reserve `max_output_tokens` (e.g., 4096).
  - Allocate remaining input budget:
    1. System instructions + Active Working Task (pinned, ~10% max)
    2. Retrieved Long-Term & Episodic Memories (~15% max)
    3. Latest `conversation_summaries` entry (~15% max)
    4. Recent `messages` in reverse-chronological fill up to remaining ~60% budget, then ordered ascending by `sequence_num`.
- **Provider-Specific Context Formatting**:
  - `ContextPackage` holds neutral `system_blocks`, `memory_context`, `summary_context`, `task_context`, and `recent_messages`.
  - Each adapter's `format_messages()` maps this cleanly (e.g., Anthropic top-level `system` string + alternating turns; Gemini `system_instruction` + `user`/`model` roles; OpenAI `system` message + `tool` messages).
- **Non-Destructive Summarization**:
  - When unsummarized messages exceed a configurable threshold (e.g., 20 messages or 6,000 tokens), `Summarizer` generates a new `conversation_summaries` row with `covered_until_seq`.
  - **Original `messages` rows are never deleted or overwritten.**

---

## 5. Embedding Strategy

- **Pluggable `EmbeddingProvider` interface** (`embed(texts: list[str]) -> list[list[float]]`).
- Options:
  1. `OpenAIEmbeddingProvider` (`text-embedding-3-small`)
  2. `GeminiEmbeddingProvider` (`text-embedding-004`)
  3. `LocalHashOrSentenceTransformerProvider` / `None` (keyword-only fallback so mcpX runs without mandatory embedding API calls).

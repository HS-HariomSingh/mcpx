# mcpX Automatic Failover & Routing Design

## 1. Error Classification Matrix

Every exception raised by a provider adapter is classified into one of these canonical `ErrorCategory` values:

| `ErrorCategory` | Typical Causes | Retry Same Provider? | Fail Over to Next Provider? | Circuit Breaker Impact |
| :--- | :--- | :--- | :--- | :--- |
| `AUTH_FAILURE` | HTTP 401/403, invalid/revoked API key | **No** | **No** (unless configured for key-isolation multi-provider fallback, default: No) | Open circuit (`AUTH_ERROR`) |
| `QUOTA_EXHAUSTED` | 429 `insufficient_quota`, `credit_balance_exhausted`, `RESOURCE_EXHAUSTED` (billing) | **No** | **Yes (Immediate)** | Open circuit with long cooldown (e.g., 15 min) |
| `RATE_LIMITED` | 429 RPM/TPM burst limit | **Yes** (bounded, honors `Retry-After`) | **Yes** (after retry budget exhausted) | Soft penalty on health score |
| `SERVER_ERROR` | HTTP 500, 502, 503 | **Yes** (1-2 retries w/ backoff) | **Yes** | Increment failure counter |
| `PROVIDER_UNAVAILABLE` | HTTP 529 (Anthropic Overloaded), maintenance | **Yes** (1 retry w/ backoff) | **Yes** | Increment failure counter |
| `TIMEOUT` | Request/read timeout | **Yes** (if idempotent) | **Yes** | Increment failure counter |
| `NETWORK_ERROR` | DNS failure, connection reset | **Yes** (1 retry w/ backoff) | **Yes** | Increment failure counter |
| `INVALID_REQUEST` | HTTP 400 malformed payload/params | **No** | **No** | None (client error) |
| `CONTEXT_EXCEEDED` | Prompt exceeds model context limit | **No** (or optional context-aware route to larger-window model if enabled) | **No** by default | None |
| `UNSUPPORTED_MODEL` | HTTP 404 model not found | **No** | **No** (configuration error) | None |

> [!WARNING]
> **Non-Idempotent Tool Calls**: If a request is mid-stream after emitting partial content or executing non-idempotent tool calls, mcpX **must not** blindly replay the request to another provider. Failover is safe before response commitment or on pure idempotent generation turns.

---

## 2. Failover Sequence (`OpenAI -> Claude -> Gemini`)

```mermaid
sequenceDiagram
    autonumber
    participant Client
    participant Gateway as RequestManager & Router
    participant Failover as FailoverEngine
    participant CB as CircuitBreaker
    participant OpenAI as OpenAI Adapter
    participant Claude as Anthropic Adapter
    participant DB as Database

    Client->>Gateway: ask_mcpx(prompt, conversation_id, request_id)
    Gateway->>DB: Check idempotency (request_id) & save user message
    Gateway->>Gateway: Build ContextPackage from Universal Memory
    Gateway->>Failover: execute(candidates=[openai, anthropic, gemini])

    Failover->>CB: is_available("openai") -> Closed
    Failover->>OpenAI: generate(formatted_openai_req)
    OpenAI-->>Failover: RateLimitError (insufficient_quota)
    Failover->>Failover: classify_error() -> QUOTA_EXHAUSTED
    Failover->>CB: trip("openai", cooldown=900s)
    Failover->>DB: Log routing_event(openai -> anthropic, QUOTA_EXHAUSTED)

    Failover->>CB: is_available("anthropic") -> Closed
    Failover->>Claude: format_messages(ContextPackage) & generate()
    Claude-->>Failover: NormalizedResponse(content, usage, latency_ms)

    Failover-->>Gateway: NormalizedResponse (provider="anthropic")
    Gateway->>DB: Save assistant message (same conversation_id, request_id)
    Gateway->>DB: Record provider_usage(anthropic, tokens, estimated_cost)
    Gateway-->>Client: NormalizedResponse
```

---

## 3. Retry, Backoff, and Circuit Breaker Rules

- **Bounded Retries**: Maximum 2 retries per provider for transient errors (`RATE_LIMITED`, `SERVER_ERROR`, `NETWORK_ERROR`, `TIMEOUT`). Total wall-clock request deadline enforced via `asyncio.wait_for`.
- **Exponential Backoff + Full Jitter**:
  - `delay = min(max_delay, base_delay * (2 ** attempt)) * random.uniform(0.5, 1.0)`
  - If `Retry-After` header is present and `<= max_retry_after`, honor it; if `Retry-After > max_retry_after` (e.g., > 10s), skip waiting and fail over immediately.
- **Circuit Breaker States**:
  - `CLOSED`: Normal traffic.
  - `OPEN`: Tripped after `N` consecutive failures (default `3`) or immediately on `QUOTA_EXHAUSTED` / `AUTH_FAILURE`. Requests skip this provider until `cooldown_seconds` elapses.
  - `HALF_OPEN`: Allows 1 probe request after cooldown; success closes circuit, failure re-opens it.
- **Idempotency & Duplicate Prevention**:
  - Every request carries a `request_id` (UUID).
  - Before invoking providers, `RequestManager` checks if `(conversation_id, request_id, role="assistant")` already exists; if so, returns the stored response without re-billing.
  - Saving the assistant message uses a DB unique constraint on `(conversation_id, request_id, role)`.

---

## 4. Routing Strategies & Honest Quota/Budget Tracking

1. **Priority-Based (`priority`)**: Ordered list configured by user (default: `openai -> anthropic -> gemini`).
2. **Cheapest-Provider (`cheapest`)**: Ranks eligible providers/models by configured input+output token pricing (`mcpx/usage/pricing.py`).
3. **Fastest-Provider (`fastest`)**: Ranks by rolling exponential moving average (EMA) of `latency_ms` from `provider_usage`.
4. **Manual (`manual`)**: Pins a specific provider/model requested by the user (fails with clear error if unavailable, unless `allow_fallback=True` is explicitly set).
5. **Capability-Aware (`capability`)**: Filters out providers lacking required capabilities (e.g., `supports_tools`, `supports_vision`, `max_context_tokens >= estimated_input_tokens`) before applying priority/cost/speed.

**Honest Quota Policy**:
- mcpX **never fabricates** provider account balances or remaining credits.
- Status reports clearly separate:
  1. **Local Tracked Usage & Estimated Spend** (from `provider_usage` + configurable pricing table).
  2. **User-Configured Budget Cap** (`monthly_budget_usd` in `users`).
  3. **Confirmed Provider Quota Exhaustion** (observed `QUOTA_EXHAUSTED` API error + circuit cooldown).

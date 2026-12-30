# Deploying mcpX on Vercel (Remote MCP & Gateway)

Vercel provides instant HTTPS (`https://<your-app>.vercel.app`), which makes it easy to connect mcpX's remote MCP endpoint (`/mcp`) to **ChatGPT** or other remote MCP clients.

---

## 1. Prerequisites & Important Serverless Notes

- **External PostgreSQL Required for Persistent Memory**: Vercel serverless functions have a read-only filesystem and ephemeral `/tmp`. When `VERCEL=1` is set, mcpX defaults `data_dir` to `/tmp/mcpx` so it will not crash, **but SQLite data in `/tmp` is lost on cold starts**. Use a managed PostgreSQL database (such as **Neon**, **Supabase**, or **Vercel Postgres**) via `MCPX_DATABASE_URL`.
- **Execution Timeouts**: Vercel Hobby functions have a 10s timeout (Pro supports up to 60s). Set `MCPX_REQUEST_TIMEOUT_SECONDS` accordingly if you are on the Hobby tier.
- **In-Memory Circuit Breakers**: Circuit breaker state is per-instance in serverless mode unless Redis (`MCPX_REDIS_URL`) is added.

---

## 2. Configure Vercel Environment Variables

In your Vercel Project → **Settings → Environment Variables**, add:

| Variable | Value / Example | Required |
| :--- | :--- | :--- |
| `MCPX_ENVIRONMENT` | `production` | Yes |
| `MCPX_DATABASE_URL` | `postgresql+asyncpg://user:pass@host/db?ssl=require` | **Yes** (for persistence) |
| `MCPX_API_TOKEN` | Output of `python -c "import secrets; print(secrets.token_urlsafe(32))"` | **Yes** (secures `/mcp` & `/v1/*`) |
| `OPENAI_API_KEY` | `sk-...` | At least 1 provider |
| `ANTHROPIC_API_KEY` | `sk-ant-...` | Recommended |
| `GEMINI_API_KEY` | `AIza...` | Recommended |
| `MCPX_ROUTING_STRATEGY` | `priority` | Optional |
| `MCPX_PROVIDER_PRIORITY` | `openai,anthropic,gemini` | Optional |

> **Note for `asyncpg` SSL**: If your PostgreSQL provider gives a URL starting with `postgres://` or `postgresql://`, change the scheme to `postgresql+asyncpg://` and use `?ssl=require` (instead of `sslmode=require`) if `asyncpg` rejects `sslmode`.

---

## 3. Deploy to Vercel

### Option A: Vercel CLI
```bash
npm i -g vercel
vercel login
vercel --prod
```

### Option B: GitHub Integration
1. Push this repository to GitHub.
2. In the Vercel Dashboard, click **Add New → Project** and import the repository.
3. Vercel automatically detects `vercel.json`, `api/index.py`, and `requirements.txt`.
4. Add the environment variables from Step 2 and click **Deploy**.

---

## 4. Verify & Connect to ChatGPT

1. Test the health endpoint:
   ```bash
   curl https://<your-project>.vercel.app/health
   ```
   You should see `{"status":"ok", "database":"connected", ...}`.

2. In **ChatGPT → Settings → Apps & Connectors**, add a custom MCP connector:
   - **MCP Server URL**: `https://<your-project>.vercel.app/mcp`
   - **Authentication**: `Authorization: Bearer <your MCPX_API_TOKEN>`

3. In ChatGPT, you can now invoke `ask_mcpx`, `save_conversation_memory`, `search_memory`, `get_provider_status`, etc.

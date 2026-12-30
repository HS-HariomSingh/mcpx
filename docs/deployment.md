# Remote Deployment & Operations Guide

## 1. Prerequisites
- A Linux VPS (Ubuntu 22.04/24.04 or Debian 12+) with Docker & Docker Compose v2.
- A domain name pointing to your server (e.g., `mcpx.your-domain.com`).
- Your own provider API keys (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`).

---

## 2. Environment & Authentication Setup
Create a `.env` file on the server (never commit `.env`):

```bash
cp .env.example .env
# Generate a strong Bearer token for remote MCP & HTTP access:
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

Set in `.env`:
- `MCPX_API_TOKEN=<generated_token>`
- `POSTGRES_PASSWORD=<strong_postgres_password>`
- `OPENAI_API_KEY=...`
- `ANTHROPIC_API_KEY=...`
- `GEMINI_API_KEY=...`

---

## 3. Start with Docker Compose
```bash
docker compose up -d --build
docker compose ps
curl http://127.0.0.1:8080/health
```

---

## 4. HTTPS Reverse Proxy (Caddy)
Install Caddy on the host to terminate TLS automatically and proxy `/mcp` and `/v1/*` to `127.0.0.1:8080`:

```caddyfile
mcpx.your-domain.com {
    reverse_proxy 127.0.0.1:8080
}
```

Your remote MCP endpoint is now:
`https://mcpx.your-domain.com/mcp`

Clients must pass `Authorization: Bearer <MCPX_API_TOKEN>`.

---

## 5. Database Backup & Recovery

### PostgreSQL (Docker)
```bash
# Backup
docker exec mcpx-postgres pg_dump -U mcpx mcpx > mcpx_backup_$(date +%F).sql

# Restore
cat mcpx_backup_2026-12-30.sql | docker exec -i mcpx-postgres psql -U mcpx mcpx
```

### SQLite (Local)
```bash
sqlite3 ~/.mcpx/mcpx.db ".backup 'mcpx_backup.db'"
```

---

## 6. Logging, Updating & Security
- **Logs**: `docker compose logs -f mcpx` (API keys and Bearer tokens are automatically redacted).
- **Updating**:
  ```bash
  git pull origin main
  docker compose up -d --build
  ```
- **Security Checklist**:
  - Always set `MCPX_API_TOKEN` before exposing port `8080` or proxying publicly.
  - Restrict host firewall to ports `80` and `443` (keep `8080`, `5432`, and `6379` bound locally).
  - Rotate `MCPX_API_TOKEN` and provider API keys periodically.

"""Stateless OAuth 2.1 + PKCE + Dynamic Client Registration for remote MCP clients."""

import base64
import hashlib
import hmac
import html
import json
import secrets
import time
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from mcpx.config.settings import Settings

OAUTH_TOKEN_PREFIX = "mcpx_oat_"
OAUTH_CODE_PREFIX = "mcpx_oc_"


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def _signing_secret(settings: Settings) -> bytes:
    return (settings.api_token or "mcpx-local-dev-secret").encode("utf-8")


def _sign_payload(payload: dict[str, Any], secret: bytes, prefix: str) -> str:
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    body = _b64url_encode(raw)
    sig = hmac.new(secret, body.encode("ascii"), hashlib.sha256).digest()
    return f"{prefix}{body}.{_b64url_encode(sig)}"


def _verify_payload(token: str, secret: bytes, prefix: str) -> dict[str, Any] | None:
    if not token.startswith(prefix):
        return None
    rest = token[len(prefix) :]
    if "." not in rest:
        return None
    body, sig_b64 = rest.split(".", 1)
    expected_sig = hmac.new(secret, body.encode("ascii"), hashlib.sha256).digest()
    try:
        provided_sig = _b64url_decode(sig_b64)
    except Exception:
        return None
    if not hmac.compare_digest(provided_sig, expected_sig):
        return None
    try:
        data = json.loads(_b64url_decode(body).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    exp = data.get("exp")
    if isinstance(exp, (int, float)) and time.time() > float(exp):
        return None
    return data


def verify_oauth_access_token(token: str, expected_api_token: str) -> bool:
    """Verify an HMAC-signed OAuth access token issued by mcpX."""
    secret = expected_api_token.encode("utf-8")
    payload = _verify_payload(token, secret, OAUTH_TOKEN_PREFIX)
    return payload is not None and payload.get("typ") == "access"


def _base_url(request: Request) -> str:
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = (
        request.headers.get("x-forwarded-host")
        or request.headers.get("host")
        or request.url.netloc
    )
    return f"{proto}://{host}".rstrip("/")


def _verify_pkce_s256(verifier: str, challenge: str) -> bool:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return hmac.compare_digest(_b64url_encode(digest), challenge)


def create_oauth_router(settings: Settings) -> APIRouter:
    """Create OAuth 2.1 metadata, DCR, authorize, and token routes for MCP clients."""
    router = APIRouter(tags=["oauth"])

    @router.get("/.well-known/oauth-protected-resource")
    @router.get("/.well-known/oauth-protected-resource/mcp")
    async def protected_resource_metadata(request: Request) -> dict[str, Any]:
        base = _base_url(request)
        return {
            "resource": f"{base}/mcp",
            "authorization_servers": [base],
            "bearer_methods_supported": ["header"],
            "scopes_supported": ["mcpx"],
        }

    @router.get("/.well-known/oauth-authorization-server")
    async def authorization_server_metadata(request: Request) -> dict[str, Any]:
        base = _base_url(request)
        return {
            "issuer": base,
            "authorization_endpoint": f"{base}/oauth/authorize",
            "token_endpoint": f"{base}/oauth/token",
            "registration_endpoint": f"{base}/oauth/register",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_methods_supported": ["none", "client_secret_post"],
            "code_challenge_methods_supported": ["S256"],
            "scopes_supported": ["mcpx"],
        }

    @router.post("/oauth/register")
    async def register_client(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:
            body = {}
        client_id = f"mcpx_client_{secrets.token_hex(12)}"
        redirect_uris = body.get("redirect_uris") or []
        return JSONResponse(
            status_code=201,
            content={
                "client_id": client_id,
                "client_name": body.get("client_name", "MCP Client"),
                "redirect_uris": redirect_uris,
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": body.get("token_endpoint_auth_method", "none"),
            },
        )

    @router.get("/oauth/authorize", response_class=HTMLResponse)
    async def authorize_form(
        client_id: str = "",
        redirect_uri: str = "",
        state: str = "",
        code_challenge: str = "",
        code_challenge_method: str = "S256",
        scope: str = "mcpx",
        error: str = "",
    ) -> HTMLResponse:
        needs_token = bool(settings.api_token)
        token_field = (
            """
            <label for="api_token">mcpX API Token (<code>MCPX_API_TOKEN</code>)</label>
            <input id="api_token" name="api_token" type="password" required
                   placeholder="Enter your MCPX_API_TOKEN" autocomplete="current-password" />
            """
            if needs_token
            else ""
        )
        err_html = (
            f'<p class="err">{html.escape(error)}</p>' if error else ""
        )
        page = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Authorize mcpX</title>
  <style>
    body {{ font-family: system-ui, -apple-system, sans-serif; background: #0f172a; color: #e2e8f0;
           display: flex; align-items: center; justify-content: center; min-height: 100vh;
           margin: 0; }}
    .card {{ background: #1e293b; padding: 2rem; border-radius: 12px; width: 100%; max-width: 420px;
             box-shadow: 0 10px 30px rgba(0,0,0,0.4); }}
    h1 {{ margin-top: 0; font-size: 1.35rem; }}
    p {{ color: #94a3b8; font-size: 0.95rem; line-height: 1.5; }}
    label {{ display: block; margin: 1rem 0 0.4rem; font-size: 0.9rem; }}
    input[type="password"] {{ width: 100%; box-sizing: border-box; padding: 0.65rem 0.75rem;
      border-radius: 8px; border: 1px solid #475569; background: #0f172a; color: #f8fafc; }}
    button {{ margin-top: 1.25rem; width: 100%; padding: 0.75rem; border: 0; border-radius: 8px;
              background: #38bdf8; color: #0f172a; font-weight: 600; font-size: 1rem;
              cursor: pointer; }}
    .err {{ color: #f87171; font-weight: 500; }}
  </style>
</head>
<body>
  <div class="card">
    <h1>Connect to mcpX</h1>
    <p>Client <code>{html.escape(client_id or "mcp-client")}</code> is requesting access to your
       mcpX gateway and memory tools.</p>
    {err_html}
    <form method="post" action="/oauth/authorize">
      <input type="hidden" name="client_id" value="{html.escape(client_id)}" />
      <input type="hidden" name="redirect_uri" value="{html.escape(redirect_uri)}" />
      <input type="hidden" name="state" value="{html.escape(state)}" />
      <input type="hidden" name="code_challenge" value="{html.escape(code_challenge)}" />
      <input type="hidden" name="code_challenge_method"
             value="{html.escape(code_challenge_method)}" />
      <input type="hidden" name="scope" value="{html.escape(scope)}" />
      {token_field}
      <button type="submit">Authorize mcpX</button>
    </form>
  </div>
</body>
</html>"""
        return HTMLResponse(content=page)

    @router.post("/oauth/authorize")
    async def authorize_submit(request: Request) -> RedirectResponse:
        form = await request.form()
        client_id = str(form.get("client_id", ""))
        redirect_uri = str(form.get("redirect_uri", ""))
        state = str(form.get("state", ""))
        code_challenge = str(form.get("code_challenge", ""))
        code_challenge_method = str(form.get("code_challenge_method", "S256"))
        api_token = str(form.get("api_token", "")).strip()

        if settings.api_token and not hmac.compare_digest(api_token, settings.api_token):
            params = urlencode(
                {
                    "client_id": client_id,
                    "redirect_uri": redirect_uri,
                    "state": state,
                    "code_challenge": code_challenge,
                    "code_challenge_method": code_challenge_method,
                    "error": "Invalid MCPX_API_TOKEN. Please try again.",
                }
            )
            return RedirectResponse(url=f"/oauth/authorize?{params}", status_code=303)

        code = _sign_payload(
            {
                "typ": "code",
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "code_challenge": code_challenge,
                "code_challenge_method": code_challenge_method,
                "exp": int(time.time()) + 300,
            },
            _signing_secret(settings),
            OAUTH_CODE_PREFIX,
        )
        sep = "&" if "?" in redirect_uri else "?"
        qs = urlencode({"code": code, "state": state} if state else {"code": code})
        return RedirectResponse(url=f"{redirect_uri}{sep}{qs}", status_code=302)

    @router.post("/oauth/token")
    async def token_exchange(request: Request) -> JSONResponse:
        content_type = request.headers.get("content-type", "")
        if "application/json" in content_type:
            data = await request.json()
        else:
            form = await request.form()
            data = dict(form)

        grant_type = str(data.get("grant_type", ""))
        secret = _signing_secret(settings)

        if grant_type == "refresh_token":
            refresh_tok = str(data.get("refresh_token", ""))
            payload = _verify_payload(refresh_tok, secret, OAUTH_TOKEN_PREFIX)
            if payload is None or payload.get("typ") != "refresh":
                return JSONResponse(status_code=400, content={"error": "invalid_grant"})
        elif grant_type == "authorization_code":
            code = str(data.get("code", ""))
            redirect_uri = str(data.get("redirect_uri", ""))
            code_verifier = str(data.get("code_verifier", ""))
            payload = _verify_payload(code, secret, OAUTH_CODE_PREFIX)
            if payload is None or payload.get("typ") != "code":
                return JSONResponse(status_code=400, content={"error": "invalid_grant"})
            if payload.get("redirect_uri") and redirect_uri != payload.get("redirect_uri"):
                return JSONResponse(status_code=400, content={"error": "invalid_grant"})
            challenge = str(payload.get("code_challenge", ""))
            if challenge and not _verify_pkce_s256(code_verifier, challenge):
                return JSONResponse(status_code=400, content={"error": "invalid_grant"})
        else:
            return JSONResponse(status_code=400, content={"error": "unsupported_grant_type"})

        now = int(time.time())
        access_token = _sign_payload(
            {"typ": "access", "sub": settings.default_user_subject, "exp": now + 86400},
            secret,
            OAUTH_TOKEN_PREFIX,
        )
        refresh_token = _sign_payload(
            {"typ": "refresh", "sub": settings.default_user_subject, "exp": now + 2592000},
            secret,
            OAUTH_TOKEN_PREFIX,
        )
        return JSONResponse(
            status_code=200,
            content={
                "access_token": access_token,
                "token_type": "Bearer",
                "expires_in": 86400,
                "refresh_token": refresh_token,
                "scope": "mcpx",
            },
        )

    return router

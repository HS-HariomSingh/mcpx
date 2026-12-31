"""Tests for OAuth 2.1 discovery, PKCE flow, and stateless Streamable HTTP /mcp."""

import base64
import hashlib
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from mcpx.config.settings import Settings
from mcpx.database.connection import reset_db_manager
from mcpx.main import create_app


def _s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def test_oauth_discovery_pkce_and_mcp_initialize(tmp_path: Path) -> None:
    reset_db_manager()
    settings = Settings(
        environment="test",
        data_dir=tmp_path,
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'oauth_test.db').as_posix()}",
        api_token="test-secret-token",
    )
    app = create_app(settings)

    with TestClient(app) as client:
        # 1. Protected resource & authorization server metadata
        prm = client.get("/.well-known/oauth-protected-resource")
        assert prm.status_code == 200
        assert prm.json()["resource"].endswith("/mcp")

        asm = client.get("/.well-known/oauth-authorization-server")
        assert asm.status_code == 200
        meta = asm.json()
        assert meta["registration_endpoint"].endswith("/oauth/register")
        assert "S256" in meta["code_challenge_methods_supported"]

        # 2. Unauthenticated /mcp returns 401 with WWW-Authenticate resource_metadata
        unauth = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        assert unauth.status_code == 401
        assert "resource_metadata=" in unauth.headers.get("www-authenticate", "")

        # 3. Dynamic Client Registration
        reg = client.post(
            "/oauth/register",
            json={"client_name": "ChatGPT", "redirect_uris": ["https://chatgpt.com/callback"]},
        )
        assert reg.status_code == 201
        client_id = reg.json()["client_id"]

        # 4. Authorize with PKCE + MCPX_API_TOKEN
        verifier = "test-pkce-verifier-0123456789abcdef0123456789abcdef"
        challenge = _s256(verifier)
        auth_resp = client.post(
            "/oauth/authorize",
            data={
                "client_id": client_id,
                "redirect_uri": "https://chatgpt.com/callback",
                "state": "xyz123",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "api_token": "test-secret-token",
            },
            follow_redirects=False,
        )
        assert auth_resp.status_code == 302
        location = auth_resp.headers["location"]
        qs = parse_qs(urlparse(location).query)
        assert qs["state"] == ["xyz123"]
        code = qs["code"][0]

        # 5. Token exchange
        tok_resp = client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": "https://chatgpt.com/callback",
                "code_verifier": verifier,
            },
        )
        assert tok_resp.status_code == 200
        access_token = tok_resp.json()["access_token"]

        # 6. Call /mcp with the OAuth access token
        mcp_resp = client.post(
            "/mcp",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/json, text/event-stream",
            },
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1.0"},
                },
            },
        )
        assert mcp_resp.status_code == 200
        body = mcp_resp.json()
        assert body["result"]["serverInfo"]["name"] == "mcpX"
    reset_db_manager()


def test_per_request_api_key_override() -> None:
    from mcpx.config.secrets import SecretStore, reset_request_api_keys, set_request_api_keys
    from mcpx.providers.registry import create_default_registry

    settings = Settings(environment="test")
    reg = create_default_registry()
    assert reg.get("openai") is None

    scoped = reg.with_overrides(settings, {"openai": "sk-test-per-request-123"})
    assert scoped.get("openai") is not None
    assert reg.get("openai") is None  # Base registry untouched

    tok = set_request_api_keys({"openai": "sk-header-123"})
    try:
        assert SecretStore(use_keyring=False).get_api_key("openai") == "sk-header-123"
    finally:
        reset_request_api_keys(tok)


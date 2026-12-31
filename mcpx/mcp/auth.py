"""Authentication and per-request user context isolation for MCP."""

import hmac
from contextvars import ContextVar

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from mcpx.config.secrets import reset_request_api_keys, set_request_api_keys
from mcpx.config.settings import Settings
from mcpx.mcp.oauth import verify_oauth_access_token

_current_user_subject: ContextVar[str | None] = ContextVar("mcpx_user_subject", default=None)


def get_current_user_subject(default_subject: str) -> str:
    """Return the authenticated user subject for the current async context."""
    return _current_user_subject.get() or default_subject


def set_current_user_subject(subject: str | None) -> None:
    """Bind the authenticated user subject to the current async context."""
    _current_user_subject.set(subject)


def verify_bearer_token(auth_header: str | None, expected_token: str | None) -> bool:
    """Constant-time verification of a static Bearer token or signed OAuth access token."""
    if not expected_token:
        return True
    if not auth_header or not auth_header.lower().startswith("bearer "):
        return False
    provided = auth_header[7:].strip()
    if hmac.compare_digest(provided, expected_token):
        return True
    return verify_oauth_access_token(provided, expected_token)


class BearerAuthMiddleware(BaseHTTPMiddleware):
    """Protects remote /mcp and /v1/* endpoints when MCPX_API_TOKEN is configured."""

    def __init__(self, app, settings: Settings) -> None:  # type: ignore[no-untyped-def]
        super().__init__(app)
        self.settings = settings

    async def dispatch(self, request: Request, call_next) -> Response:  # type: ignore[no-untyped-def]
        path = request.url.path
        # Health check and OAuth discovery/authorization endpoints remain public
        if path == "/health" or path.startswith("/.well-known/") or path.startswith("/oauth/"):
            return await call_next(request)

        if self.settings.api_token:
            auth_header = request.headers.get("authorization")
            if not verify_bearer_token(auth_header, self.settings.api_token):
                proto = request.headers.get("x-forwarded-proto") or request.url.scheme
                host = (
                    request.headers.get("x-forwarded-host")
                    or request.headers.get("host")
                    or request.url.netloc
                )
                base = f"{proto}://{host}".rstrip("/")
                meta_url = f"{base}/.well-known/oauth-protected-resource"
                return JSONResponse(
                    status_code=401,
                    headers={"WWW-Authenticate": f'Bearer resource_metadata="{meta_url}"'},
                    content={"detail": "Unauthorized: invalid or missing Bearer token."},
                )
            # Optional multi-user header when behind an authenticated proxy/OAuth gateway
            subject = request.headers.get("x-mcpx-user") or self.settings.default_user_subject
            token = _current_user_subject.set(subject)
            key_overrides = _extract_header_api_keys(request)
            key_token = set_request_api_keys(key_overrides) if key_overrides else None
            try:
                return await call_next(request)
            finally:
                if key_token is not None:
                    reset_request_api_keys(key_token)
                _current_user_subject.reset(token)

        key_overrides = _extract_header_api_keys(request)
        if key_overrides:
            key_token = set_request_api_keys(key_overrides)
            try:
                return await call_next(request)
            finally:
                reset_request_api_keys(key_token)

        return await call_next(request)


def _extract_header_api_keys(request: Request) -> dict[str, str]:
    mapping = {
        "openai": request.headers.get("x-openai-key"),
        "anthropic": request.headers.get("x-anthropic-key"),
        "gemini": request.headers.get("x-gemini-key"),
    }
    return {k: v.strip() for k, v in mapping.items() if v and v.strip()}

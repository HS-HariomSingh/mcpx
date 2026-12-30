"""Authentication and per-request user context isolation for MCP."""

import hmac
from contextvars import ContextVar

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from mcpx.config.settings import Settings

_current_user_subject: ContextVar[str | None] = ContextVar("mcpx_user_subject", default=None)


def get_current_user_subject(default_subject: str) -> str:
    """Return the authenticated user subject for the current async context."""
    return _current_user_subject.get() or default_subject


def set_current_user_subject(subject: str | None) -> None:
    """Bind the authenticated user subject to the current async context."""
    _current_user_subject.set(subject)


def verify_bearer_token(auth_header: str | None, expected_token: str | None) -> bool:
    """Constant-time verification of a Bearer token."""
    if not expected_token:
        return True
    if not auth_header or not auth_header.lower().startswith("bearer "):
        return False
    provided = auth_header[7:].strip()
    return hmac.compare_digest(provided, expected_token)


class BearerAuthMiddleware(BaseHTTPMiddleware):
    """Protects remote /mcp and /v1/* endpoints when MCPX_API_TOKEN is configured."""

    def __init__(self, app, settings: Settings) -> None:  # type: ignore[no-untyped-def]
        super().__init__(app)
        self.settings = settings

    async def dispatch(self, request: Request, call_next) -> Response:  # type: ignore[no-untyped-def]
        path = request.url.path
        # Health check remains public for container probes
        if path == "/health":
            return await call_next(request)

        if self.settings.api_token:
            auth_header = request.headers.get("authorization")
            if not verify_bearer_token(auth_header, self.settings.api_token):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Unauthorized: invalid or missing Bearer token."},
                )
            # Optional multi-user header when behind an authenticated proxy/OAuth gateway
            subject = request.headers.get("x-mcpx-user") or self.settings.default_user_subject
            token = _current_user_subject.set(subject)
            try:
                return await call_next(request)
            finally:
                _current_user_subject.reset(token)

        return await call_next(request)

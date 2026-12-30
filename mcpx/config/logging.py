"""Structured logging with automatic API-key and token redaction."""

import logging
import re

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    # OpenAI & Anthropic style keys (sk-..., sk-ant-..., sk-proj-...)
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"),
    # Google API keys (AIza...)
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    # Bearer tokens
    re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]{10,}", re.IGNORECASE),
    # Generic api_key=... or token=...
    re.compile(r"((?:api_key|token|secret|password)\s*[=:]\s*)[^\s,;\"']+", re.IGNORECASE),
)


def redact_secrets(text: str) -> str:
    """Mask known API key and bearer token patterns in log text."""
    redacted = text
    for idx, pattern in enumerate(_SECRET_PATTERNS):
        if idx in (2, 3):
            redacted = pattern.sub(r"\1[REDACTED]", redacted)
        else:
            redacted = pattern.sub("[REDACTED]", redacted)
    return redacted


class SecretRedactingFilter(logging.Filter):
    """Logging filter that scrubs credentials from log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_secrets(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    redact_secrets(arg) if isinstance(arg, str) else arg for arg in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: redact_secrets(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
        return True


def configure_logging(level: str = "INFO") -> None:
    """Configure root logger with secret redaction."""
    root = logging.getLogger()
    root.setLevel(level.upper())

    if not root.handlers:
        handler = logging.StreamHandler()
        formatter = logging.Formatter(
            fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        handler.setFormatter(formatter)
        root.addHandler(handler)

    redacting_filter = SecretRedactingFilter()
    for h in root.handlers:
        if not any(isinstance(f, SecretRedactingFilter) for f in h.filters):
            h.addFilter(redacting_filter)

"""Structured JSON logging with redaction.

Rules: never log secrets, request bodies, search query text or document content.
Log identifiers, counts, durations and outcomes only.

Exceptions: the message and traceback of an arbitrary exception are NEVER logged, because they
can embed untrusted query text, document content, bearer tokens or connection details (a
downstream library chooses what to put in them). A log record for an exception carries only its
class name, a database SQLSTATE or a short ``code`` when it has one, and any exception class that
explicitly declares ``log_safe = True`` (our own typed errors with fixed, reviewed messages) may
also contribute its message, which still passes through redaction. Third-party loggers (uvicorn,
opensearch, urllib3, httpx, psycopg) retain only diagnostic origin/severity and exception type;
free-form library messages/extras are never serialized.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any

SENSITIVE_KEYS = re.compile(
    r"(password|passwd|secret|token|authorization|api[_-]?key|dsn|database_url|cookie)", re.I
)
# Credentials embedded in URLs and well-known token shapes.
URL_CREDENTIALS = re.compile(r"(?P<scheme>[a-z][a-z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@", re.I)
TOKEN_SHAPES = re.compile(
    r"\b(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|cfs_[A-Za-z0-9_-]{16,})(?![A-Za-z0-9_-])"  # ContextForge demo session tokens
)
BEARER = re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{8,}")
_CODE = re.compile(r"^[a-z0-9_.]{1,40}$")
_SQLSTATE = re.compile(r"^[0-9A-Z]{5}$")
REDACTED = "[REDACTED]"

_RESERVED = set(logging.makeLogRecord({}).__dict__) | {"message", "asctime"}


def redact_text(value: str) -> str:
    value = URL_CREDENTIALS.sub(r"\g<scheme>[REDACTED]@", value)
    value = BEARER.sub(r"\g<1> " + REDACTED, value)
    return TOKEN_SHAPES.sub(REDACTED, value)


def redact(value: Any, key: str | None = None) -> Any:
    if key is not None and SENSITIVE_KEYS.search(key):
        return REDACTED
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {str(k): redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, list | tuple | set):
        return [redact(v) for v in value]
    if isinstance(value, int | float | bool) or value is None:
        return value
    return redact_text(str(value))


def safe_exception_fields(exc: BaseException | None) -> dict[str, Any]:
    """The only exception facts that may be logged: class, code/SQLSTATE, opt-in safe message."""
    if exc is None:
        return {"exc_type": None}
    out: dict[str, Any] = {"exc_type": type(exc).__name__}
    state = getattr(exc, "sqlstate", None)
    if isinstance(state, str) and _SQLSTATE.match(state):
        out["exc_sqlstate"] = state
    code = getattr(exc, "code", None)
    if isinstance(code, str) and _CODE.match(code):
        out["exc_code"] = code
    if getattr(type(exc), "log_safe", False):
        out["exc_message"] = redact_text(str(exc))[:200]
    return out


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        # Third-party warning/error messages (not just exceptions) may contain arbitrary
        # request URLs, response bodies, or interpolated document/query text. Shape-based
        # redaction cannot reliably identify that content. Keep source/severity and safe
        # exception type, not the library-controlled message or extras.
        external = any(record.name == n or record.name.startswith(n + ".") for n in THIRD_PARTY)
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "event": "third-party diagnostic [REDACTED]"
            if external
            else redact_text(record.getMessage()),
        }
        if not external:
            for k, v in record.__dict__.items():
                if k not in _RESERVED and not k.startswith("_"):
                    payload[k] = redact(v, k)
        if record.exc_info:
            exc = record.exc_info[1]
            if external:
                payload["exc_type"] = type(exc).__name__ if exc is not None else None
            else:
                payload.update(safe_exception_fields(exc))
        return json.dumps(payload, ensure_ascii=False, default=str)


THIRD_PARTY = ("uvicorn", "uvicorn.error", "opensearch", "urllib3", "httpx", "httpcore", "psycopg")


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger("contextforge")
    root.handlers[:] = [handler]
    root.setLevel(level)
    root.propagate = False
    # Libraries log request URLs, error bodies and exception text at their own discretion. Send
    # them through the same redacting, traceback-free formatter and never below WARNING (their
    # DEBUG output includes request bodies, i.e. query text). uvicorn's access log (it prints the
    # query string) is disabled outright; the app writes its own query-free request log.
    for name in THIRD_PARTY:
        lg = logging.getLogger(name)
        lg.handlers[:] = [handler]
        lg.setLevel(max(logging.WARNING, getattr(logging, level.upper(), logging.INFO)))
        lg.propagate = False
    access = logging.getLogger("uvicorn.access")
    access.handlers[:] = []
    access.disabled = True
    access.propagate = False

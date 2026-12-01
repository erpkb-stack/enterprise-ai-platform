import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import UTC, datetime

request_id_var: ContextVar[str] = ContextVar("request_id", default="")
trace_id_var: ContextVar[str] = ContextVar("trace_id", default="")
org_id_var: ContextVar[str] = ContextVar("org_id", default="")

_SECRET_PATTERNS = [
    re.compile(r"(sk-[A-Za-z0-9_\-]{12,}|AIza[0-9A-Za-z_\-]{20,}|hf_[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,})"),
    re.compile(r"(eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{5,})"),
    re.compile(r"(?i)\b(?:api[_-]?key|token|password|secret|authorization)\b[\"']?\s*[:=]\s*[\"']?(?:Bearer\s+)?([^\s\"',}]{6,})"),
    re.compile(r"://[^:/\s]+:([^@/\s]+)@"),
]


def scrub(text: str) -> str:
    """Remove credentials from anything about to be logged or stored in a trace."""
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(lambda m: m.group(0).replace(m.group(1), "[REDACTED]"), text)
    return text


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": scrub(record.getMessage()),
            "request_id": request_id_var.get() or None,
            "trace_id": trace_id_var.get() or None,
            "org_id": org_id_var.get() or None,
        }
        payload.update({k: scrub(str(v)) for k, v in getattr(record, "ctx", {}).items()})
        if record.exc_info:
            payload["exc"] = scrub(self.formatException(record.exc_info))
        return json.dumps({k: v for k, v in payload.items() if v is not None}, default=str)


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    for noisy in ("httpx", "httpcore", "uvicorn.access", "mcp", "sqlalchemy.engine", "sqlglot"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    logging.getLogger("sqlglot").setLevel(logging.ERROR)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)

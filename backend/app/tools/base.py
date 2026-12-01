from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from app.security.principal import Principal


@dataclass
class ToolContext:
    principal: Principal
    execution_id: str | None = None
    agent_id: str | None = None

    @property
    def org_id(self) -> str:
        return self.principal.org_id


@dataclass
class BuiltinTool:
    name: str
    description: str
    input_schema: dict[str, Any]
    handler: Callable[[ToolContext, dict[str, Any]], Awaitable[Any]]
    permission_code: str = "tools.execute"
    risk: str = "low"
    requires_approval: bool = False
    keywords: list[str] = field(default_factory=list)
    timeout_s: float = 30


@dataclass
class ToolResult:
    ok: bool
    data: Any = None
    text: str = ""
    truncated: bool = False
    flags: list[str] = field(default_factory=list)
    error_code: str | None = None
    latency_ms: float = 0
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    tool_execution_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "data": self.data, "text": self.text, "truncated": self.truncated, "flags": self.flags,
                "error_code": self.error_code, "latency_ms": round(self.latency_ms, 1), "artifacts": self.artifacts,
                "tool_execution_id": self.tool_execution_id}


def obj(required: list[str] | None = None, **props: Any) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required or [], "additionalProperties": False}

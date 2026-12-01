"""The only path by which a tool runs.

allow-list → permission → schema → approval → breaker → timeout → normalise → scan → record → audit
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import jsonschema
from sqlalchemy import select

from app.core.errors import (
    AppError,
    ApprovalRequired,
    NotFound,
    OperationTimeout,
    PermissionDenied,
    ProviderError,
    ValidationFailed,
)
from app.core.logging import get_logger, scrub
from app.core.plugins import registry
from app.database.models import Approval, Tool, ToolExecution
from app.database.session import tenant_session
from app.observability import metrics
from app.observability.tracing import current_trace_id, preview, span
from app.security import injection
from app.security.audit import audit
from app.security.principal import Principal
from app.tools.adapters import ADAPTERS
from app.tools.base import ToolContext, ToolResult

log = get_logger(__name__)
MAX_TEXT = 6000
_failures: dict[str, tuple[int, float]] = {}  # tool id -> consecutive failures, last failure time


def _normalise(data: Any) -> tuple[Any, str, bool, list[dict[str, Any]]]:
    artifacts: list[dict[str, Any]] = []
    if isinstance(data, dict) and "_artifacts" in data:
        data = dict(data)
        artifacts = data.pop("_artifacts")
    text = data if isinstance(data, str) else json.dumps(data, default=str, ensure_ascii=False)
    truncated = len(text) > MAX_TEXT
    if truncated:
        text = text[:MAX_TEXT] + "…[truncated]"
    return json.loads(json.dumps(data, default=str)), text, truncated, artifacts


async def _dispatch(ctx: ToolContext, tool: Tool, args: dict[str, Any]) -> Any:
    if tool.kind == "builtin":
        impl = registry.tools.get(tool.name)
        if impl is None:
            raise NotFound(f"Built-in tool {tool.name} is not loaded")
        return await impl.handler(ctx, args)
    if tool.kind == "mcp":
        from app.mcp.service import call_tool

        return await call_tool(ctx.principal, tool, args)
    adapter = registry.tool_adapters.get(tool.kind) or ADAPTERS.get(tool.kind)
    if adapter is None:
        raise NotFound(f"No adapter for tool kind {tool.kind}")
    return await adapter(ctx, tool, args)


async def execute_tool(principal: Principal, name: str, args: dict[str, Any], *, allow: set[str] | None = None,
                       execution_id: str | None = None, agent_id: str | None = None,
                       approved: bool = False) -> ToolResult:
    async with tenant_session(principal.org_id) as db:
        tool = await db.scalar(select(Tool).where(Tool.organization_id == principal.org_id, Tool.name == name))
    async with span(f"tool {name}", "tool", principal.org_id, arguments=preview(args, 300)) as sp:
        start = time.perf_counter()
        error: AppError | None = None
        result = ToolResult(ok=False)
        try:
            if tool is None or not tool.enabled:
                raise NotFound(f"Tool {name} is not available")
            if allow is not None and name not in allow:
                raise PermissionDenied(f"This agent is not allowed to use {name}")
            principal.require(tool.permission_code)
            try:
                jsonschema.validate(args, tool.input_schema or {"type": "object"})
            except jsonschema.ValidationError as exc:
                raise ValidationFailed(f"Invalid arguments for {name}: {exc.message[:200]}") from exc
            if (tool.requires_approval or tool.risk == "high") and not approved:
                async with tenant_session(principal.org_id) as db:
                    row = Approval(organization_id=principal.org_id, kind="tool", title=f"Run {name}",
                                   payload={"tool": name, "arguments": args, "risk": tool.risk},
                                   agent_execution_id=execution_id, requested_by=principal.user_id)
                    db.add(row)
                    await db.flush()
                    await audit(db, principal, "approval.requested", "tool", tool.id, tool=name)
                raise ApprovalRequired(row.id, f"{name} needs human approval")
            fails, last = _failures.get(tool.id, (0, 0.0))
            if fails >= 5 and time.monotonic() - last < 30:
                raise ProviderError(f"{name} is temporarily disabled after repeated failures", retryable=False)
            ctx = ToolContext(principal, execution_id, agent_id)
            try:
                async with asyncio.timeout(tool.timeout_s):
                    raw = await _dispatch(ctx, tool, args)
            except TimeoutError as exc:
                raise OperationTimeout(f"{name} exceeded {tool.timeout_s:.0f}s") from exc
            data, text, truncated, artifacts = _normalise(raw)
            flags = injection.scan(text)
            result = ToolResult(True, data, text, truncated, flags, artifacts=artifacts)
            _failures.pop(tool.id, None)
        except ApprovalRequired:
            raise
        except AppError as exc:
            error = exc
        except Exception as exc:
            log.exception("tool crashed", extra={"ctx": {"tool": name}})
            error = ProviderError(f"{name} failed: {type(exc).__name__}", retryable=False)
        if error:
            if tool and error.code in ("provider_error", "timeout"):
                _failures[tool.id] = (_failures.get(tool.id, (0, 0.0))[0] + 1, time.monotonic())
            result = ToolResult(False, None, f"Error ({error.code}): {error.message}", error_code=error.code)
        result.latency_ms = (time.perf_counter() - start) * 1000
        status = "ok" if result.ok else "denied" if result.error_code == "permission_denied" else "error"
        metrics.TOOL_CALLS.labels(tool=name if tool else "unknown", status=status).inc()
        metrics.TOOL_LATENCY.labels(tool=name if tool else "unknown").observe(result.latency_ms / 1000)
        sp.set(status=status, error_code=result.error_code, injection_flags=result.flags, result=preview(result.text, 400))
        async with tenant_session(principal.org_id) as db:
            row2 = ToolExecution(
                organization_id=principal.org_id, tool_id=tool.id if tool else None, tool_name=name,
                user_id=principal.user_id, execution_id=execution_id, trace_id=current_trace_id(),
                arguments=json.loads(scrub(json.dumps(args, default=str))), result_preview=preview(result.text),
                status=status, error_code=result.error_code, error=error.message if error else None,
                injection_flags=result.flags, latency_ms=result.latency_ms)
            db.add(row2)
            await db.flush()
            result.tool_execution_id = row2.id
            await audit(db, principal, "tool.execute", "tool", tool.id if tool else None,
                        "success" if result.ok else "denied" if status == "denied" else "failure",
                        tool=name, kind=tool.kind if tool else None, execution_id=execution_id, approved=approved,
                        error_code=result.error_code, injection_flags=result.flags)
        return result


async def expire_stale_approvals(org_id: str, hours: int = 72) -> None:
    async with tenant_session(org_id) as db:
        for a in (await db.scalars(select(Approval).where(
                Approval.status == "pending", Approval.created_at < datetime.now(UTC) - timedelta(hours=hours)))).all():
            a.status = "expired"

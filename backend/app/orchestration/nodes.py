"""Node handlers. Pure platform code: nothing here knows which engine is driving it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from app.agents import runtime
from app.analytics import service as analytics
from app.core.errors import AppError, ApprovalRequired, Cancelled, PermissionDenied, ProviderError, ValidationFailed
from app.database.models import Approval
from app.database.session import tenant_session
from app.orchestration import patterns
from app.orchestration.definition import NodeDef, compare, render
from app.retrieval import service as retrieval
from app.security.principal import Principal
from app.tools.executor import execute_tool


@dataclass
class NodeContext:
    principal: Principal
    execution_id: str
    input: dict[str, Any]
    results: dict[str, Any]
    predecessors: list[str]

    @property
    def scope(self) -> dict[str, Any]:
        return {"input": self.input, "nodes": self.results, "last": self.previous}

    @property
    def previous(self) -> Any:
        done = [k for k in self.predecessors if k in self.results]
        return self.results[done[-1]].get("output") if done else self.input.get("question")

    def task(self, cfg: dict[str, Any]) -> str:
        t = render(cfg.get("task") or cfg.get("input") or "{{input.question}}", self.scope)
        if not str(t or "").strip():
            raise ValidationFailed("The node's input rendered to nothing")
        return str(t)


class NeedsHuman(Exception):
    def __init__(self, payload: dict[str, Any]):
        self.payload = payload


async def _decided(c: NodeContext, node_key: str) -> str | None:
    """On resume the node body runs again; find the existing decision instead of asking the human twice."""
    async with tenant_session(c.principal.org_id) as db:
        return await db.scalar(select(Approval.id).where(
            Approval.workflow_execution_id == c.execution_id, Approval.node_key == node_key,
            Approval.status.in_(["approved", "rejected"])).order_by(Approval.created_at.desc()))


async def run_node(n: NodeDef, c: NodeContext) -> dict[str, Any]:
    cfg, p = n.config, c.principal
    match n.type:
        case "input":
            return {"output": c.input.get("question", "")}
        case "agent":
            key = f"wf:{c.execution_id}:{n.key}"
            row, _ = await runtime.start(p, cfg["agent"], c.task(cfg), version=cfg.get("version"), idempotency_key=key,
                                         workflow_execution_id=c.execution_id, model=cfg.get("model"))
            row = await runtime.run(p, row.id)
            if row.status == "waiting_approval":
                raise NeedsHuman({"kind": "tool", "agent_execution_id": row.id, "approval_id": row.state.get("approval_id")})
            if row.status == "cancelled":
                raise Cancelled("Agent was cancelled")
            if row.status != "completed":
                raise ProviderError(row.error or "Agent failed", {"execution_id": row.id, "code": row.error_code},
                                    retryable=row.error_code in ("provider_error", "timeout"))
            return {"output": row.output, "execution_id": row.id, "citations": row.citations, "artifacts": row.artifacts}
        case "supervisor":
            return await patterns.supervise(p, c.task(cfg), cfg["agents"], key=f"wf:{c.execution_id}:{n.key}", parent=c.execution_id,
                                            model=cfg.get("model"), instructions=cfg.get("instructions", ""),
                                            min_success=int(cfg.get("min_success", 1)), all_agents=bool(cfg.get("all_agents")))
        case "planner":
            return await patterns.plan_and_execute(p, c.task(cfg), cfg["agents"], key=f"wf:{c.execution_id}:{n.key}",
                                                   parent=c.execution_id, model=cfg.get("model"),
                                                   max_steps=int(cfg.get("max_steps", 4)))
        case "tool":
            if (prior := await _decided(c, n.key)) and not c.results.get(n.key, {}).get("_approved"):
                raise NeedsHuman({"kind": "tool", "approval_id": prior, "tool": cfg["tool"]})
            try:
                res = await execute_tool(p, cfg["tool"], render(cfg.get("arguments") or {}, c.scope), execution_id=c.execution_id,
                                         approved=bool(c.results.get(n.key, {}).get("_approved")))
            except ApprovalRequired as exc:
                raise NeedsHuman({"kind": "tool", "approval_id": exc.approval_id, "tool": cfg["tool"]}) from exc
            if not res.ok:
                if res.error_code == "permission_denied":
                    raise PermissionDenied(res.text)
                raise ProviderError(res.text, {"code": res.error_code}, retryable=res.error_code in ("provider_error", "timeout"))
            return {"output": res.text, "data": res.data, "artifacts": res.artifacts}
        case "retrieval":
            if cfg.get("answer"):
                a = await retrieval.answer(p, c.task(cfg), cfg.get("knowledge_bases") or None, model=cfg.get("model"),
                                           execution_id=c.execution_id)
                return {"output": a["answer"], "citations": a["citations"], "grounding": a["grounding"]}
            r = await retrieval.retrieve(p, c.task(cfg), cfg.get("knowledge_bases") or None)
            return {"output": "\n\n".join(f"[{i}] {h.title}: {h.context}" for i, h in enumerate(r.hits, 1)),
                    "citations": [h.to_dict(i) for i, h in enumerate(r.hits, 1)]}
        case "sql":
            q = await analytics.create_query(p, c.task(cfg), cfg.get("data_source"), c.execution_id)
            await analytics.run_query(p, q.id, interpret=bool(cfg.get("interpret", False)), model=cfg.get("model"))
            d = await analytics.query_detail(p, q.id)
            return {"output": "\n".join(i["text"] for i in d["insights"]), "query_id": q.id, "sql": d["sql"], "row_count": d["row_count"],
                    "artifacts": [{"type": "sql_query", "query_id": q.id}]}
        case "condition":
            ok = compare(render(cfg["left"], c.scope), cfg["op"], render(cfg.get("right"), c.scope))
            return {"output": ok, "branch": "true" if ok else "false"}
        case "approval":
            raise NeedsHuman({"kind": "workflow", "title": render(cfg.get("title") or n.label or "Approval", c.scope),
                              "message": str(render(cfg.get("message") or "{{last}}", c.scope) or "")[:2000]})
        case "transform":
            return {"output": render(cfg["template"], c.scope)}
        case "aggregate":
            parts = [(k, c.results[k].get("output")) for k in c.predecessors if k in c.results and not c.results[k].get("skipped")]
            return {"output": "\n\n".join(f"{k}:\n{v}" for k, v in parts), "parts": dict(parts)}
        case "output":
            t = cfg.get("template")
            return {"output": render(t, c.scope) if t else c.previous}
    raise ValidationFailed(f"Unknown node type {n.type}")


__all__ = ["AppError", "NeedsHuman", "NodeContext", "run_node"]

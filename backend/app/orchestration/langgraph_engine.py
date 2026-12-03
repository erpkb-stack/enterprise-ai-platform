"""LangGraph adapter: compiles a workflow definition to a checkpointed StateGraph."""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated, Any, TypedDict

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.errors import GraphBubbleUp
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from sqlalchemy import func, select, text

from app.core.config import get_settings
from app.core.errors import AppError, Cancelled, OperationTimeout
from app.core.events import bus
from app.core.logging import get_logger
from app.database.models import Approval, WorkflowDefinition, WorkflowExecution
from app.database.session import tenant_session
from app.observability import metrics
from app.observability.tracing import current_trace_id, preview, span
from app.orchestration.definition import NodeDef, WorkflowDef
from app.orchestration.nodes import NeedsHuman, NodeContext, run_node
from app.security import restricted
from app.security.audit import audit
from app.security.auth import principal_for_user
from app.security.principal import Principal

log = get_logger(__name__)
_setup_done = False


def _merge(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    return {**a, **b}


class State(TypedDict):
    input: dict[str, Any]
    results: Annotated[dict[str, Any], _merge]


@asynccontextmanager
async def checkpointer() -> AsyncIterator[AsyncPostgresSaver]:
    global _setup_done
    dsn = get_settings().system_database_url.replace("postgresql+asyncpg://", "postgresql://")
    conn = await AsyncConnection.connect(dsn, autocommit=True, prepare_threshold=0, row_factory=dict_row,
                                         options="-c search_path=langgraph")
    async with conn:
        if not _setup_done:
            await conn.execute("CREATE SCHEMA IF NOT EXISTS langgraph")
        saver = AsyncPostgresSaver(conn)
        if not _setup_done:
            await saver.setup()
            _setup_done = True
        yield saver


class LangGraphEngine:
    async def run(self, org_id: str, user_id: str, execution_id: str) -> None:
        await self._drive(org_id, user_id, execution_id, None)

    async def resume(self, org_id: str, user_id: str, execution_id: str, decisions: dict[str, Any]) -> None:
        await self._drive(org_id, user_id, execution_id, decisions)

    # -- state -------------------------------------------------------------------------------------------------
    async def _node_state(self, org: str, exec_id: str, key: str, **data: Any) -> None:
        # One atomic jsonb merge per change: parallel nodes update the same column without losing each other's writes.
        async with tenant_session(org) as db:
            await db.execute(text("""UPDATE workflow_executions SET node_states = jsonb_set(node_states, ARRAY[CAST(:k AS text)],
                coalesce(node_states -> CAST(:k AS text), '{}'::jsonb) || CAST(:v AS jsonb)) WHERE id = CAST(:i AS uuid)""").bindparams(
                    k=key, i=exec_id, v=_json(data)))
        await bus.publish(f"wf:{exec_id}", {"type": "node", "node": key, **data})

    async def _cancelled(self, org: str, exec_id: str) -> bool:
        async with tenant_session(org) as db:
            return bool(await db.scalar(select(WorkflowExecution.cancel_requested).where(WorkflowExecution.id == exec_id)))

    # -- compile -----------------------------------------------------------------------------------------------
    def _wrap(self, p: Principal, exec_id: str, n: NodeDef, preds: list[str]) -> Any:
        cfg = n.config
        retries = max(0, min(int(cfg.get("retries", 1 if n.type in ("tool", "retrieval", "sql") else 0)), 5))
        timeout = float(cfg.get("timeout_s", 1200))
        on_error = cfg.get("on_error", "fail")

        async def node(state: State) -> dict[str, Any]:
            if await self._cancelled(p.org_id, exec_id):
                raise Cancelled("Cancelled by user")
            ctx = NodeContext(p, exec_id, state["input"], state["results"], preds)
            started = time.perf_counter()
            await self._node_state(p.org_id, exec_id, n.key, status="running", started_at=datetime.now(UTC).isoformat(), error=None)
            async with span(f"node {n.key}", "workflow_node", p.org_id, node_type=n.type, label=n.label) as sp:
                for attempt in range(retries + 1):
                    try:
                        async with asyncio.timeout(timeout):
                            out = await run_node(n, ctx)
                        break
                    except NeedsHuman as pause:
                        await self._node_state(p.org_id, exec_id, n.key, status="waiting_approval")
                        decision = interrupt({**pause.payload, "node": n.key})  # first pass raises; resume returns the decision
                        if not decision.get("approved"):
                            out = {"output": f"Rejected: {decision.get('comment') or 'no comment'}", "branch": "rejected",
                                   "rejected": True}
                        elif n.type == "approval":
                            out = {"output": ctx.previous, "branch": "approved", "decided_by": decision.get("decided_by"),
                                   "comment": decision.get("comment")}
                        else:  # an approved tool: run it, or collect the agent that has since been resumed
                            ctx.results = {**ctx.results, n.key: {"_approved": True}}
                            out = await run_node(n, ctx)
                        break
                    except (AppError, TimeoutError) as exc:
                        err = exc if isinstance(exc, AppError) else OperationTimeout(f"{n.key} exceeded {timeout:.0f}s")
                        if isinstance(err, Cancelled):
                            raise
                        if err.retryable and attempt < retries:
                            metrics.RETRIES.labels(component="workflow_node").inc()
                            await self._node_state(p.org_id, exec_id, n.key, status="retrying", attempt=attempt + 1, error=err.message)
                            await asyncio.sleep(min(10, 2**attempt) + random.random() * 0.2)
                            continue
                        ms = (time.perf_counter() - started) * 1000
                        await self._node_state(p.org_id, exec_id, n.key, status="failed", error=err.message, latency_ms=round(ms))
                        if on_error == "continue":
                            sp.set(recovered=True, error=err.message)
                            return {"results": {n.key: {"output": None, "error": err.message, "skipped": True}}}
                        raise err from exc
                sp.set(output=preview(out.get("output"), 300), branch=out.get("branch"))
            ms = (time.perf_counter() - started) * 1000
            await self._node_state(p.org_id, exec_id, n.key, status="rejected" if out.get("rejected") else "completed",
                                   latency_ms=round(ms), output=preview(str(out.get("output")), 1500), branch=out.get("branch"),
                                   execution_id=out.get("execution_id"), attempt=attempt + 1)
            return {"results": {n.key: out}}

        return node

    def _compile(self, d: WorkflowDef, p: Principal, exec_id: str, saver: Any) -> Any:
        g = StateGraph(State)
        preds: dict[str, list[str]] = {n.key: [e.source for e in d.edges if e.target == n.key] for n in d.nodes}
        for n in d.nodes:
            # A join waits for every branch still in flight, including ones that were never taken.
            g.add_node(n.key, self._wrap(p, exec_id, n, preds[n.key]), defer=len(preds[n.key]) > 1)
        for n in d.nodes:
            if n.type == "input":
                g.add_edge(START, n.key)
            outs = [e for e in d.edges if e.source == n.key]
            if n.type in ("condition", "approval"):
                def choose(state: State, key: str = n.key, outs: Any = tuple(outs)) -> list[str]:
                    branch = state["results"].get(key, {}).get("branch")
                    picked = [e.target for e in outs if e.branch == branch]
                    if not picked and branch == "approved":
                        picked = [e.target for e in outs if e.branch is None]
                    return picked or [END]

                g.add_conditional_edges(n.key, choose, {**{e.target: e.target for e in outs}, END: END})
            elif not outs:
                g.add_edge(n.key, END)
            else:
                for e in outs:
                    g.add_edge(n.key, e.target)
        return g.compile(checkpointer=saver)

    # -- drive -------------------------------------------------------------------------------------------------
    async def _drive(self, org: str, user_id: str, exec_id: str, decisions: dict[str, Any] | None) -> None:
        p = await principal_for_user(user_id)
        async with tenant_session(org) as db:
            row = await db.scalar(select(WorkflowExecution).where(WorkflowExecution.organization_id == org,
                                                                  WorkflowExecution.id == exec_id).with_for_update())
            if row is None or row.status in ("completed", "failed", "cancelled"):
                return
            row.status = "running"
            name = await db.scalar(select(WorkflowDefinition.name).where(WorkflowDefinition.id == row.workflow_id))
            definition, inp, trace_ref, tainted = WorkflowDef(**row.definition), row.input, row.trace_id, row.restricted
        with restricted.frame(("workflow_executions", exec_id), tainted=tainted):
            await self._execute(p, exec_id, name, definition, inp, trace_ref, decisions)

    async def _execute(self, p: Principal, exec_id: str, name: str, definition: WorkflowDef, inp: dict[str, Any], trace_ref: str | None,
                       decisions: dict[str, Any] | None) -> None:
        org, user_id = p.org_id, p.user_id
        started = time.perf_counter()
        status, error, output = "completed", None, {}
        interrupts: list[Any] = []
        async with span(f"workflow {name}", "workflow", org, trace_id=trace_ref, execution_id=exec_id,
                        input=preview(inp.get("question", inp), 200)) as sp:
            async with tenant_session(org) as db:
                r = await db.get(WorkflowExecution, exec_id)
                r.trace_id = current_trace_id()
            await restricted.carry(org, user_id)
            await bus.publish(f"wf:{exec_id}", {"type": "started", "trace_id": current_trace_id()})
            try:
                async with checkpointer() as saver:
                    graph = self._compile(definition, p, exec_id, saver)
                    config: Any = {"configurable": {"thread_id": exec_id}, "recursion_limit": 100}
                    snapshot = await graph.aget_state(config)
                    if decisions is not None:
                        # Map each waiting interrupt to its own node's decision.
                        waiting = {i.id: i.value["node"] for t in snapshot.tasks for i in t.interrupts}
                        payload: Any = Command(resume={i: decisions[node] for i, node in waiting.items() if node in decisions})
                    else:
                        payload = None if snapshot.created_at else {"input": inp, "results": {}}
                    final = await graph.ainvoke(payload, config)
                    interrupts = list(final.get("__interrupt__", []))
                    results = final.get("results", {})
                    if interrupts:
                        status = "waiting_approval"
                    else:
                        outs = [n.key for n in definition.nodes if n.type == "output" and n.key in results]
                        rejected = [k for k, v in results.items() if v.get("rejected")]
                        output = {"output": results[outs[-1]]["output"] if outs else None, "rejected_at": rejected or None,
                                  "artifacts": [a for k, v in results.items() for a in (v.get("artifacts") or [])
                                                if a.get("type") == "sql_query"],
                                  "evidence": next((v["evidence"] for v in results.values() if v.get("evidence")), None),
                                  "synthesis": next((v["synthesis"] for v in results.values() if v.get("synthesis")), None),
                                  "plan": next((v["plan"] for v in results.values() if v.get("plan")), None),
                                  "citations": next((v["citations"] for v in results.values() if v.get("citations")), None)}
                        if rejected and not outs:
                            status = "cancelled"
            except Cancelled as exc:
                status, error = "cancelled", exc.message
            except GraphBubbleUp:
                raise
            except AppError as exc:
                status, error = "failed", exc.message
            except Exception as exc:
                log.exception("workflow crashed")
                status, error = "failed", f"Unexpected {type(exc).__name__}"
            sp.set(status=status, error=error)
        async with tenant_session(org) as db:
            row = await db.scalar(select(WorkflowExecution).where(WorkflowExecution.id == exec_id).with_for_update())
            row.status, row.error = status, error
            row.output = output or row.output
            row.latency_ms = (row.latency_ms or 0) + (time.perf_counter() - started) * 1000
            if status != "waiting_approval":
                row.finished_at = datetime.now(UTC)
            for i in interrupts:
                v = i.value
                node = v["node"]
                if v.get("approval_id"):
                    a = await db.get(Approval, v["approval_id"])
                    a.workflow_execution_id, a.node_key = exec_id, node
                elif not await db.scalar(select(func.count()).select_from(Approval).where(
                        Approval.workflow_execution_id == exec_id, Approval.node_key == node, Approval.status == "pending")):
                    db.add(Approval(organization_id=org, kind="workflow", title=v.get("title") or node,
                                    payload={"message": v.get("message")}, workflow_execution_id=exec_id, node_key=node,
                                    requested_by=user_id))
            await audit(db, p, f"workflow.{status}", "workflow_execution", exec_id, error=error)
        if status != "waiting_approval":
            metrics.WORKFLOWS.labels(status=status).inc()
        await bus.publish(f"wf:{exec_id}", {"type": status, "error": error})
        from app.core.webhooks import publish_event

        event = {"completed": "workflow.completed", "failed": "workflow.failed", "waiting_approval": "approval.requested"}.get(status)
        if event:
            await publish_event(org, event, {"execution_id": exec_id, "status": status})


def _json(v: Any) -> str:
    import json

    return json.dumps(v, default=str)



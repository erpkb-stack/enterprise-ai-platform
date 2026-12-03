from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, NotFound, PermissionDenied
from app.database.models import (
    AgentExecution,
    Approval,
    WorkflowDefinition,
    WorkflowEdge,
    WorkflowExecution,
    WorkflowNode,
)
from app.orchestration.definition import EdgeDef, NodeDef, WorkflowDef, ensure_valid
from app.security.audit import audit
from app.security.principal import Principal
from app.workers.queue import enqueue


async def load_definition(db: AsyncSession, workflow_id: str) -> WorkflowDef:
    nodes = (await db.scalars(select(WorkflowNode).where(WorkflowNode.workflow_id == workflow_id)
                              .order_by(WorkflowNode.created_at))).all()
    edges = (await db.scalars(select(WorkflowEdge).where(WorkflowEdge.workflow_id == workflow_id)
                              .order_by(WorkflowEdge.created_at))).all()
    return WorkflowDef(nodes=[NodeDef(key=n.node_key, type=n.type, label=n.label, config=n.config, x=n.x, y=n.y) for n in nodes],
                       edges=[EdgeDef(source=e.source, target=e.target, branch=e.branch) for e in edges])


async def get_workflow(db: AsyncSession, p: Principal, workflow_id: str) -> WorkflowDefinition:
    row = await db.scalar(select(WorkflowDefinition).where(WorkflowDefinition.organization_id == p.org_id,
                                                           WorkflowDefinition.id == workflow_id))
    if not row:
        raise NotFound("Workflow not found")
    return row


async def save_workflow(db: AsyncSession, p: Principal, name: str, description: str, d: WorkflowDef,
                        workflow_id: str | None = None) -> WorkflowDefinition:
    p.require("workflows.write")
    ensure_valid(d)
    clash = await db.scalar(select(WorkflowDefinition.id).where(WorkflowDefinition.organization_id == p.org_id,
                                                                WorkflowDefinition.name == name))
    if clash and clash != workflow_id:
        raise Conflict("A workflow with this name already exists")
    if workflow_id:
        row = await get_workflow(db, p, workflow_id)
        row.name, row.description, row.version = name, description, row.version + 1
        await db.execute(delete(WorkflowNode).where(WorkflowNode.workflow_id == row.id))
        await db.execute(delete(WorkflowEdge).where(WorkflowEdge.workflow_id == row.id))
    else:
        row = WorkflowDefinition(organization_id=p.org_id, name=name, description=description, created_by=p.user_id)
        db.add(row)
    await db.flush()
    for n in d.nodes:
        db.add(WorkflowNode(organization_id=p.org_id, workflow_id=row.id, node_key=n.key, type=n.type, label=n.label or n.key,
                            config=n.config, x=n.x, y=n.y))
        await db.flush()
    for e in d.edges:
        db.add(WorkflowEdge(organization_id=p.org_id, workflow_id=row.id, source=e.source, target=e.target, branch=e.branch))
        await db.flush()
    await audit(db, p, "workflow.save", "workflow", row.id, name=name, version=row.version)
    return row


async def start(db: AsyncSession, p: Principal, workflow_id: str, inp: dict[str, Any],
                idempotency_key: str | None = None) -> WorkflowExecution:
    p.require("workflows.execute")
    wf = await get_workflow(db, p, workflow_id)
    if idempotency_key:
        found = await db.scalar(select(WorkflowExecution).where(WorkflowExecution.organization_id == p.org_id,
                                                                WorkflowExecution.idempotency_key == idempotency_key))
        if found:
            if found.user_id != p.user_id or found.workflow_id != wf.id:
                raise Conflict("This idempotency key was used for a different request")
            return found
    d = await load_definition(db, wf.id)
    ensure_valid(d)
    row = WorkflowExecution(organization_id=p.org_id, workflow_id=wf.id, workflow_version=wf.version, definition=d.model_dump(),
                            user_id=p.user_id, input=inp, idempotency_key=idempotency_key)
    db.add(row)
    await db.flush()
    await enqueue(db, p.org_id, "workflow.run", {"execution_id": row.id}, user_id=p.user_id)
    await audit(db, p, "workflow.execute", "workflow", wf.id, execution_id=row.id)
    return row


async def request_cancel(db: AsyncSession, p: Principal, execution_id: str) -> WorkflowExecution:
    p.require("workflows.execute")
    row = await db.scalar(select(WorkflowExecution).where(WorkflowExecution.organization_id == p.org_id,
                                                          WorkflowExecution.id == execution_id).with_for_update())
    if not row:
        raise NotFound("Execution not found")
    if row.status in ("queued", "waiting_approval"):
        row.status, row.finished_at = "cancelled", datetime.now(UTC)
        for a in (await db.scalars(select(Approval).where(Approval.workflow_execution_id == row.id,
                                                          Approval.status == "pending"))).all():
            a.status = "cancelled"
    row.cancel_requested = True
    await audit(db, p, "workflow.cancel", "workflow_execution", row.id)
    return row


async def decide(db: AsyncSession, p: Principal, approval_id: str, approved: bool, comment: str) -> Approval:
    """Record a decision and wake whatever was waiting for it."""
    p.require("approvals.decide")
    a = await db.scalar(select(Approval).where(Approval.organization_id == p.org_id, Approval.id == approval_id).with_for_update())
    if not a:
        raise NotFound("Approval not found")
    if a.status != "pending":
        raise Conflict(f"This request was already {a.status}")
    if a.kind == "tool" and a.payload.get("risk") == "high" and a.requested_by == p.user_id:
        # Separation of duties for high-risk actions, unless the organization has a single approver.
        from app.database.models import RolePermission, UserRole

        others = await db.scalar(select(UserRole.user_id).join(RolePermission, RolePermission.role_id == UserRole.role_id).where(
            UserRole.organization_id == p.org_id, RolePermission.permission_code == "approvals.decide",
            UserRole.user_id != p.user_id).limit(1))
        if others:
            raise PermissionDenied("High-risk actions must be approved by someone other than the requester")
    a.status, a.decided_by, a.decided_at, a.comment = ("approved" if approved else "rejected"), p.user_id, datetime.now(UTC), comment
    decision = {"approved": approved, "comment": comment, "decided_by": p.email}
    await audit(db, p, f"approval.{a.status}", "approval", a.id, title=a.title, comment=comment)
    if a.agent_execution_id and a.kind == "tool":
        ex = await db.scalar(select(AgentExecution).where(AgentExecution.id == a.agent_execution_id).with_for_update())
        if ex and ex.status == "waiting_approval":
            pending = ex.state["pending"][0]["id"]
            ex.state = {**ex.state, ("approved_call" if approved else "rejected_call"): pending}
            ex.status = "queued"
            await enqueue(db, p.org_id, "agent.run", {"execution_id": ex.id, "then_workflow": a.workflow_execution_id,
                                                      "node": a.node_key}, user_id=ex.user_id)
            return a
    if a.workflow_execution_id:
        wf = await db.get(WorkflowExecution, a.workflow_execution_id)
        # Parallel branches may each wait; resume once every one has an answer.
        rest = (await db.scalars(select(Approval).where(Approval.workflow_execution_id == wf.id, Approval.status == "pending"))).all()
        if not rest and wf.status == "waiting_approval":
            done = (await db.scalars(select(Approval).where(Approval.workflow_execution_id == wf.id,
                                                            Approval.status.in_(["approved", "rejected"])))).all()
            decisions = {d.node_key: {"approved": d.status == "approved", "comment": d.comment, "decided_by": p.email} for d in done}
            decisions[a.node_key] = decision
            await enqueue(db, p.org_id, "workflow.resume", {"execution_id": wf.id, "decisions": decisions}, user_id=wf.user_id)
    return a

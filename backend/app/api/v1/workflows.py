from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.deps import CurrentUser, Db, dump
from app.api.v1.agents import follow, sse
from app.core.errors import NotFound, PermissionDenied
from app.core.events import TERMINAL
from app.core.responses import Page, ok, page_params, paged
from app.database.models import AgentExecution, Approval, User, WorkflowDefinition, WorkflowExecution, WorkflowNode
from app.database.session import tenant_session
from app.orchestration import service
from app.orchestration.definition import NODE_TYPES, REQUIRED, WorkflowDef, validate_definition
from app.security import restricted
from app.security.audit import audit

router = APIRouter(tags=["Workflows"])


class WorkflowBody(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    description: str = Field("", max_length=1000)
    definition: WorkflowDef


class ExecuteBody(BaseModel):
    input: dict[str, Any]


class Decision(BaseModel):
    approved: bool
    comment: str = Field("", max_length=1000)


@router.get("/workflows")
async def list_workflows(p: CurrentUser, db: Db) -> Any:
    p.require("workflows.read")
    rows = (await db.scalars(select(WorkflowDefinition).where(WorkflowDefinition.status == "active").order_by(WorkflowDefinition.name))).all()
    n = dict((await db.execute(select(WorkflowNode.workflow_id, func.count()).group_by(WorkflowNode.workflow_id))).all())
    runs = {r[0]: r for r in (await db.execute(select(
        WorkflowExecution.workflow_id, func.count(), func.count().filter(WorkflowExecution.status == "completed"),
        func.max(WorkflowExecution.created_at)).group_by(WorkflowExecution.workflow_id))).all()}
    return ok([dump(r, nodes=n.get(r.id, 0), runs=runs[r.id][1] if r.id in runs else 0,
                    completed=runs[r.id][2] if r.id in runs else 0, last_run=runs[r.id][3] if r.id in runs else None) for r in rows])


@router.get("/workflows/node-types")
async def node_types(p: CurrentUser) -> Any:
    return ok([{"type": t, "required": REQUIRED.get(t, [])} for t in sorted(NODE_TYPES)])


@router.post("/workflows/validate")
async def validate(body: WorkflowDef, p: CurrentUser) -> Any:
    problems = validate_definition(body)
    return ok({"valid": not problems, "problems": problems})


@router.post("/workflows", status_code=201)
async def create(body: WorkflowBody, p: CurrentUser, db: Db) -> Any:
    return ok(dump(await service.save_workflow(db, p, body.name, body.description, body.definition)))


@router.get("/workflows/{wid}")
async def get(wid: str, p: CurrentUser, db: Db) -> Any:
    p.require("workflows.read")
    row = await service.get_workflow(db, p, wid)
    return ok(dump(row, definition=(await service.load_definition(db, wid)).model_dump()))


@router.put("/workflows/{wid}")
async def update(wid: str, body: WorkflowBody, p: CurrentUser, db: Db) -> Any:
    return ok(dump(await service.save_workflow(db, p, body.name, body.description, body.definition, wid)))


@router.delete("/workflows/{wid}")
async def archive(wid: str, p: CurrentUser, db: Db) -> Any:
    p.require("workflows.write")
    row = await service.get_workflow(db, p, wid)
    row.status, row.name = "archived", f"{row.name} (archived {row.id[:8]})"
    await audit(db, p, "workflow.archive", "workflow", wid)
    return ok({"archived": True})


@router.post("/workflows/{wid}/execute", status_code=202)
async def execute(wid: str, body: ExecuteBody, p: CurrentUser, db: Db, idempotency_key: Annotated[str | None, Header()] = None) -> Any:
    return ok(_shown(await service.start(db, p, wid, body.input, idempotency_key), p))


@router.get("/workflow-executions")
async def executions(p: CurrentUser, db: Db, page: Page = Depends(page_params), workflow_id: str = "") -> Any:
    p.require("workflows.read")
    stmt = select(WorkflowExecution, WorkflowDefinition.name).join(WorkflowDefinition, WorkflowDefinition.id == WorkflowExecution.workflow_id)
    if workflow_id:
        stmt = stmt.where(WorkflowExecution.workflow_id == workflow_id)
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.execute(stmt.order_by(WorkflowExecution.created_at.desc()).offset(page.offset).limit(page.page_size))).all()
    return paged([_shown(r, p, "definition", "node_states", "output", workflow_name=n) for r, n in rows], total or 0, page)


def _shown(row: WorkflowExecution, p: Any, *exclude: str, **extra: Any) -> dict[str, Any]:
    d = dump(row, *exclude, **extra)
    if not restricted.hidden(row, p):
        return d
    states = {k: {f: v.get(f) for f in ("status", "latency_ms", "started_at")} for k, v in (row.node_states or {}).items()}
    return restricted.withhold(d, input={}, output={}, node_states=states, error=None, approvals=[])


async def _exec(db: Any, p: Any, eid: str) -> WorkflowExecution:
    row = await db.scalar(select(WorkflowExecution).where(WorkflowExecution.organization_id == p.org_id, WorkflowExecution.id == eid))
    if not row:
        raise NotFound("Execution not found")
    return row


@router.get("/workflow-executions/{eid}")
async def execution(eid: str, p: CurrentUser, db: Db) -> Any:
    p.require("workflows.read")
    row = await _exec(db, p, eid)
    appr = (await db.scalars(select(Approval).where(Approval.workflow_execution_id == eid).order_by(Approval.created_at))).all()
    kids = (await db.scalars(select(AgentExecution).where(AgentExecution.workflow_execution_id == eid).order_by(AgentExecution.created_at))).all()
    wf = await db.get(WorkflowDefinition, row.workflow_id)
    return ok(_shown(row, p, workflow_name=wf.name, approvals=[dump(a) for a in appr],
                     agent_executions=[restricted.execution(k, dump(k, "state", "artifacts", "citations"), p) for k in kids]))


@router.get("/workflow-executions/{eid}/events")
async def events(eid: str, p: CurrentUser, db: Db) -> Any:
    p.require("workflows.read")
    if (await _exec(db, p, eid)).user_id != p.user_id:
        raise PermissionDenied("Only the person who started a run can watch it live")

    async def status() -> str:
        async with tenant_session(p.org_id) as s:
            return (await s.get(WorkflowExecution, eid)).status

    return sse(follow(f"wf:{eid}", TERMINAL - {"waiting_approval"}, status))


@router.post("/workflow-executions/{eid}/cancel")
async def cancel(eid: str, p: CurrentUser, db: Db) -> Any:
    return ok(_shown(await service.request_cancel(db, p, eid), p, "definition"))


@router.post("/workflow-executions/{eid}/resume", status_code=202)
async def resume(eid: str, p: CurrentUser, db: Db) -> Any:
    """Continue a failed run from its last checkpoint; completed nodes are not repeated."""
    p.require("workflows.execute")
    from app.core.errors import Conflict
    from app.workers.queue import enqueue

    row = await _exec(db, p, eid)
    if row.status != "failed":
        raise Conflict("Only failed executions can be resumed")
    row.status, row.error, row.finished_at, row.cancel_requested = "queued", None, None, False
    await enqueue(db, p.org_id, "workflow.run", {"execution_id": eid}, user_id=row.user_id)
    await audit(db, p, "workflow.resume", "workflow_execution", eid)
    return ok(_shown(row, p, "definition"))


@router.get("/approvals")
async def approvals(p: CurrentUser, db: Db, status: str = "pending") -> Any:
    p.require("workflows.read")
    rows = (await db.execute(select(Approval, User.email).outerjoin(User, User.id == Approval.requested_by)
                             .where(Approval.status == status).order_by(Approval.created_at.desc()).limit(100))).all()
    # Whoever decides must see what they are deciding on. Everyone else sees only that a restricted request exists.
    sealed: set[str] = set()
    if not p.has("approvals.decide"):
        for model, col in ((AgentExecution, "agent_execution_id"), (WorkflowExecution, "workflow_execution_id")):
            ids = [i for a, _ in rows if (i := getattr(a, col))]
            hit = set((await db.scalars(select(model.id).where(model.id.in_(ids), model.restricted))).all()) if ids else set()
            sealed |= {a.id for a, _ in rows if getattr(a, col) in hit and a.requested_by != p.user_id}
    return ok([dump(a, requester=e) if a.id not in sealed else restricted.withhold(dump(a, requester=e), payload={}) for a, e in rows])


@router.post("/approvals/{aid}/decide")
async def decide(aid: str, body: Decision, p: CurrentUser, db: Db) -> Any:
    return ok(dump(await service.decide(db, p, aid, body.approved, body.comment)))

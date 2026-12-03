from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.agents import runtime, service
from app.agents.schemas import AgentCreate, AgentUpdate, ExecuteRequest
from app.api.deps import CurrentUser, Db, dump
from app.core.errors import NotFound, PermissionDenied
from app.core.events import TERMINAL, bus
from app.core.responses import Page, ok, page_params, paged
from app.database.models import (
    Agent,
    AgentDeployment,
    AgentExecution,
    AgentVersion,
    Approval,
    Conversation,
    HumanFeedback,
    Message,
    ModelRequest,
    Tool,
    ToolExecution,
)
from app.database.session import tenant_session
from app.routing import task_router
from app.security import restricted
from app.security.audit import audit
from app.security.principal import Principal
from app.workers.queue import enqueue

router = APIRouter(tags=["Agents"])


class Clone(BaseModel):
    name: str = Field(min_length=2, max_length=80)


class Publish(BaseModel):
    environment: str
    version: int


class Feedback(BaseModel):
    rating: int = Field(ge=1, le=5)
    comment: str = Field("", max_length=2000)


class RouteRequest(BaseModel):
    input: str = Field(min_length=1, max_length=8000)


async def _stats(db: Any, ids: list[str]) -> dict[str, dict[str, Any]]:
    rows = (await db.execute(select(
        AgentExecution.agent_id, func.count().label("n"),
        func.count().filter(AgentExecution.status == "completed").label("ok"),
        func.count().filter(AgentExecution.status == "failed").label("bad"),
        func.percentile_cont(0.5).within_group(AgentExecution.latency_ms).label("p50"),
        func.max(AgentExecution.created_at).label("last")).where(AgentExecution.agent_id.in_(ids)).group_by(AgentExecution.agent_id))).all()
    return {r.agent_id: {"executions": r.n, "success_rate": r.ok / (r.ok + r.bad) if r.ok + r.bad else None, "p50_ms": r.p50,
                         "last_run": r.last} for r in rows}


@router.get("/agents")
async def list_agents(p: CurrentUser, db: Db, page: Page = Depends(page_params), status: str = "", q: str = "") -> Any:
    p.require("agents.read")
    stmt = select(Agent)
    if status:
        stmt = stmt.where(Agent.status == status)
    if q:
        stmt = stmt.where(Agent.name.icontains(q, autoescape=True) | Agent.description.icontains(q, autoescape=True))
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(stmt.order_by(Agent.name).offset(page.offset).limit(page.page_size))).all()
    ids = [r.id for r in rows]
    stats = await _stats(db, ids)
    deps: dict[str, dict[str, int]] = {}
    for d in (await db.scalars(select(AgentDeployment).where(AgentDeployment.agent_id.in_(ids)))).all():
        deps.setdefault(d.agent_id, {})[d.environment] = d.version
    vers = {(v.agent_id, v.version): v for v in (await db.scalars(select(AgentVersion).where(AgentVersion.agent_id.in_(ids)))).all()}
    out = []
    for r in rows:
        v = vers.get((r.id, r.current_version))
        out.append(dump(r, stats=stats.get(r.id), deployments=deps.get(r.id, {}), tools=v.tools if v else [],
                        mcp_servers=v.mcp_servers if v else [], model=v.model_settings.get("model") if v else None))
    return paged(out, total or 0, page)


@router.post("/agents", status_code=201)
async def create_agent(body: AgentCreate, p: CurrentUser, db: Db) -> Any:
    return ok(dump(await service.create_agent(db, p, body)))


@router.post("/agents/route")
async def route(body: RouteRequest, p: CurrentUser) -> Any:
    """Which agent should take this task, and why?"""
    p.require("agents.read")
    async with tenant_session(p.org_id) as db:
        rows = (await db.scalars(select(Agent).where(Agent.status == "active"))).all()
        vs = {(v.agent_id, v.version): v.tools for v in (await db.scalars(select(AgentVersion))).all()}
        kw = {t.name: t.keywords for t in (await db.scalars(select(Tool))).all()}
    items = [{"slug": a.slug, "name": a.name, "description": a.description,
              "keywords": [k for t in vs.get((a.id, a.current_version), []) for k in kw.get(t, [])]} for a in rows]
    return ok((await task_router.choose_agent(p.org_id, body.input, items)).to_dict())


@router.get("/agents/{ref}")
async def get_agent(ref: str, p: CurrentUser, db: Db) -> Any:
    p.require("agents.read")
    a = await service.get_agent(db, p, ref)
    v = await service.get_version(db, a)
    deps = {d.environment: d.version for d in (await db.scalars(select(AgentDeployment).where(AgentDeployment.agent_id == a.id))).all()}
    return ok(dump(a, config=service.config_of(v).model_dump(), deployments=deps, stats=(await _stats(db, [a.id])).get(a.id)))


@router.patch("/agents/{ref}")
async def update_agent(ref: str, body: AgentUpdate, p: CurrentUser, db: Db) -> Any:
    return ok(dump(await service.update_agent(db, p, ref, body)))


@router.get("/agents/{ref}/versions")
async def versions(ref: str, p: CurrentUser, db: Db) -> Any:
    p.require("agents.read")
    a = await service.get_agent(db, p, ref)
    rows = (await db.scalars(select(AgentVersion).where(AgentVersion.agent_id == a.id).order_by(AgentVersion.version.desc()))).all()
    return ok([dump(v) for v in rows])


@router.post("/agents/{ref}/clone", status_code=201)
async def clone(ref: str, body: Clone, p: CurrentUser, db: Db) -> Any:
    return ok(dump(await service.clone_agent(db, p, ref, body.name)))


@router.post("/agents/{ref}/archive")
async def archive(ref: str, p: CurrentUser, db: Db) -> Any:
    return ok(dump(await service.set_status(db, p, ref, "archived")))


@router.post("/agents/{ref}/restore")
async def restore(ref: str, p: CurrentUser, db: Db) -> Any:
    return ok(dump(await service.set_status(db, p, ref, "active")))


@router.delete("/agents/{ref}")
async def delete(ref: str, p: CurrentUser, db: Db) -> Any:
    await service.delete_agent(db, p, ref)
    return ok({"deleted": True})


@router.post("/agents/{ref}/publish")
async def publish(ref: str, body: Publish, p: CurrentUser, db: Db) -> Any:
    return ok(dump(await service.publish(db, p, ref, body.environment, body.version)))


async def _submit(p: Principal, ref: str, body: ExecuteRequest, key: str | None) -> tuple[AgentExecution, bool]:
    row, created = await runtime.start(p, ref, body.input, version=body.version, environment=body.environment,
                                       conversation_id=body.conversation_id, idempotency_key=key, model=body.model)
    if created:
        async with tenant_session(p.org_id) as db:
            await enqueue(db, p.org_id, "agent.run", {"execution_id": row.id}, user_id=p.user_id)
    return row, created


@router.post("/agents/{ref}/execute", status_code=202)
async def execute(ref: str, body: ExecuteRequest, p: CurrentUser, response: Response,
                  idempotency_key: Annotated[str | None, Header()] = None) -> Any:
    """Queue an execution. With `wait`, hold the connection until it finishes (up to 10 minutes)."""
    row, _ = await _submit(p, ref, body, idempotency_key)
    if body.wait:
        for _ in range(1200):
            row = await runtime.get_execution(p, row.id)
            if row.status in TERMINAL:
                response.status_code = 200
                break
            await asyncio.sleep(0.5)
    return ok(dump(row, "state"))


async def _watchable(p: Principal, execution_id: str) -> AgentExecution:
    row = await runtime.get_execution(p, execution_id)
    if row.user_id != p.user_id:
        # A run can reach a restricted document at any moment, after which every event may quote it.
        raise PermissionDenied("Only the person who started a run can watch it live")
    return row


def sse(gen: AsyncIterator[dict[str, Any]]) -> StreamingResponse:
    async def body() -> AsyncIterator[str]:
        async for ev in gen:
            yield f"event: {ev['type']}\ndata: {json.dumps(ev, default=str)}\n\n"

    return StreamingResponse(body(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


async def follow(topic: str, until: set[str], settled: Any = None) -> AsyncIterator[dict[str, Any]]:
    """Relay events. If the work already ended and its replay log expired, emit the stored outcome instead of hanging."""
    async for ev in bus.subscribe(topic):
        if ev["type"] == "ping" and settled and (status := await settled()) in until:
            yield {"type": status, "seq": ev["seq"], "replayed": True}
            return
        yield ev
        if ev["type"] in until:
            return


@router.post("/agents/{ref}/execute/stream")
async def execute_stream(ref: str, body: ExecuteRequest, p: CurrentUser,
                         idempotency_key: Annotated[str | None, Header()] = None) -> Any:
    row, _ = await _submit(p, ref, body, idempotency_key)

    async def gen() -> AsyncIterator[dict[str, Any]]:
        yield {"type": "accepted", "execution_id": row.id, "seq": 0}
        async for ev in follow(f"exec:{row.id}", TERMINAL, lambda: _status(p, row.id)):
            yield ev

    return sse(gen())


async def _status(p: Principal, execution_id: str) -> str:
    return (await runtime.get_execution(p, execution_id)).status


@router.get("/executions")
async def executions(p: CurrentUser, db: Db, page: Page = Depends(page_params), agent: str = "", status: str = "") -> Any:
    p.require("agents.read")
    stmt = select(AgentExecution, Agent.name, Agent.slug).join(Agent, Agent.id == AgentExecution.agent_id)
    if agent:
        stmt = stmt.where(AgentExecution.agent_id == (await service.get_agent(db, p, agent)).id)
    if status:
        stmt = stmt.where(AgentExecution.status == status)
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.execute(stmt.order_by(AgentExecution.created_at.desc()).offset(page.offset).limit(page.page_size))).all()
    return paged([restricted.execution(r, dump(r, "state", "artifacts", "citations", "overrides", agent_name=n, agent_slug=s), p) for r, n, s in rows], total or 0, page)


@router.get("/executions/{execution_id}")
async def execution(execution_id: str, p: CurrentUser, db: Db) -> Any:
    p.require("agents.read")
    row = await runtime.get_execution(p, execution_id)
    agent = await db.get(Agent, row.agent_id)
    tools = (await db.scalars(select(ToolExecution).where(ToolExecution.execution_id == row.id).order_by(ToolExecution.created_at))).all()
    models = (await db.scalars(select(ModelRequest).where(ModelRequest.execution_id == row.id).order_by(ModelRequest.created_at))).all()
    appr = (await db.scalars(select(Approval).where(Approval.agent_execution_id == row.id).order_by(Approval.created_at))).all()
    fb = (await db.scalars(select(HumanFeedback).where(HumanFeedback.execution_id == row.id))).all()
    return ok(restricted.execution(row, dump(row, "state", agent_name=agent.name, agent_slug=agent.slug, tool_executions=[dump(t) for t in tools],
                   model_requests=[dump(m) for m in models], approvals=[dump(a) for a in appr], feedback=[dump(f) for f in fb]), p))


@router.get("/executions/{execution_id}/events")
async def execution_events(execution_id: str, p: CurrentUser) -> Any:
    p.require("agents.read")
    row = await _watchable(p, execution_id)
    return sse(follow(f"exec:{row.id}", TERMINAL, lambda: _status(p, row.id)))


@router.post("/executions/{execution_id}/cancel")
async def cancel(execution_id: str, p: CurrentUser) -> Any:
    row = await runtime.cancel(p, execution_id)
    return ok(restricted.execution(row, dump(row, "state"), p))


@router.post("/executions/{execution_id}/feedback", status_code=201)
async def feedback(execution_id: str, body: Feedback, p: CurrentUser, db: Db) -> Any:
    await runtime.get_execution(p, execution_id)
    row = HumanFeedback(organization_id=p.org_id, execution_id=execution_id, user_id=p.user_id, rating=body.rating, comment=body.comment)
    db.add(row)
    await db.flush()
    await audit(db, p, "feedback.create", "agent_execution", execution_id, rating=body.rating)
    return ok(dump(row))


@router.get("/conversations")
async def conversations(p: CurrentUser, db: Db) -> Any:
    rows = (await db.scalars(select(Conversation).where(Conversation.user_id == p.user_id)
                             .order_by(Conversation.created_at.desc()).limit(50))).all()
    return ok([dump(r) for r in rows])


class NewConversation(BaseModel):
    agent: str
    title: str = Field("New conversation", max_length=120)


@router.post("/conversations", status_code=201)
async def new_conversation(body: NewConversation, p: CurrentUser, db: Db) -> Any:
    p.require("agents.execute")
    a = await service.get_agent(db, p, body.agent)
    row = Conversation(organization_id=p.org_id, agent_id=a.id, user_id=p.user_id, title=body.title)
    db.add(row)
    await db.flush()
    return ok(dump(row))


@router.get("/conversations/{cid}/messages")
async def messages(cid: str, p: CurrentUser, db: Db) -> Any:
    conv = await db.scalar(select(Conversation).where(Conversation.id == cid, Conversation.user_id == p.user_id))
    if not conv:
        raise NotFound("Conversation not found")
    rows = (await db.scalars(select(Message).where(Message.conversation_id == cid).order_by(Message.created_at))).all()
    return ok([dump(r) for r in rows])

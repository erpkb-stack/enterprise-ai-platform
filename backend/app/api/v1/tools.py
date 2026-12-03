from __future__ import annotations

from typing import Any, Literal

import jsonschema
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, HttpUrl
from sqlalchemy import func, select

from app.api.deps import CurrentUser, Db, dump
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.core.responses import Page, ok, page_params, paged
from app.database.models import McpServer, Tool, ToolExecution
from app.mcp import service as mcp
from app.security import restricted
from app.security.audit import audit
from app.security.principal import PERMISSIONS
from app.security.secrets import put_secret
from app.tools.executor import execute_tool

router = APIRouter()
REQUIRED_CONFIG = {"rest": ["url"], "graphql": ["url", "query"], "sql": ["data_source", "query"], "search": ["url"], "filesystem": []}


class ToolBody(BaseModel):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{1,62}$")
    description: str = Field(min_length=8, max_length=800)
    kind: Literal["rest", "graphql", "sql", "filesystem", "search"]
    input_schema: dict[str, Any] = {"type": "object", "properties": {}}
    config: dict[str, Any] = {}
    keywords: list[str] = []
    risk: Literal["low", "medium", "high"] = "low"
    requires_approval: bool = False
    permission_code: str = "tools.execute"
    timeout_s: float = Field(20, ge=1, le=600)


class ToolPatch(BaseModel):
    enabled: bool | None = None
    requires_approval: bool | None = None
    risk: Literal["low", "medium", "high"] | None = None
    timeout_s: float | None = Field(None, ge=1, le=600)


class RunBody(BaseModel):
    arguments: dict[str, Any] = {}


class McpBody(BaseModel):
    name: str = Field(min_length=2, max_length=40)
    description: str = ""
    url: HttpUrl
    auth_type: Literal["none", "bearer"] = "none"
    token: str | None = Field(None, max_length=4000)


@router.get("/tools", tags=["Tools"])
async def list_tools(p: CurrentUser, db: Db) -> Any:
    p.require("tools.read")
    rows = (await db.execute(select(Tool, McpServer.name).outerjoin(McpServer, McpServer.id == Tool.mcp_server_id).order_by(Tool.kind, Tool.name))).all()
    st = {r[0]: r for r in (await db.execute(select(
        ToolExecution.tool_id, func.count(), func.count().filter(ToolExecution.status == "ok"),
        func.percentile_cont(0.5).within_group(ToolExecution.latency_ms)).group_by(ToolExecution.tool_id))).all()}
    return ok([dump(t, server=s, permitted=p.has(t.permission_code), stats={"calls": st[t.id][1], "success_rate": st[t.id][2] / st[t.id][1],
                                                                           "p50_ms": st[t.id][3]} if t.id in st else None) for t, s in rows])


@router.post("/tools", tags=["Tools"], status_code=201)
async def create_tool(body: ToolBody, p: CurrentUser, db: Db) -> Any:
    p.require("tools.write")
    if body.kind == "sql":
        p.require("analytics.manage")
    try:
        jsonschema.Draft202012Validator.check_schema(body.input_schema)
    except jsonschema.SchemaError as exc:
        raise ValidationFailed(f"Invalid input schema: {exc.message}") from exc
    if missing := [k for k in REQUIRED_CONFIG[body.kind] if not body.config.get(k)]:
        raise ValidationFailed(f"Missing configuration: {', '.join(missing)}")
    if body.permission_code not in PERMISSIONS:
        raise ValidationFailed("Unknown permission")
    if await db.scalar(select(Tool.id).where(Tool.organization_id == p.org_id, Tool.name == body.name)):
        raise Conflict("A tool with this name exists")
    data = body.model_dump()
    if body.kind in ("rest", "graphql") and (body.config.get("method", "GET").upper() != "GET") and body.risk == "low":
        data |= {"risk": "medium", "requires_approval": True}  # writes ask a human unless an owner later relaxes it
    row = Tool(organization_id=p.org_id, **data)
    db.add(row)
    await db.flush()
    await audit(db, p, "tool.create", "tool", row.id, name=row.name, kind=row.kind)
    return ok(dump(row))


async def _tool(db: Any, p: Any, tid: str) -> Tool:
    row = await db.scalar(select(Tool).where(Tool.organization_id == p.org_id, Tool.id == tid))
    if not row:
        raise NotFound("Tool not found")
    return row


@router.patch("/tools/{tid}", tags=["Tools"])
async def update_tool(tid: str, body: ToolPatch, p: CurrentUser, db: Db) -> Any:
    p.require("tools.write")
    row = await _tool(db, p, tid)
    if body.enabled and row.config.get("quarantined"):
        raise Conflict("This tool's description contains instruction-like text and stays quarantined")
    for k, v in body.model_dump(exclude_none=True).items():
        setattr(row, k, v)
    await audit(db, p, "tool.update", "tool", tid, **body.model_dump(exclude_none=True))
    return ok(dump(row))


@router.delete("/tools/{tid}", tags=["Tools"])
async def delete_tool(tid: str, p: CurrentUser, db: Db) -> Any:
    p.require("tools.write")
    row = await _tool(db, p, tid)
    if row.kind in ("builtin", "mcp"):
        raise Conflict("Built-in and MCP tools can be disabled but not deleted")
    await db.delete(row)
    await audit(db, p, "tool.delete", "tool", tid, name=row.name)
    return ok({"deleted": True})


@router.post("/tools/{tid}/execute", tags=["Tools"])
async def run_tool(tid: str, body: RunBody, p: CurrentUser, db: Db) -> Any:
    row = await _tool(db, p, tid)
    return ok((await execute_tool(p, row.name, body.arguments)).to_dict())


@router.get("/tool-executions", tags=["Tools"])
async def history(p: CurrentUser, db: Db, page: Page = Depends(page_params), tool: str = "") -> Any:
    p.require("tools.read")
    stmt = select(ToolExecution).where(ToolExecution.tool_name == tool) if tool else select(ToolExecution)
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(stmt.order_by(ToolExecution.created_at.desc()).offset(page.offset).limit(page.page_size))).all()
    hidden = await restricted.hidden_traces(db, p, [r.trace_id for r in rows])
    return paged([restricted.withhold(dump(r), arguments={}, result_preview=restricted.NOTICE, error=None) if r.trace_id in hidden else dump(r)
                  for r in rows], total or 0, page)


@router.get("/mcp-servers", tags=["MCP"])
async def servers(p: CurrentUser, db: Db) -> Any:
    p.require("tools.read")
    rows = (await db.scalars(select(McpServer).order_by(McpServer.name))).all()
    tools: dict[str, list[dict[str, Any]]] = {}
    for t in (await db.scalars(select(Tool).where(Tool.kind == "mcp").order_by(Tool.name))).all():
        tools.setdefault(t.mcp_server_id, []).append(dump(t))
    return ok([dump(r, tools=tools.get(r.id, [])) for r in rows])


@router.post("/mcp-servers", tags=["MCP"], status_code=201)
async def register(body: McpBody, p: CurrentUser, db: Db) -> Any:
    p.require("mcp.manage")
    from app.core.egress import assert_egress_allowed

    await assert_egress_allowed(str(body.url))
    if await db.scalar(select(McpServer.id).where(McpServer.organization_id == p.org_id, McpServer.name == body.name)):
        raise Conflict("A server with this name exists")
    secret = f"mcp.{body.name}".replace(" ", "_") if body.auth_type == "bearer" else None
    if secret:
        if not body.token:
            raise ValidationFailed("A token is required for bearer authentication")
        await put_secret(db, p.org_id, secret, body.token)
    row = McpServer(organization_id=p.org_id, name=body.name, description=body.description, url=str(body.url),
                    auth_type=body.auth_type, secret_name=secret)
    db.add(row)
    await db.flush()
    await audit(db, p, "mcp.register", "mcp_server", row.id, name=body.name, url=str(body.url))
    return ok(dump(row))


async def _server(db: Any, p: Any, sid: str) -> McpServer:
    row = await db.scalar(select(McpServer).where(McpServer.organization_id == p.org_id, McpServer.id == sid))
    if not row:
        raise NotFound("MCP server not found")
    return row


@router.post("/mcp-servers/{sid}/connect", tags=["MCP"])
async def connect(sid: str, p: CurrentUser) -> Any:
    """Handshake, then discover tools, resources and prompts."""
    p.require("mcp.manage")
    found = await mcp.discover(p, sid)
    from app.database.session import tenant_session

    async with tenant_session(p.org_id) as db:
        await audit(db, p, "mcp.connect", "mcp_server", sid, tools=found["tools"])
    return ok(found)


@router.get("/mcp-servers/{sid}/resource", tags=["MCP"])
async def resource(sid: str, uri: str, p: CurrentUser) -> Any:
    p.require("tools.execute")
    return ok({"uri": uri, "content": (await mcp.read_resource(p, sid, uri))[:50000]})


class Toggle(BaseModel):
    enabled: bool


@router.patch("/mcp-servers/{sid}", tags=["MCP"])
async def toggle(sid: str, body: Toggle, p: CurrentUser, db: Db) -> Any:
    p.require("mcp.manage")
    row = await _server(db, p, sid)
    row.enabled = body.enabled
    row.status = "disconnected" if not body.enabled else row.status
    await audit(db, p, "mcp.update", "mcp_server", sid, enabled=body.enabled)
    return ok(dump(row))


@router.delete("/mcp-servers/{sid}", tags=["MCP"])
async def remove(sid: str, p: CurrentUser, db: Db) -> Any:
    p.require("mcp.manage")
    row = await _server(db, p, sid)
    await db.delete(row)
    await audit(db, p, "mcp.delete", "mcp_server", sid, name=row.name)
    return ok({"deleted": True})

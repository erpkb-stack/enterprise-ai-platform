from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, NotFound, ProviderError
from app.database.models import McpServer, Tool
from app.database.session import tenant_session
from app.mcp.client import with_session
from app.observability.tracing import span
from app.security import injection
from app.security.principal import Principal
from app.security.secrets import get_secret

_STOP = {"the", "a", "an", "of", "for", "and", "or", "to", "by", "in", "with", "its", "one", "all", "that", "is", "from", "on"}


async def _token(db: AsyncSession, server: McpServer) -> str | None:
    return await get_secret(db, server.organization_id, server.secret_name) if server.auth_type == "bearer" else None


async def discover(principal: Principal, server_id: str) -> dict[str, Any]:
    """Connect, read tools/resources/prompts and reconcile them with the tool registry."""
    org = principal.org_id
    async with tenant_session(org) as db:
        server = await db.scalar(select(McpServer).where(McpServer.organization_id == org, McpServer.id == server_id))
        if not server:
            raise NotFound("MCP server not found")
        token = await _token(db, server)

    async def probe(session: Any, init: Any) -> dict[str, Any]:
        caps = init.capabilities
        tools = (await session.list_tools()).tools if caps.tools else []
        resources = (await session.list_resources()).resources if caps.resources else []
        prompts = (await session.list_prompts()).prompts if caps.prompts else []
        return {"info": {"name": init.serverInfo.name, "version": init.serverInfo.version,
                         "protocol": init.protocolVersion},
                "tools": tools,
                "resources": [{"uri": str(r.uri), "name": r.name, "description": r.description or ""} for r in resources],
                "prompts": [{"name": p.name, "description": p.description or "",
                             "arguments": [a.name for a in p.arguments or []]} for p in prompts]}

    try:
        async with span(f"mcp discover {server.name}", "mcp", org, server=server.name):
            found = await with_session(server.url, token, probe)
    except AppError as exc:
        async with tenant_session(org) as db:
            row = await db.get(McpServer, server_id)
            row.status, row.status_detail = "error", exc.message
        raise
    names: list[str] = []
    async with tenant_session(org) as db:
        row = await db.get(McpServer, server_id)
        row.status, row.status_detail = "connected", f"{len(found['tools'])} tools"
        row.server_info, row.resources, row.prompts = found["info"], found["resources"], found["prompts"]
        row.last_connected_at = datetime.now(UTC)
        prefix = re.sub(r"[^a-z0-9]+", "_", row.name.lower()).strip("_")
        existing = {t.name: t for t in (await db.scalars(select(Tool).where(Tool.mcp_server_id == server_id))).all()}
        for t in found["tools"]:
            name = f"{prefix}__{t.name}"[:64]
            names.append(name)
            ann = t.annotations
            read_only = bool(ann and ann.readOnlyHint)
            destructive = bool(ann and ann.destructiveHint)
            desc = t.description or t.name
            # Descriptions reach the model, so a hostile one is quarantined rather than offered.
            poisoned = injection.scan(desc)
            tool = existing.get(name) or Tool(organization_id=org, name=name, kind="mcp", mcp_server_id=server_id)
            tool.description = desc[:800]
            tool.input_schema = t.inputSchema
            tool.config = {"remote_name": t.name, "output_schema": t.outputSchema, "quarantined": poisoned}
            tool.keywords = sorted({w for w in re.findall(r"[a-z]{3,}", f"{t.name.replace('_', ' ')} {desc}".lower())
                                    if w not in _STOP})[:30]
            if name not in existing:
                # Hints come from the server, so they may raise the risk level but the absence of one never lowers it.
                tool.risk = "low" if read_only else "high" if destructive else "medium"
                tool.requires_approval = not read_only
                tool.permission_code = "tools.execute" if read_only else "tools.execute.sensitive"
                db.add(tool)
            tool.enabled = not poisoned
        for name, tool in existing.items():
            if name not in names:
                tool.enabled = False
    return {"server": found["info"], "tools": names, "resources": found["resources"], "prompts": found["prompts"]}


async def call_tool(principal: Principal, tool: Tool, args: dict[str, Any]) -> Any:
    async with tenant_session(principal.org_id) as db:
        server = await db.get(McpServer, tool.mcp_server_id)
        if not server or not server.enabled:
            raise ProviderError("The MCP server for this tool is disabled", retryable=False)
        token = await _token(db, server)

    async def run(session: Any, _: Any) -> Any:
        res = await session.call_tool(tool.config["remote_name"], args)
        text = "\n".join(c.text for c in res.content if getattr(c, "text", None))
        if res.isError:
            raise ProviderError(f"MCP tool error: {text[:300]}", retryable=False)
        structured = res.structuredContent
        if structured and set(structured) == {"result"}:
            return structured["result"]
        return structured or text

    async with span(f"mcp call {tool.config['remote_name']}", "mcp", principal.org_id, server=server.name):
        return await with_session(server.url, token, run, tool.timeout_s)


async def read_resource(principal: Principal, server_id: str, uri: str) -> str:
    async with tenant_session(principal.org_id) as db:
        server = await db.get(McpServer, server_id)
        if not server:
            raise NotFound("MCP server not found")
        token = await _token(db, server)

    async def run(session: Any, _: Any) -> str:
        res = await session.read_resource(uri)
        return "\n".join(getattr(c, "text", "") for c in res.contents)

    return await with_session(server.url, token, run)

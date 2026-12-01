"""Reusable adapters that turn configuration into tools. Each refuses anything its configuration does not name."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from app.core.config import ROOT
from app.core.egress import assert_egress_allowed
from app.core.errors import PolicyViolation, ProviderError, ValidationFailed
from app.database.models import Tool
from app.database.session import tenant_session
from app.security.secrets import get_secret
from app.tools.base import ToolContext

MAX_BODY = 512_000


async def _headers(ctx: ToolContext, config: dict[str, Any]) -> dict[str, str]:
    headers = dict(config.get("headers") or {})
    if name := config.get("auth_secret"):
        async with tenant_session(ctx.org_id) as db:
            secret = await get_secret(db, ctx.org_id, name)
        if not secret:
            raise ValidationFailed(f"Secret {name} is not set")
        headers[config.get("auth_header", "Authorization")] = config.get("auth_format", "Bearer {}").format(secret)
    return headers


async def _request(method: str, url: str, config: dict[str, Any], **kw: Any) -> Any:
    await assert_egress_allowed(url)
    async with httpx.AsyncClient(timeout=config.get("timeout_s", 15), follow_redirects=False) as client:
        async with client.stream(method, url, **kw) as resp:
            body = b""
            async for chunk in resp.aiter_bytes():
                body += chunk
                if len(body) > MAX_BODY:
                    raise PolicyViolation("Response exceeds the size limit")
            if resp.status_code >= 400:
                raise ProviderError(f"Upstream returned HTTP {resp.status_code}", retryable=resp.status_code >= 500)
            if "json" in resp.headers.get("content-type", ""):
                return json.loads(body)
            return body.decode(errors="replace")


async def rest(ctx: ToolContext, tool: Tool, args: dict[str, Any]) -> Any:
    cfg = tool.config
    used: set[str] = set()

    def fill(m: re.Match[str]) -> str:
        used.add(m.group(1))
        return quote(str(args.get(m.group(1), "")), safe="")

    url = re.sub(r"\{(\w+)\}", fill, cfg["url"])
    rest_args = {k: v for k, v in args.items() if k not in used}
    method = cfg.get("method", "GET").upper()
    kw: dict[str, Any] = {"headers": await _headers(ctx, cfg)}
    kw["params" if method in ("GET", "DELETE") else "json"] = rest_args
    return await _request(method, url, cfg, **kw)


async def graphql(ctx: ToolContext, tool: Tool, args: dict[str, Any]) -> Any:
    """The document is fixed by the tool owner; callers supply variables only."""
    cfg = tool.config
    data = await _request("POST", cfg["url"], cfg, headers=await _headers(ctx, cfg),
                          json={"query": cfg["query"], "variables": args})
    if isinstance(data, dict) and data.get("errors"):
        raise ProviderError("GraphQL errors", {"errors": data["errors"][:3]}, retryable=False)
    return data.get("data") if isinstance(data, dict) else data


async def sql(ctx: ToolContext, tool: Tool, args: dict[str, Any]) -> Any:
    """A named, parameterised read-only query. Parameters are bound, never interpolated."""
    from app.analytics.service import run_named_query

    return await run_named_query(ctx.principal, tool.config["data_source"], tool.config["query"], args)


async def filesystem(ctx: ToolContext, tool: Tool, args: dict[str, Any]) -> Any:
    root = (ROOT / "var" / "sandbox" / ctx.org_id).resolve()
    target = (root / str(args.get("path", "."))).resolve()
    if target != root and root not in target.parents:
        raise PolicyViolation("Path is outside the sandbox")

    def read() -> Any:
        Path(root).mkdir(parents=True, exist_ok=True)
        if target.is_dir():
            return {"entries": sorted(p.name + ("/" if p.is_dir() else "") for p in target.iterdir())[:500]}
        if not target.is_file():
            return {"error": "not found"}
        if target.stat().st_size > MAX_BODY:
            raise PolicyViolation("File exceeds the size limit")
        return {"path": str(target.relative_to(root)), "content": target.read_text(errors="replace")}

    return await asyncio.to_thread(read)


async def search(ctx: ToolContext, tool: Tool, args: dict[str, Any]) -> Any:
    """Any search engine with a JSON endpoint: `results_path` picks the hits, `fields` maps them."""
    cfg = tool.config
    data = await _request("GET", cfg["url"], cfg, headers=await _headers(ctx, cfg),
                          params={**cfg.get("params", {}), cfg.get("query_param", "q"): args["query"]})
    for key in filter(None, cfg.get("results_path", "").split(".")):
        data = data.get(key, []) if isinstance(data, dict) else []
    fields = cfg.get("fields") or {}
    hits = data if isinstance(data, list) else [data]
    return [{k: h.get(v) for k, v in fields.items()} if fields else h for h in hits[: int(cfg.get("limit", 8))]]


ADAPTERS = {"rest": rest, "graphql": graphql, "sql": sql, "filesystem": filesystem, "search": search}

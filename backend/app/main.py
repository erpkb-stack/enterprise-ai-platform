from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import text
from starlette.exceptions import HTTPException

import app.tools.builtin  # noqa: F401  registers built-in tools
from app.api.v1 import (
    admin,
    agents,
    analytics,
    auth,
    budgets,
    evaluation,
    knowledge,
    memory,
    models,
    observability,
    tools,
    workflows,
)
from app.core.config import get_settings
from app.core.errors import AppError
from app.core.events import TERMINAL, bus
from app.core.logging import configure_logging, get_logger, request_id_var
from app.core.plugins import load_plugins
from app.core.redis import close_redis, get_redis
from app.database.session import dispose_engines, system_session, tenant_session
from app.observability import metrics
from app.observability.tracing import setup_otel
from app.security.auth import authenticate_bearer

log = get_logger("api")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    configure_logging(get_settings().log_level)
    setup_otel("eiaop-api")
    load_plugins()
    yield
    await close_redis()
    await dispose_engines()


app = FastAPI(title="Enterprise Intelligence & Agent Orchestration Platform", version="1.0.0", lifespan=lifespan,
              description="Agents, workflows, retrieval, analytics, evaluation and observability under one governed API.")
app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in get_settings().cors_origins.split(",")], allow_methods=["*"],
                   allow_headers=["Authorization", "Content-Type", "X-API-Key", "Idempotency-Key", "X-Request-ID"],
                   expose_headers=["X-Request-ID"])


def _error(status: int, code: str, message: str, details: Any = None) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message, "details": details or {}},
                         "meta": {"request_id": request_id_var.get()}}, status, headers={"X-Request-ID": request_id_var.get()})


class ContextMiddleware:
    """Request IDs, body limits, security headers and metrics. Plain ASGI so streaming responses are never buffered."""

    def __init__(self, inner: Any):
        self.inner = inner

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.inner(scope, receive, send)
            return
        headers = {k.decode().lower(): v.decode("latin1") for k, v in scope["headers"]}
        rid = headers.get("x-request-id", "")
        if not re.fullmatch(r"[A-Za-z0-9\-]{8,64}", rid):
            rid = uuid.uuid4().hex
        request_id_var.set(rid)
        started, status = time.perf_counter(), 500
        limit = (get_settings().max_upload_mb + 1) * 1_048_576
        if int(headers.get("content-length") or 0) > limit:
            await _error(413, "validation_error", "Request body is too large")(scope, receive, send)
            return

        async def wrapped(message: Any) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message["headers"] = [*message.get("headers", []), (b"x-request-id", rid.encode()), (b"x-content-type-options", b"nosniff"),
                                      (b"x-frame-options", b"DENY"), (b"referrer-policy", b"no-referrer"),
                                      (b"cache-control", b"no-store")]
            await send(message)

        try:
            await self.inner(scope, receive, wrapped)
        finally:
            route = getattr(scope.get("route"), "path", "unmatched")
            metrics.HTTP.labels(method=scope["method"], route=route, status=str(status)).observe(time.perf_counter() - started)


app.add_middleware(ContextMiddleware)


@app.exception_handler(AppError)
async def on_app_error(_: Request, exc: AppError) -> JSONResponse:
    return _error(exc.status, exc.code, exc.message, exc.details)


@app.exception_handler(RequestValidationError)
async def on_validation(_: Request, exc: RequestValidationError) -> JSONResponse:
    # `input` is dropped: it can echo a password or key back into logs.
    fields = [{"field": ".".join(str(x) for x in e["loc"][1:]), "message": e["msg"]} for e in exc.errors()]
    return _error(422, "validation_error", fields[0]["message"] if fields else "Invalid request", {"fields": fields})


@app.exception_handler(HTTPException)
async def on_http(_: Request, exc: HTTPException) -> JSONResponse:
    codes = {401: "unauthenticated", 403: "permission_denied", 404: "not_found", 405: "validation_error"}
    return _error(exc.status_code, codes.get(exc.status_code, "internal_error"), str(exc.detail))


@app.exception_handler(Exception)
async def on_crash(_: Request, exc: Exception) -> JSONResponse:
    from sqlalchemy.exc import DBAPIError, IntegrityError

    if isinstance(exc, IntegrityError):
        return _error(409, "conflict", "This conflicts with an existing record")
    if isinstance(exc, DBAPIError) and "invalid input syntax for type uuid" in str(exc.orig) or "invalid UUID" in str(exc):
        return _error(404, "not_found", "Not found")
    log.exception("unhandled error", exc_info=exc)
    return _error(500, "internal_error", "Something went wrong. Quote the request ID when reporting this.")


api = APIRouter(prefix="/api/v1")
for module in (auth, budgets, agents, workflows, tools, models, knowledge, memory, analytics, evaluation, observability, admin):
    api.include_router(module.router)
app.include_router(api)


@app.get("/health/live", tags=["Health"])
async def live() -> Any:
    return {"status": "ok"}


@app.get("/health/ready", tags=["Health"])
async def ready() -> Response:
    checks: dict[str, str] = {}
    try:
        async with system_session() as db:
            await db.execute(text("SELECT 1"))
        checks["postgres"] = "ok"
    except Exception as exc:
        checks["postgres"] = type(exc).__name__
    try:
        await asyncio.wait_for(get_redis().ping(), 2)
        checks["redis"] = "ok"
    except Exception as exc:
        checks["redis"] = type(exc).__name__
    good = checks["postgres"] == "ok"  # Redis loss degrades live progress and rate limits; it does not stop work.
    return JSONResponse({"status": "ready" if good else "unready", "checks": checks}, 200 if good else 503)


@app.get("/metrics", include_in_schema=False)
async def prom() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.websocket("/api/v1/ws/events")
async def ws_events(ws: WebSocket) -> None:
    """First message: {"token", "topic": "exec:<id>" | "wf:<id>" | "eval:<id>" | "sql:<id>"}. Then events until terminal."""
    await ws.accept()
    try:
        hello = json.loads(await asyncio.wait_for(ws.receive_text(), 10))
        p, _ = await authenticate_bearer(hello["token"])
        kind, _, ident = hello["topic"].partition(":")
        table, perm = {"exec": ("agent_executions", "agents.read"), "wf": ("workflow_executions", "workflows.read"),
                       "eval": ("evaluation_runs", "evaluation.read"), "sql": ("sql_queries", "analytics.query")}[kind]
        p.require(perm)
        async with tenant_session(p.org_id) as db:  # RLS decides whether this tenant may watch the topic
            # Only the person a run belongs to may watch it live: what it streams may come from documents only they can read.
            owner = "created_by" if kind == "eval" else "user_id"
            if not await db.scalar(text(f"SELECT 1 FROM {table} WHERE id = CAST(:i AS uuid) AND {owner} = CAST(:u AS uuid)"),
                                   {"i": str(uuid.UUID(ident)), "u": p.user_id}):
                await ws.close(4404)
                return
    except (AppError, KeyError, ValueError, TimeoutError):
        await ws.close(4401)
        return
    try:
        async for ev in bus.subscribe(hello["topic"]):
            await ws.send_json(ev)
            if ev["type"] in TERMINAL:
                break
        await ws.close()
    except (WebSocketDisconnect, RuntimeError):
        pass

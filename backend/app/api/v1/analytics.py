from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.analytics import service, stats
from app.analytics.datasources import get_adapter
from app.api.deps import CurrentUser, Db, dump
from app.api.v1.agents import follow, sse
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.core.responses import Page, ok, page_params, paged
from app.database.models import DataSource, Insight, SqlQuery
from app.database.session import tenant_session
from app.security.audit import audit
from app.security.secrets import put_secret
from app.workers.queue import enqueue

router = APIRouter(tags=["Analytics"])


class SourceBody(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    kind: Literal["postgresql", "mysql", "sqlite"]
    description: str = ""
    dsn: str = Field(min_length=5, max_length=1000)
    policy: dict[str, Any] = {}
    semantic_layer: dict[str, Any] = {}


class SourcePatch(BaseModel):
    description: str | None = None
    policy: dict[str, Any] | None = None
    semantic_layer: dict[str, Any] | None = None
    enabled: bool | None = None


class Ask(BaseModel):
    question: str = Field(min_length=2, max_length=2000)
    data_source: str | None = None
    model: str | None = None
    interpret: bool = True


class SqlBody(BaseModel):
    sql: str = Field(min_length=6, max_length=8000)
    data_source: str
    question: str = ""


@router.get("/data-sources")
async def sources(p: CurrentUser, db: Db) -> Any:
    p.require("analytics.query")
    rows = (await db.scalars(select(DataSource).order_by(DataSource.name))).all()
    return ok([dump(r, "dsn_secret") for r in rows])


@router.post("/data-sources", status_code=201)
async def create_source(body: SourceBody, p: CurrentUser, db: Db) -> Any:
    """Connects before saving, so a stored source is one that worked."""
    p.require("analytics.manage")
    if body.kind == "sqlite":
        raise ValidationFailed("SQLite sources refer to server files and are added by deployment configuration only")
    if await db.scalar(select(DataSource.id).where(DataSource.organization_id == p.org_id, DataSource.name == body.name)):
        raise Conflict("A data source with this name exists")
    schema = await get_adapter(body.kind, body.dsn).introspect()
    secret = f"datasource.{body.name}".replace(" ", "_").lower()
    await put_secret(db, p.org_id, secret, body.dsn)
    row = DataSource(organization_id=p.org_id, name=body.name, kind=body.kind, description=body.description, dsn_secret=secret,
                     policy={**service.DEFAULT_POLICY, **body.policy}, semantic_layer=body.semantic_layer, schema_cache=schema,
                     schema_cached_at=datetime.now(UTC))
    db.add(row)
    await db.flush()
    await audit(db, p, "data_source.create", "data_source", row.id, name=body.name, kind=body.kind)
    return ok(dump(row, "dsn_secret"))


@router.patch("/data-sources/{sid}")
async def update_source(sid: str, body: SourcePatch, p: CurrentUser, db: Db) -> Any:
    p.require("analytics.manage")
    row = await db.scalar(select(DataSource).where(DataSource.organization_id == p.org_id, DataSource.id == sid))
    if not row:
        raise NotFound("Data source not found")
    for k, v in body.model_dump(exclude_none=True).items():
        setattr(row, k, v)
    await audit(db, p, "data_source.update", "data_source", sid, fields=sorted(body.model_dump(exclude_none=True)))
    return ok(dump(row, "dsn_secret"))


@router.post("/data-sources/{sid}/refresh")
async def refresh(sid: str, p: CurrentUser) -> Any:
    p.require("analytics.manage")
    src, adapter = await service.load_source(p, sid)
    return ok(dump(await service.refresh_schema(p, src.id, adapter), "dsn_secret"))


@router.post("/analytics/ask", status_code=202)
async def ask(body: Ask, p: CurrentUser) -> Any:
    row = await service.create_query(p, body.question, body.data_source)
    async with tenant_session(p.org_id) as db:
        await enqueue(db, p.org_id, "analytics.run", {"query_id": row.id, "model": body.model, "interpret": body.interpret},
                      user_id=p.user_id, max_attempts=1)
    return ok({"id": row.id, "status": row.status})


@router.post("/analytics/validate")
async def validate(body: SqlBody, p: CurrentUser) -> Any:
    p.require("analytics.query")
    src, adapter = await service.load_source(p, body.data_source)
    g = service.check(p, src, adapter, body.sql)
    return ok({"sql": g.sql, "tables": g.tables, "columns": g.columns, "checks": g.checks,
               "estimated_cost": await adapter.estimate_cost(g.sql)})


@router.post("/analytics/execute")
async def execute(body: SqlBody, p: CurrentUser) -> Any:
    p.require("analytics.sql")
    q = await service.create_query(p, body.question or "Hand-written SQL", body.data_source)
    await service.run_query(p, q.id, sql_override=body.sql, interpret=False)
    return ok(await service.query_detail(p, q.id))


@router.get("/analytics/queries")
async def queries(p: CurrentUser, db: Db, page: Page = Depends(page_params)) -> Any:
    p.require("analytics.query")
    stmt = select(SqlQuery).where(SqlQuery.user_id == p.user_id)
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(stmt.order_by(SqlQuery.created_at.desc()).offset(page.offset).limit(page.page_size))).all()
    return paged([dump(r, "rows", "steps", "result") for r in rows], total or 0, page)


@router.get("/analytics/queries/{qid}")
async def query(qid: str, p: CurrentUser) -> Any:
    p.require("analytics.query")
    return ok(await service.query_detail(p, qid))


@router.get("/analytics/queries/{qid}/events")
async def query_events(qid: str, p: CurrentUser) -> Any:
    p.require("analytics.query")
    await service.query_detail(p, qid)

    async def status() -> str:
        return (await service.query_detail(p, qid))["status"]

    return sse(follow(f"sql:{qid}", {"completed", "failed"}, status))


class ExploreBody(BaseModel):
    query_id: str
    kind: Literal["summary", "correlation", "forecast", "outliers"]
    column: str | None = None
    periods: int = Field(3, ge=1, le=12)


@router.post("/analytics/explore")
async def explore(body: ExploreBody, p: CurrentUser) -> Any:
    """Further statistics on a stored result. Deterministic; nothing is re-queried."""
    p.require("analytics.query")
    d = await service.query_detail(p, body.query_id)
    kinds = stats.classify_columns(d["columns"], d["rows"])
    if body.kind == "correlation":
        return ok({"correlations": stats.correlations(d["columns"], d["rows"], kinds["numeric"])})
    col = body.column or (kinds["numeric"][0] if kinds["numeric"] else None)
    if col not in kinds["numeric"]:
        raise ValidationFailed("Choose a numeric column", {"numeric": kinds["numeric"]})
    vals = [float(r[d["columns"].index(col)]) for r in d["rows"] if r[d["columns"].index(col)] is not None]
    if body.kind == "summary":
        return ok({"column": col, "summary": stats.describe(vals), "trend": stats.trend(vals)})
    if body.kind == "outliers":
        return ok({"column": col, "outliers": stats.robust_outliers(vals), "n": len(vals), "minimum_n": 8})
    f = stats.forecast(vals, body.periods)
    return ok({"column": col, "forecast": f, "reason": None if f else "At least six points are needed", "method": "linear, 95% interval"})


@router.get("/analytics/insights")
async def insights(p: CurrentUser, db: Db, page: Page = Depends(page_params)) -> Any:
    p.require("analytics.query")
    stmt = select(Insight, SqlQuery.question).join(SqlQuery, SqlQuery.id == Insight.query_id).where(SqlQuery.user_id == p.user_id)
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.execute(stmt.order_by(Insight.created_at.desc()).offset(page.offset).limit(page.page_size))).all()
    return paged([dump(i, question=q) for i, q in rows], total or 0, page)

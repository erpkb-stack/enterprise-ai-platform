from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import func, select, text

from app.api.deps import CurrentUser, Db, dump
from app.core.errors import NotFound
from app.core.responses import Page, ok, page_params, paged
from app.database.models import TraceSpan, UsageMetric
from app.observability import service
from app.security import restricted

router = APIRouter(tags=["Observability"])


def _h(hours: int) -> int:
    return max(1, min(hours, 24 * 90))


@router.get("/observability/summary")
async def summary(p: CurrentUser, db: Db, hours: int = 168) -> Any:
    p.require("observability.read")
    return ok(await service.summary(db, _h(hours)))


@router.get("/observability/timeseries")
async def timeseries(p: CurrentUser, db: Db, hours: int = 168) -> Any:
    p.require("observability.read")
    return ok(await service.timeseries(db, _h(hours)))


@router.get("/observability/health")
async def health(p: CurrentUser, db: Db, hours: int = 168) -> Any:
    p.require("observability.read")
    return ok({**await service.health(db, _h(hours)), "resources": await service.resources(),
               "cost_opportunities": await service.cost_opportunities(db)})


_SAFE = ("status", "latency_ms", "queue_ms", "input_tokens", "output_tokens", "ttft_ms", "cost_usd", "finish_reason", "provider", "attempt", "hits")


def _shown(r: TraceSpan, hidden: set[str], **extra: Any) -> dict[str, Any]:
    d = dump(r, **extra)
    if r.trace_id not in hidden:
        return d
    return restricted.withhold(d, attributes={k: v for k, v in (r.attributes or {}).items() if k in _SAFE})


@router.get("/observability/traces")
async def traces(p: CurrentUser, db: Db, page: Page = Depends(page_params), kind: str = "", status: str = "", q: str = "") -> Any:
    p.require("observability.read")
    stmt = select(TraceSpan).where(TraceSpan.parent_span_id.is_(None))
    if not kind and not q:
        stmt = stmt.where(TraceSpan.kind.not_in(["embedding", "memory"]))  # incidental work; still reachable by filter
    if kind:
        stmt = stmt.where(TraceSpan.kind == kind)
    if status:
        stmt = stmt.where(TraceSpan.status == status)
    if q:
        stmt = stmt.where(TraceSpan.name.icontains(q, autoescape=True) | (TraceSpan.trace_id == q))
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(stmt.order_by(TraceSpan.started_at.desc()).offset(page.offset).limit(page.page_size))).all()
    ids = [r.trace_id for r in rows]
    agg = {r.trace_id: r for r in (await db.execute(text("""
        SELECT trace_id, count(*) spans, count(*) FILTER (WHERE status='error') errors, count(*) FILTER (WHERE kind='model') models,
          count(*) FILTER (WHERE kind='tool') tools FROM trace_spans WHERE trace_id = ANY(:ids) GROUP BY 1"""), {"ids": ids})).all()}
    hidden = await restricted.hidden_traces(db, p, ids)
    return paged([_shown(r, hidden, spans=agg[r.trace_id].spans, errors=agg[r.trace_id].errors, model_calls=agg[r.trace_id].models,
                       tool_calls=agg[r.trace_id].tools) for r in rows], total or 0, page)


@router.get("/observability/traces/{trace_id}")
async def trace(trace_id: str, p: CurrentUser, db: Db) -> Any:
    p.require("observability.read")
    rows = (await db.scalars(select(TraceSpan).where(TraceSpan.trace_id == trace_id).order_by(TraceSpan.started_at))).all()
    if not rows:
        raise NotFound("Trace not found")
    hidden = await restricted.hidden_traces(db, p, [trace_id])
    return ok([_shown(r, hidden) for r in rows])


@router.get("/usage")
async def usage(p: CurrentUser, db: Db, days: int = 30) -> Any:
    p.require("observability.read")
    rows = (await db.execute(select(
        UsageMetric.day, UsageMetric.model_name, UsageMetric.agent_key, UsageMetric.requests, UsageMetric.failures, UsageMetric.input_tokens,
        UsageMetric.output_tokens, UsageMetric.cost_usd, UsageMetric.unpriced_requests)
        .where(UsageMetric.day > func.current_date() - max(1, min(days, 365))).order_by(UsageMetric.day))).all()
    return ok([dict(r._mapping) for r in rows])

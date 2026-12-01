"""Aggregates behind the dashboards. Every number is a query over stored rows; absent data is null, never zero-filled."""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import get_redis


async def summary(db: AsyncSession, hours: int) -> dict[str, Any]:
    q = {"h": hours}
    ex = (await db.execute(text("""
        SELECT count(*) n, count(*) FILTER (WHERE status='completed') ok, count(*) FILTER (WHERE status='failed') bad,
          count(*) FILTER (WHERE status IN ('queued','running')) active, count(*) FILTER (WHERE status='waiting_approval') waiting,
          avg(latency_ms) FILTER (WHERE status='completed') avg_ms,
          percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status='completed') p50,
          percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status='completed') p95,
          percentile_cont(0.99) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status='completed') p99
        FROM agent_executions WHERE created_at > now() - make_interval(hours => :h)"""), q)).one()
    wf = (await db.execute(text("""
        SELECT count(*) n, count(*) FILTER (WHERE status='completed') ok, count(*) FILTER (WHERE status='failed') bad,
          count(*) FILTER (WHERE status IN ('queued','running')) active, count(*) FILTER (WHERE status='waiting_approval') waiting
        FROM workflow_executions WHERE created_at > now() - make_interval(hours => :h)"""), q)).one()
    mr = (await db.execute(text("""
        SELECT count(*) n, count(*) FILTER (WHERE status<>'ok') bad, coalesce(sum(input_tokens),0) ti, coalesce(sum(output_tokens),0) tok,
          sum(cost_usd) cost, count(*) FILTER (WHERE cost_usd IS NULL AND status='ok') unpriced, count(*) FILTER (WHERE attempt>1) retries,
          count(*) FILTER (WHERE fallback_from IS NOT NULL) fallbacks,
          percentile_cont(0.5) WITHIN GROUP (ORDER BY ttft_ms) ttft
        FROM model_requests WHERE created_at > now() - make_interval(hours => :h)"""), q)).one()
    tl = (await db.execute(text("""
        SELECT count(*) n, count(*) FILTER (WHERE status='ok') ok, count(*) FILTER (WHERE status='denied') denied
        FROM tool_executions WHERE created_at > now() - make_interval(hours => :h)"""), q)).one()
    gr = (await db.execute(text("""
        SELECT avg((a->>'grounded_rate')::float) g, avg((a->>'citation_accuracy')::float) c, count(*) n
        FROM agent_executions, jsonb_array_elements(artifacts) a
        WHERE a->>'type'='grounding' AND coalesce(idempotency_key,'') NOT LIKE 'eval:%' AND created_at > now() - make_interval(hours => :h)"""), q)).one()
    rt = (await db.execute(text("""
        SELECT r.summary->'metrics' m, r.finished_at at FROM evaluation_runs r JOIN evaluation_datasets d ON d.id=r.dataset_id
        WHERE d.kind='retrieval' AND r.status='completed' ORDER BY r.created_at DESC LIMIT 1"""))).first()
    inv = (await db.execute(text("""
        SELECT (SELECT count(*) FROM agents WHERE status='active') agents, (SELECT count(*) FROM workflow_definitions WHERE status='active') workflows,
          (SELECT count(*) FROM tools WHERE enabled) tools, (SELECT count(*) FROM mcp_servers WHERE status='connected') mcp,
          (SELECT count(*) FROM mcp_servers) mcp_total,
          (SELECT count(*) FROM documents WHERE status='ready') documents, (SELECT coalesce(sum(chunk_count),0) FROM documents) chunks,
          (SELECT count(*) FROM memory_records WHERE superseded_by IS NULL AND type='shared') shared_memory,
          (SELECT count(*) FROM models WHERE enabled) models, (SELECT count(*) FROM model_providers) providers,
          (SELECT count(*) FROM data_sources WHERE enabled) sources, (SELECT count(*) FROM evaluation_datasets) datasets,
          (SELECT count(*) FROM audit_events) audit, (SELECT count(*) FROM approvals WHERE status='pending') approvals"""))).one()
    done = ex.ok + ex.bad
    return {
        "window_hours": hours,
        "inventory": {**inv._mapping, "chunks": int(inv.chunks)},
        "agents": {"executions": ex.n, "completed": ex.ok, "failed": ex.bad, "active": ex.active, "waiting": ex.waiting,
                   "success_rate": ex.ok / done if done else None, "avg_ms": ex.avg_ms, "p50_ms": ex.p50, "p95_ms": ex.p95, "p99_ms": ex.p99},
        "workflows": {"executions": wf.n, "completed": wf.ok, "failed": wf.bad, "active": wf.active, "waiting": wf.waiting},
        "models": {"requests": mr.n, "failed": mr.bad, "input_tokens": mr.ti, "output_tokens": mr.tok, "cost_usd": mr.cost,
                   "unpriced_requests": mr.unpriced, "retries": mr.retries, "fallbacks": mr.fallbacks, "ttft_p50_ms": mr.ttft},
        "tools": {"calls": tl.n, "success_rate": tl.ok / tl.n if tl.n else None, "denied": tl.denied},
        "retrieval": {"grounded_rate": gr.g, "citation_accuracy": gr.c, "samples": gr.n,
                      "benchmark": {k: v["mean"] for k, v in rt.m.items()} if rt and rt.m else None,
                      "benchmark_at": rt.at if rt else None}}


async def timeseries(db: AsyncSession, hours: int) -> list[dict[str, Any]]:
    bucket = "hour" if hours <= 72 else "day"
    step = "1 hour" if bucket == "hour" else "1 day"
    rows = (await db.execute(text(f"""
        WITH b AS (SELECT generate_series(date_trunc('{bucket}', now() - make_interval(hours => :h)), date_trunc('{bucket}', now()), interval '{step}') t),
        e AS (SELECT date_trunc('{bucket}', created_at) t, count(*) FILTER (WHERE status='completed') ok, count(*) FILTER (WHERE status='failed') bad,
              percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) p50, percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) p95
              FROM agent_executions WHERE created_at > now() - make_interval(hours => :h) GROUP BY 1),
        m AS (SELECT date_trunc('{bucket}', created_at) t, sum(input_tokens) ti, sum(output_tokens) tok, sum(cost_usd) cost, count(*) n,
              count(*) FILTER (WHERE status<>'ok') bad FROM model_requests WHERE created_at > now() - make_interval(hours => :h) GROUP BY 1),
        x AS (SELECT date_trunc('{bucket}', created_at) t, count(*) n, count(*) FILTER (WHERE status<>'ok') bad FROM tool_executions
              WHERE created_at > now() - make_interval(hours => :h) GROUP BY 1)
        SELECT b.t, coalesce(e.ok,0) completed, coalesce(e.bad,0) failed, e.p50, e.p95, coalesce(m.ti,0) input_tokens,
          coalesce(m.tok,0) output_tokens, m.cost, coalesce(m.n,0) model_calls, coalesce(m.bad,0) model_errors, coalesce(x.n,0) tool_calls,
          coalesce(x.bad,0) tool_errors
        FROM b LEFT JOIN e USING (t) LEFT JOIN m USING (t) LEFT JOIN x USING (t) ORDER BY 1"""), {"h": hours})).all()
    return [dict(r._mapping) for r in rows]


async def health(db: AsyncSession, hours: int) -> dict[str, Any]:
    q = {"h": hours}

    async def rows(sql: str) -> list[dict[str, Any]]:
        return [dict(r._mapping) for r in (await db.execute(text(sql), q)).all()]

    return {
        "agents": await rows("""SELECT a.name, a.slug, count(*) runs, count(*) FILTER (WHERE e.status='failed') failed,
            avg((e.status='completed')::int) FILTER (WHERE e.status IN ('completed','failed')) success_rate,
            percentile_cont(0.95) WITHIN GROUP (ORDER BY e.latency_ms) p95_ms, max(e.created_at) last_run
            FROM agent_executions e JOIN agents a ON a.id=e.agent_id WHERE e.created_at > now() - make_interval(hours => :h)
            GROUP BY 1,2 ORDER BY runs DESC LIMIT 20"""),
        "models": await rows("""SELECT model_name, provider_kind, count(*) requests, avg((status='ok')::int) success_rate,
            percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) p50_ms, percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) p95_ms,
            percentile_cont(0.99) WITHIN GROUP (ORDER BY latency_ms) p99_ms, percentile_cont(0.5) WITHIN GROUP (ORDER BY ttft_ms) ttft_ms,
            sum(input_tokens+output_tokens) tokens, sum(cost_usd) cost_usd
            FROM model_requests WHERE created_at > now() - make_interval(hours => :h) GROUP BY 1,2 ORDER BY requests DESC"""),
        "tools": await rows("""SELECT tool_name, count(*) calls, avg((status='ok')::int) success_rate, count(*) FILTER (WHERE status='denied') denied,
            percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) p95_ms FROM tool_executions
            WHERE created_at > now() - make_interval(hours => :h) GROUP BY 1 ORDER BY calls DESC LIMIT 20"""),
        "retrieval": await rows("""SELECT attributes->>'mode' AS mode, count(*) n, percentile_cont(0.5) WITHIN GROUP (ORDER BY duration_ms) p50_ms,
            percentile_cont(0.95) WITHIN GROUP (ORDER BY duration_ms) p95_ms, avg((attributes->>'hits')::float) avg_hits
            FROM trace_spans WHERE kind='retrieval' AND created_at > now() - make_interval(hours => :h) GROUP BY 1"""),
        "errors": await rows("""SELECT error_code, count(*) n, max(created_at) last FROM agent_executions
            WHERE error_code IS NOT NULL AND created_at > now() - make_interval(hours => :h) GROUP BY 1 ORDER BY n DESC"""),
        "queue": await rows("""SELECT kind, status, count(*) n FROM jobs WHERE created_at > now() - make_interval(hours => :h)
            GROUP BY 1,2 ORDER BY 1,2"""),
    }


async def resources() -> dict[str, Any]:
    """Process and store utilisation as reported by the operating system and the stores themselves."""
    import os
    import resource
    import sys

    from app.database.session import system_session

    usage = resource.getrusage(resource.RUSAGE_SELF)
    out: dict[str, Any] = {"api": {"cpu_seconds": usage.ru_utime + usage.ru_stime,
                                   "peak_rss_mb": usage.ru_maxrss / (1_048_576 if sys.platform == "darwin" else 1024),
                                   "load_1m": os.getloadavg()[0], "cpus": os.cpu_count()}}
    async with system_session() as db:
        r = (await db.execute(text("""SELECT pg_database_size(current_database())/1048576.0 mb, (SELECT count(*) FROM pg_stat_activity
            WHERE datname=current_database()) conns, (SELECT setting::int FROM pg_settings WHERE name='max_connections') max_conns"""))).one()
        out["postgres"] = {"size_mb": float(r.mb), "connections": r.conns, "max_connections": r.max_conns}
    try:
        info = await get_redis().info("memory")
        out["redis"] = {"used_mb": info["used_memory"] / 1_048_576, "max_mb": info["maxmemory"] / 1_048_576}
    except Exception:
        out["redis"] = None
    return out


async def cost_opportunities(db: AsyncSession) -> list[dict[str, Any]]:
    """Findings are stated only when the data supports them."""
    out: list[dict[str, Any]] = []
    for r in (await db.execute(text("""
        SELECT a.name, avg(e.input_tokens) i, avg(e.output_tokens) o, count(*) n FROM agent_executions e JOIN agents a ON a.id=e.agent_id
        WHERE e.status='completed' AND e.created_at > now() - interval '30 days' GROUP BY 1 HAVING count(*) >= 5"""))).all():
        if r.i and r.o and r.i > 12 * r.o:
            out.append({"area": r.name, "finding": f"Reads {r.i / r.o:.0f} input tokens per output token over {r.n} runs.",
                        "action": "Lower top_k or context_tokens, then re-run its evaluation."})
    for r in (await db.execute(text("""
        SELECT model_name, count(*) FILTER (WHERE status<>'ok') bad, count(*) n FROM model_requests
        WHERE created_at > now() - interval '7 days' GROUP BY 1 HAVING count(*) >= 10"""))).all():
        if r.bad / r.n > 0.05:
            out.append({"area": r.model_name, "finding": f"{r.bad} of {r.n} requests failed; retries spend tokens.",
                        "action": "Check provider health or add a fallback."})
    un = await db.scalar(text("SELECT count(DISTINCT model_name) FROM model_requests WHERE cost_usd IS NULL AND provider_kind NOT IN ('ollama','test_engine')"))
    if un:
        out.append({"area": "Pricing", "finding": f"{un} hosted model(s) have no price.", "action": "Enter rates in Model Gateway so cost routing can work."})
    return out

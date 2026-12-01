from __future__ import annotations

import ast
import math
import operator
from datetime import UTC, datetime
from typing import Any

from app.core.errors import NotFound, ValidationFailed
from app.core.plugins import registry
from app.tools.base import BuiltinTool, ToolContext, obj

STR: dict[str, Any] = {"type": "string"}
_OPS: dict[type, Any] = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
                         ast.Mod: operator.mod, ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos,
                         ast.FloorDiv: operator.floordiv}
_FNS = {"sqrt": math.sqrt, "log": math.log, "exp": math.exp, "abs": abs, "round": round, "min": min, "max": max}


def _eval(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, int | float):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        a, b = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and (abs(b) > 64 or abs(a) > 1e6):
            raise ValidationFailed("Exponent too large")
        return _OPS[type(node.op)](a, b)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.operand))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FNS and not node.keywords:
        return _FNS[node.func.id](*[_eval(a) for a in node.args])
    raise ValidationFailed("Only arithmetic is allowed")


async def calculate(_: ToolContext, a: dict[str, Any]) -> Any:
    try:
        return {"expression": a["expression"], "result": _eval(ast.parse(a["expression"][:200], mode="eval"))}
    except (SyntaxError, ZeroDivisionError, OverflowError, ValueError) as exc:
        raise ValidationFailed(f"Cannot evaluate: {exc}") from exc


async def current_time(_: ToolContext, a: dict[str, Any]) -> Any:
    return {"utc": datetime.now(UTC).isoformat(timespec="seconds")}


async def knowledge_search(ctx: ToolContext, a: dict[str, Any]) -> Any:
    from app.retrieval.service import retrieve

    r = await retrieve(ctx.principal, a["query"])
    hits = [h.to_dict(i) for i, h in enumerate(r.hits, 1)]
    return {"results": [{"n": h["n"], "title": h["title"], "text": h["context"]} for h in hits],
            "_artifacts": [{"type": "sources", "items": hits}]}


async def analytics_query(ctx: ToolContext, a: dict[str, Any]) -> Any:
    from app.analytics import service

    q = await service.create_query(ctx.principal, a["question"], a.get("data_source"), ctx.execution_id)
    await service.run_query(ctx.principal, q.id, interpret=False)
    d = await service.query_detail(ctx.principal, q.id)
    return {"columns": d["columns"], "rows": d["rows"][:12], "row_count": d["row_count"], "sql": d["sql"],
            "findings": [i["text"] for i in d["insights"]],
            "_artifacts": [{"type": "sql_query", "query_id": q.id}]}


async def _ops(ctx: ToolContext, sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    from app.analytics.service import run_named_query

    try:
        return await run_named_query(ctx.principal, "Operations telemetry", sql, params or {})
    except NotFound as exc:
        raise NotFound("No 'Operations telemetry' data source is connected") from exc


def _hours(a: dict[str, Any]) -> int:
    return max(1, min(int(a.get("hours") or 48), 336))


async def search_logs(ctx: ToolContext, a: dict[str, Any]) -> Any:
    h = _hours(a)
    base = "FROM ops_logs WHERE ts > (SELECT max(ts) FROM ops_logs) - make_interval(hours => CAST(:h AS int))"
    summary = await _ops(ctx, f"""SELECT service, level, message, count(*) AS occurrences, min(ts) AS first_seen,
        max(ts) AS last_seen {base} AND level IN ('ERROR','WARN') GROUP BY 1,2,3 ORDER BY occurrences DESC LIMIT 6""", {"h": h})
    prior = await _ops(ctx, """SELECT count(*) AS n FROM ops_logs WHERE level='ERROR' AND ts <= (SELECT max(ts) FROM ops_logs)
        - make_interval(hours => CAST(:h AS int)) AND ts > (SELECT max(ts) FROM ops_logs) - make_interval(hours => CAST(:h2 AS int))""",
        {"h": h, "h2": h * 2})
    now = await _ops(ctx, f"SELECT count(*) AS n {base} AND level='ERROR'", {"h": h})
    return {"window_hours": h, "errors_in_window": now[0]["n"], "errors_in_previous_window": prior[0]["n"], "top": summary}


async def metric_summary(ctx: ToolContext, a: dict[str, Any]) -> Any:
    """Compare the most recent 24 hours with the week before, per service and metric."""
    rows = await _ops(ctx, """
        WITH m AS (SELECT max(ts) AS t FROM ops_metrics),
        r AS (SELECT service, metric, avg(value) AS v FROM ops_metrics, m WHERE ts > t - interval '24 hours' GROUP BY 1,2),
        b AS (SELECT service, metric, avg(value) AS v, stddev_samp(value) AS sd FROM ops_metrics, m
              WHERE ts <= t - interval '24 hours' GROUP BY 1,2)
        SELECT r.service, r.metric, round(b.v::numeric,2) AS baseline, round(r.v::numeric,2) AS last_24h,
               round(((r.v-b.v)/nullif(b.v,0)*100)::numeric,1) AS change_percent, round(((r.v-b.v)/nullif(b.sd,0))::numeric,1) AS z
        FROM r JOIN b USING (service, metric) ORDER BY abs((r.v-b.v)/nullif(b.sd,0)) DESC NULLS LAST LIMIT 6""")
    onset = await _ops(ctx, """SELECT min(ts) AS onset FROM ops_metrics WHERE metric='p95_latency_ms' AND service='checkout-api'
        AND value > 2 * (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY value) FROM ops_metrics
                         WHERE metric='p95_latency_ms' AND service='checkout-api')""")
    return {"comparison": rows, "checkout_latency_first_exceeded_twice_median_at": onset[0]["onset"] if onset else None}


async def database_health(ctx: ToolContext, a: dict[str, Any]) -> Any:
    rows = await _ops(ctx, """
        WITH m AS (SELECT max(ts) AS t FROM ops_query_stats)
        SELECT fingerprint, round(avg(mean_ms) FILTER (WHERE ts <= t - interval '24 hours')::numeric,1) AS baseline_ms,
               round(avg(mean_ms) FILTER (WHERE ts > t - interval '24 hours')::numeric,1) AS last_24h_ms,
               round(avg(rows_examined) FILTER (WHERE ts <= t - interval '24 hours')) AS baseline_rows_examined,
               round(avg(rows_examined) FILTER (WHERE ts > t - interval '24 hours')) AS last_24h_rows_examined,
               mode() WITHIN GROUP (ORDER BY plan) FILTER (WHERE ts > t - interval '24 hours') AS current_plan,
               mode() WITHIN GROUP (ORDER BY plan) FILTER (WHERE ts <= t - interval '24 hours') AS previous_plan
        FROM ops_query_stats, m GROUP BY 1 ORDER BY 3 DESC NULLS LAST LIMIT 4""")
    changes = await _ops(ctx, "SELECT ts AS at, change, author FROM ops_changes ORDER BY ts DESC LIMIT 4")
    return {"queries": rows, "recent_changes": changes}


async def quality_report(ctx: ToolContext, a: dict[str, Any]) -> Any:
    from app.evaluations.service import latest_regression_report

    return await latest_regression_report(ctx.principal, a.get("agent"))


async def publish_shared_memory(ctx: ToolContext, a: dict[str, Any]) -> Any:
    from app.memory import service

    row = await service.create(ctx.principal, "shared", a["content"], agent_id=None,
                               provenance={"source": "agent_tool", "execution_id": ctx.execution_id})
    return {"memory_id": row.id, "published": True}


BUILTINS = [
    BuiltinTool("calculate", "Evaluate an arithmetic expression exactly.", obj(["expression"], expression=STR), calculate,
                keywords=["calculate", "compute", "arithmetic", "multiply", "divide", "percent", "math"]),
    BuiltinTool("current_time", "Get the current UTC date and time.", obj(), current_time,
                keywords=["time", "date", "today", "now"]),
    BuiltinTool("knowledge_search", "Search enterprise documents and return relevant passages with sources.",
                obj(["query"], query=STR), knowledge_search, "knowledge.read",
                keywords=["document", "policy", "decision", "knowledge", "find", "search", "architecture", "runbook"]),
    BuiltinTool("analytics_query", "Answer a business question by querying the company database. Returns rows and computed findings.",
                obj(["question"], question={**STR, "description": "The full business question in plain language"}),
                analytics_query, "analytics.query", timeout_s=900,
                keywords=["revenue", "sales", "orders", "customers", "products", "quarter", "compare", "top", "metric", "growth"]),
    BuiltinTool("search_logs", "Summarize recent application errors and warnings and compare with the previous window.",
                obj(hours={"type": "integer", "description": "Look-back hours, default 48"}), search_logs, "ops.read",
                keywords=["log", "error", "exception", "warning", "incident", "degraded", "failure"]),
    BuiltinTool("metric_summary", "Compare service latency, throughput and resource metrics with their baseline.", obj(),
                metric_summary, "ops.read",
                keywords=["metric", "latency", "performance", "cpu", "throughput", "degraded", "slow"]),
    BuiltinTool("database_health", "Show slowest database queries, plan changes and recent schema changes.", obj(),
                database_health, "ops.read",
                keywords=["database", "query", "index", "plan", "slow", "degraded", "schema"]),
    BuiltinTool("quality_report", "Get the latest evaluation comparison showing whether an agent change reduced answer quality.",
                obj(agent={**STR, "description": "Agent slug"}), quality_report, "evaluation.read",
                keywords=["quality", "regression", "evaluation", "prompt", "change", "reduce", "benchmark"]),
    BuiltinTool("publish_shared_memory", "Publish a fact to shared organizational knowledge. Visible to everyone.",
                obj(["content"], content=STR), publish_shared_memory, "memory.share", "high", True,
                keywords=["publish", "share", "announce", "organization", "remember"]),
]


def register_builtins() -> None:
    for t in BUILTINS:
        registry.register_tool(t)


register_builtins()

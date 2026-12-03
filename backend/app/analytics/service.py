"""Natural language → validated SQL → result → typed insights, as twelve recorded steps."""

from __future__ import annotations

import re
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import select

from app.analytics import insights as ins
from app.analytics import periods as per
from app.analytics.datasources import SqlAlchemyAdapter, get_adapter
from app.analytics.sql_guard import Guarded, GuardPolicy, validate_sql
from app.core.config import get_settings
from app.core.errors import AppError, NotFound, PolicyViolation, ProviderError, ValidationFailed
from app.core.events import bus
from app.database.models import DataSource, Insight, SqlQuery
from app.database.session import tenant_session
from app.models.base import ChatMessage, ChatRequest
from app.models.gateway import CallContext, gateway
from app.models.test_engine import stem, words
from app.observability.tracing import current_trace_id, preview, span
from app.security.audit import audit
from app.security.principal import Principal
from app.security.secrets import get_secret

DEFAULT_POLICY: dict[str, Any] = {"row_limit": 500, "timeout_s": 12, "max_cost": 200_000, "allowed_tables": [],
                                  "sensitive_columns": []}
STEP_NAMES = ["Understand question", "Identify data source", "Retrieve schema", "Identify tables and relationships",
              "Generate SQL", "Validate syntax and policy", "Check permissions", "Estimate cost", "Execute read-only",
              "Analyze result", "Explain", "Choose chart"]


async def load_source(p: Principal, ref: str | None, question: str = "") -> tuple[DataSource, SqlAlchemyAdapter]:
    async with tenant_session(p.org_id) as db:
        rows = list((await db.scalars(select(DataSource).where(DataSource.organization_id == p.org_id,
                                                               DataSource.enabled))).all())
        if not rows:
            raise NotFound("No data source is connected")
        if ref:
            src = next((r for r in rows if r.id == ref or r.name == ref), None)
            if not src:
                raise NotFound("Data source not found")
        else:
            q = {stem(w) for w in words(question)}

            def score(s: DataSource) -> int:
                corpus = f"{s.name} {s.description} {' '.join(s.semantic_layer.get('glossary', {}))} " \
                         f"{' '.join(s.schema_cache.get('tables', {}))}".replace("_", " ")
                return len(q & {stem(w) for w in words(corpus)})

            src = max(rows, key=score)
        dsn = await get_secret(db, p.org_id, src.dsn_secret)
    if not dsn:
        raise ProviderError("The data source has no credentials", retryable=False)
    adapter = get_adapter(src.kind, dsn)
    if not src.schema_cache or (datetime.now(UTC) - (src.schema_cached_at or datetime.min.replace(tzinfo=UTC))).days >= 1:
        src = await refresh_schema(p, src.id, adapter)
    return src, adapter


async def refresh_schema(p: Principal, source_id: str, adapter: SqlAlchemyAdapter) -> DataSource:
    schema = await adapter.introspect()
    async with tenant_session(p.org_id) as db:
        row = await db.get(DataSource, source_id)
        row.schema_cache, row.schema_cached_at = schema, datetime.now(UTC)
        return row


def guard_policy(p: Principal, src: DataSource) -> GuardPolicy:
    pol = {**DEFAULT_POLICY, **src.policy}
    tables = set(pol["allowed_tables"]) or set(src.schema_cache.get("tables", {}))
    return GuardPolicy(tables, set(pol["sensitive_columns"]), int(pol["row_limit"]),
                       allow_sensitive=p.has("analytics.sensitive"))


def _flat_schema(src: DataSource) -> dict[str, dict[str, str]]:
    return {t: d["columns"] for t, d in src.schema_cache.get("tables", {}).items()}


def check(p: Principal, src: DataSource, adapter: SqlAlchemyAdapter, sql: str) -> Guarded:
    return validate_sql(sql, adapter.dialect, _flat_schema(src), guard_policy(p, src))


def link_tables(src: DataSource, question: str, policy: GuardPolicy) -> list[str]:
    """Score tables by name, column, description and glossary overlap, then add join neighbours."""
    tables = {t: d for t, d in src.schema_cache["tables"].items() if t in policy.allowed_tables}
    layer = src.semantic_layer
    q = {stem(w) for w in words(question)}
    scores: dict[str, float] = {}
    for t, d in tables.items():
        name = {stem(w) for w in words(t.replace("_", " "))}
        cols = {stem(w) for c in d["columns"] for w in words(c.replace("_", " "))}
        desc = {stem(w) for w in words(layer.get("tables", {}).get(t, ""))}
        scores[t] = 3 * len(q & name) + len(q & cols) + 0.5 * len(q & desc)
    for term, meaning in layer.get("glossary", {}).items():
        if {stem(w) for w in words(term)} <= q:
            for t in tables:
                if re.search(rf"\b{t}\b", meaning):
                    scores[t] += 4
    picked = [t for t, s in sorted(scores.items(), key=lambda kv: -kv[1]) if s > 0][:4] or list(tables)[:4]
    for t in list(picked):
        for f in tables[t]["foreign_keys"]:
            if f["ref_table"] in tables and f["ref_table"] not in picked and len(picked) < 5:
                picked.append(f["ref_table"])
    return picked


_ANALYSIS = re.compile(
    r"[,;.]?\s*(?:and|then|also)?\s*\b(identify|explain|highlight|flag|detect|spot|summari[sz]e|recommend|analy[sz]e|interpret|comment on|tell me why|find)\b"
    r"(?=[^,;.]*\b(unusual|anomal|outlier|change|trend|why|insight|cause|reason|implication|next step)).*$", re.I | re.S)


def split_question(question: str) -> tuple[str, str]:
    """Separate what to fetch from what to work out. The database answers the first; statistics answer the second."""
    m = _ANALYSIS.search(question)
    if m and len(words(question[: m.start()])) >= 2:
        return question[: m.start()].strip(" ,.;"), m.group(0).strip(" ,.;")
    return question, ""


def check_shape(question: str, sql: str, columns: set[str], dialect: str) -> None:
    """A query can be valid and still answer a different question. If a breakdown was asked for, one must be present."""
    import sqlglot
    from sqlglot import exp

    tree = sqlglot.parse_one(sql, read=dialect)
    by_stem = {stem(w): c for c in columns for w in [c.replace("_", " ").split()[-1]]}
    for m in re.finditer(r"\b(?:by|per|each|every)\s+(?:\w+\s+)?(\w+)", question, re.I):
        for word in m.group(0).split()[1:]:
            col = by_stem.get(stem(word.lower()))
            if not col:
                continue
            grouped = tree.find(exp.Group) is not None
            selected = any(c.name.lower() == col for e in getattr(tree, "expressions", []) for c in e.find_all(exp.Column)
                           if not c.find_ancestor(exp.AggFunc))
            if not (grouped and selected):
                raise ValidationFailed(f"The question asks for a breakdown: select {col} as its own column and GROUP BY {col}")


def check_definitions(question: str, sql: str, layer: dict[str, Any], dialect: str) -> None:
    """Governed metrics carry mandatory filters. A query for the metric without its filter measures something else."""
    import sqlglot
    from sqlglot import exp

    q = {stem(w) for w in words(question)}
    tree = sqlglot.parse_one(sql, read=dialect)
    for term, rule in (layer.get("required_filters") or {}).items():
        if not {stem(w) for w in words(term)} <= q:
            continue
        found = any(e.find(exp.Column) and e.find(exp.Column).name.lower() == rule["column"]
                    and any(lit.name == rule["value"] for lit in e.find_all(exp.Literal)) for e in tree.find_all(exp.EQ, exp.In))
        if not found:
            raise ValidationFailed(f"'{term}' is defined with {rule['column']} = '{rule['value']}'. "
                                   f"Add WHERE {rule['column']} = '{rule['value']}'")


_HINTS = (("cannot be nested", "Use one aggregate, for example SUM(quantity * unit_price), not SUM(SUM(...))."),
          ("must appear in the group by", "Add every non-aggregated selected column to GROUP BY."),
          ("unknown or ambiguous column", "Use only listed columns, prefixed with the table alias they belong to."))


def repair_hint(message: str) -> str:
    return next((h for k, h in _HINTS if k in message.lower()), "")


def _time_kind(question: str) -> str:
    if per.is_relative(question):
        return "relative"
    return "fixed" if per.periods(question) else "none"


def pick_examples(verified: list[dict[str, str]], question: str, k: int = 2, dialect: str = "postgres") -> list[dict[str, str]]:
    """Examples are copied closely by small models, filters included. Offer one only when it is about the same thing
    (a shared word besides time). One that treats time differently from the question (relative, fixed dates,
    or not at all) is shown with its period removed, so its joins and formulas still help; if that is not clean, it is left out."""
    q = {stem(w) for w in words(question)}
    want = _time_kind(question)
    scored = []
    for v in verified:
        kind = _time_kind(v["question"])
        if kind not in (want, "none"):
            stripped = per.without_time(v["question"], v["sql"], dialect)
            if stripped is None:
                continue
            v = {"question": stripped[0], "sql": stripped[1]}
        shared = q & {stem(w) for w in words(v["question"])}
        if not shared:
            continue
        scored.append((-len(shared) / (len(words(v["question"])) ** 0.5 or 1), v))
    return [v for _, v in sorted(scored, key=lambda s: s[0])[:k]]


def build_prompt(src: DataSource, dialect: str, question: str, tables: list[str], policy: GuardPolicy) -> list[ChatMessage]:
    layer = src.semantic_layer
    lines = []
    for t in tables:
        d = src.schema_cache["tables"][t]
        cols = ", ".join(f"{c} {ty}" for c, ty in d["columns"].items()
                         if policy.allow_sensitive or f"{t}.{c}" not in policy.sensitive_columns)
        fks = "".join(f"; {f['columns'][0]} -> {f['ref_table']}.{f['ref_columns'][0]}" for f in d["foreign_keys"])
        lines.append(f"{t}({cols}){fks}")
    q = {stem(w) for w in words(question)}
    # A definition applies when every word of its term is in the question: "previous quarter" is not about "each quarter".
    glossary = [f"{k} = {v}" for k, v in layer.get("glossary", {}).items() if {stem(w) for w in words(k)} <= q]
    shots = "\n".join(f"Q: {v['question']}\nSQL: {v['sql']}" for v in pick_examples(layer.get("verified_queries", []), question, dialect=dialect))
    timing = per.time_guidance(question)
    today = date.today()
    system = (f"You write one {dialect} SELECT query. Use only these tables and columns. Today is {today.isoformat()}.\n"
              f"Tables:\n" + "\n".join(lines)
              + ("\nDefinitions:\n" + "\n".join(glossary) if glossary else "")
              + ("\nVerified examples (copy their joins and formulas, not their filters):\n" + shots if shots else "")
              + ("\nDates:\n" + timing if timing else "")
              + "\nSelect only the grouping columns and the measure asked for. Changes, rankings and anomalies are calculated later, "
              "so do not use window functions. Reply with SQL only.")
    return [ChatMessage("system", system), ChatMessage("user", f"Q: {question}\nSQL:")]


def extract_sql(text: str) -> str:
    m = re.search(r"```(?:sql)?\s*(.+?)```", text, re.S | re.I)
    sql = (m.group(1) if m else text).strip()
    m = re.search(r"\b(with|select)\b.*", sql, re.S | re.I)
    sql = m.group(0) if m else sql
    return sql.split(";")[0].strip()


Progress = Callable[[dict[str, Any]], Awaitable[None]]


async def create_query(p: Principal, question: str, source: str | None, execution_id: str | None = None) -> SqlQuery:
    p.require("analytics.query")
    if not question.strip() or len(question) > 2000:
        raise ValidationFailed("Ask a question of 1-2000 characters")
    src, _ = await load_source(p, source, question)
    async with tenant_session(p.org_id) as db:
        row = SqlQuery(organization_id=p.org_id, data_source_id=src.id, user_id=p.user_id, question=question,
                       status="queued", execution_id=execution_id)
        db.add(row)
        await db.flush()
        return row


async def run_query(p: Principal, query_id: str, *, sql_override: str | None = None, model: str | None = None,
                    interpret: bool = True) -> SqlQuery:
    org = p.org_id
    async with tenant_session(org) as db:
        row = await db.scalar(select(SqlQuery).where(SqlQuery.organization_id == org, SqlQuery.id == query_id))
        if not row:
            raise NotFound("Query not found")
        question, source_id = row.question, row.data_source_id
        row.status = "running"
    topic = f"sql:{query_id}"
    steps: list[dict[str, Any]] = []
    started = time.perf_counter()
    sql, error, result, est = "", None, None, None
    analysis: dict[str, Any] = {}
    model = model or get_settings().default_chat_model

    async def step(i: int, detail: str = "", status: str = "ok", **data: Any) -> None:
        entry = {"n": i, "name": STEP_NAMES[i - 1], "status": status, "detail": detail,
                 "at_ms": round((time.perf_counter() - started) * 1000), **data}
        steps.append(entry)
        await bus.publish(topic, {"type": "step", "step": entry})

    async with span("analytics question", "analytics", org, question=preview(question, 200)) as sp:
        trace_id = current_trace_id()
        try:
            fetch, analysis_request = split_question(question)
            await step(1, "Hand-written SQL" if sql_override else
                       f"Fetch: {fetch}" + (f". Then compute: {analysis_request}" if analysis_request else ""))
            src, adapter = await load_source(p, source_id)
            await step(2, f"{src.name} ({src.kind})")
            await step(3, f"{len(src.schema_cache['tables'])} tables")
            policy = guard_policy(p, src)
            if sql_override:
                p.require("analytics.sql")
                sql = sql_override
                await step(4, "Taken from the query")
                await step(5, "Provided by user")
                guarded = check(p, src, adapter, sql)
            else:
                tables = link_tables(src, fetch, policy)
                await step(4, ", ".join(tables))
                messages = build_prompt(src, adapter.dialect, fetch, tables, policy)
                guarded, last = None, None
                for attempt in range(3):
                    res = await gateway.chat(CallContext(org, "nl2sql", row.execution_id),
                                             ChatRequest(messages, max_tokens=320, temperature=0.0), model=model)
                    sql = per.exact_division(extract_sql(res.text), adapter.dialect)
                    try:
                        guarded = None
                        candidate = check(p, src, adapter, sql)
                        check_shape(fetch, candidate.sql, {c.lower() for t in tables for c in src.schema_cache["tables"][t]["columns"]},
                                    adapter.dialect)
                        check_definitions(fetch, candidate.sql, src.semantic_layer, adapter.dialect)
                        per.check_periods(fetch, candidate.sql, adapter.dialect)
                        est = await adapter.estimate_cost(candidate.sql)  # also proves it plans against the live schema
                        guarded = candidate
                        break
                    except AppError as exc:
                        last = exc
                        if isinstance(exc, PolicyViolation) and "restricted" in exc.message:
                            raise
                        await bus.publish(topic, {"type": "repair", "attempt": attempt + 1, "reason": exc.message})
                        messages = [*messages[:2], ChatMessage("assistant", sql),
                                    ChatMessage("user", f"That failed: {exc.message} {repair_hint(exc.message)} Return only corrected SQL.")]
                if guarded is None:
                    assert last is not None
                    raise last
                await step(5, f"{res.model}" + (f", {attempt} repair(s)" if attempt else ""), model=res.model,
                           provider=res.provider)
            sql = guarded.sql
            await step(6, "; ".join(c["check"] for c in guarded.checks), checks=guarded.checks, sql=sql)
            await step(7, f"Read {', '.join(guarded.tables)} as {p.email}")
            est = est if est is not None else await adapter.estimate_cost(sql)
            ceiling = {**DEFAULT_POLICY, **src.policy}["max_cost"]
            if est is not None and est > ceiling:
                raise PolicyViolation(f"Estimated cost {est:,.0f} exceeds the limit of {ceiling:,.0f}")
            await step(8, f"{est:,.0f} planner units (limit {ceiling:,.0f})" if est is not None else "Not available for this database")
            result = await adapter.execute(sql, policy.row_limit, float({**DEFAULT_POLICY, **src.policy}["timeout_s"]))
            await step(9, f"{len(result.rows)} rows in {result.latency_ms:.0f} ms")
            analysis = ins.analyze(result.columns, result.rows)
            await step(10, f"{len(analysis['insights'])} computed findings")
            if interpret and result.rows and question:
                analysis["insights"] += await ins.interpret(CallContext(org, "interpret", row.execution_id), question,
                                                            analysis["insights"], model)
                await step(11, "Model interpretation added and number-checked")
            else:
                await step(11, "Skipped", "skipped")
            await step(12, (analysis["chart"] or {}).get("type", "table only"))
        except AppError as exc:
            error = exc
            n = len(steps) + 1
            await step(min(n, 12), exc.message, "failed", code=exc.code, details=exc.details)
        latency = (time.perf_counter() - started) * 1000
        sp.set(rows=len(result.rows) if result else 0, status="failed" if error else "completed", sql=preview(sql, 400))
        async with tenant_session(org) as db:
            row = await db.get(SqlQuery, query_id)
            row.sql, row.steps, row.trace_id, row.latency_ms, row.estimated_cost = sql, steps, trace_id, latency, est
            if error:
                row.status, row.error = "failed", error.message
            else:
                row.status, row.error = "completed", None
                row.columns, row.rows, row.row_count = result.columns, result.rows, len(result.rows)
                row.result = {"chart": analysis["chart"], "summary": analysis["summary"], "column_kinds": analysis["columns"]}
                db.add_all(Insight(organization_id=org, query_id=query_id, kind=i["kind"], text=i["text"],
                                   evidence={**i["evidence"], "query_id": query_id}) for i in analysis["insights"])
            await db.flush()
            await audit(db, p, "analytics.query", "data_source", source_id, "failure" if error else "success", sql=sql[:1000],
                        query_id=query_id, rows=row.row_count, error=error.message if error else None)
        await bus.publish(topic, {"type": "failed" if error else "completed", "query_id": query_id})
    if error:
        raise error
    return row


async def run_named_query(p: Principal, source: str, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    """For SQL tools: owner-written text, caller-supplied bound parameters, same read-only execution path."""
    src, adapter = await load_source(p, source)
    pol = {**DEFAULT_POLICY, **src.policy}
    res = await adapter.execute(sql, int(pol["row_limit"]), float(pol["timeout_s"]), params)
    return [dict(zip(res.columns, r, strict=True)) for r in res.rows]


async def query_detail(p: Principal, query_id: str) -> dict[str, Any]:
    async with tenant_session(p.org_id) as db:
        row = await db.scalar(select(SqlQuery).where(SqlQuery.organization_id == p.org_id, SqlQuery.id == query_id))
        if not row:
            raise NotFound("Query not found")
        items = (await db.scalars(select(Insight).where(Insight.query_id == query_id).order_by(Insight.created_at))).all()
        return {"id": row.id, "question": row.question, "sql": row.sql, "status": row.status, "steps": row.steps,
                "columns": row.columns, "rows": row.rows, "row_count": row.row_count, "chart": row.result.get("chart"),
                "summary": row.result.get("summary", {}), "estimated_cost": row.estimated_cost, "latency_ms": row.latency_ms,
                "error": row.error, "trace_id": row.trace_id, "data_source_id": row.data_source_id,
                "created_at": row.created_at,
                "insights": [{"id": i.id, "kind": i.kind, "text": i.text, "evidence": i.evidence} for i in items]}

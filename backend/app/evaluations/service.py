from __future__ import annotations

import asyncio
import re
import time
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select

from app.agents import runtime
from app.agents.service import get_agent, get_version
from app.core.config import get_settings
from app.core.errors import AppError, NotFound, ValidationFailed
from app.core.events import bus
from app.core.logging import get_logger
from app.database.models import (
    AgentExecution,
    EvaluationCase,
    EvaluationDataset,
    EvaluationResult,
    EvaluationRun,
    HumanFeedback,
    ToolExecution,
)
from app.database.session import tenant_session
from app.evaluations import judge as judge_mod
from app.evaluations import metrics as M
from app.evaluations.stats import paired_compare, percentiles, summarize
from app.observability.tracing import span
from app.retrieval import metrics as rm
from app.retrieval.service import retrieve
from app.security import restricted
from app.security.principal import Principal

log = get_logger(__name__)
DEFAULT_THRESHOLDS = {"generation": {"answer_correctness": 0.6, "faithfulness": 0.6}, "retrieval": {"recall_at_k": 0.8},
                      "agent": {"workflow_completion": 1.0, "tool_selection_accuracy": 0.8}, "sql": {"answer_correctness": 0.99}}


async def _dataset(p: Principal, dataset_id: str) -> tuple[EvaluationDataset, list[EvaluationCase]]:
    async with tenant_session(p.org_id) as db:
        ds = await db.scalar(select(EvaluationDataset).where(EvaluationDataset.organization_id == p.org_id,
                                                             EvaluationDataset.id == dataset_id))
        if not ds:
            raise NotFound("Dataset not found")
        cases = list((await db.scalars(select(EvaluationCase).where(EvaluationCase.dataset_id == ds.id)
                                       .order_by(EvaluationCase.ordinal))).all())
        return ds, cases


async def create_run(p: Principal, dataset_id: str, name: str, target: dict[str, Any], baseline_run_id: str | None = None,
                     mode: str = "offline") -> EvaluationRun:
    p.require("evaluation.run")
    ds, cases = await _dataset(p, dataset_id)
    if not cases and mode == "offline":
        raise ValidationFailed("The dataset has no cases")
    target = dict(target)
    if ds.kind in ("generation", "agent") or mode == "online":
        async with tenant_session(p.org_id) as db:
            agent = await get_agent(db, p, str(target.get("agent") or ""))
            v = await get_version(db, agent, target.get("version"))
            target |= {"agent_id": agent.id, "agent": agent.slug, "version": v.version}
    async with tenant_session(p.org_id) as db:
        row = EvaluationRun(organization_id=p.org_id, dataset_id=ds.id, name=name, mode=mode, target=target,
                            baseline_run_id=baseline_run_id, created_by=p.user_id)
        db.add(row)
        await db.flush()
        return row


async def _case_agent(p: Principal, run: EvaluationRun, kind: str, case: EvaluationCase) -> dict[str, Any]:
    row, _ = await runtime.start(p, run.target["agent_id"], case.input, version=run.target["version"],
                                 idempotency_key=f"eval:{run.id}:{case.id}", model=run.target.get("model"))
    row = await runtime.run(p, row.id)
    expected = {**case.expected, "question": case.input}
    async with tenant_session(p.org_id) as db:
        tools = (await db.scalars(select(ToolExecution).where(ToolExecution.execution_id == row.id)
                                  .order_by(ToolExecution.created_at))).all()
    scores: dict[str, float] = M.score_agent(row, expected, list(tools))
    if row.status == "completed":
        sources = [c for c in row.citations]
        scores |= M.score_generation(row.output or "", expected, sources)
    if row.status != "completed":
        scores["answer_correctness"] = 0.0
    return {"output": row.output or row.error or "", "scores": scores, "execution_id": row.id, "latency_ms": row.latency_ms,
            "tokens": row.input_tokens + row.output_tokens, "cost": row.cost_usd, "ttft": row.ttft_ms, "error": row.error}


async def _case_retrieval(p: Principal, run: EvaluationRun, case: EvaluationCase) -> dict[str, Any]:
    k = int(run.target.get("k", 5))
    start = time.perf_counter()
    r = await retrieve(p, case.input, run.target.get("knowledge_bases") or None,
                       overrides={**(run.target.get("pipeline") or {}), "top_k": k, "max_per_document": 20})
    ms = (time.perf_counter() - start) * 1000
    # Judged at document level: one entry per document, at its best rank.
    ranked = list(dict.fromkeys(h.title for h in r.hits))
    rel = set(case.expected.get("relevant_documents") or [])
    scores = {"recall_at_k": rm.recall_at_k(ranked, rel, k), "precision_at_k": rm.precision_at_k(ranked, rel, k),
              "mrr": rm.mrr(ranked, rel), "ndcg_at_k": rm.ndcg_at_k(ranked, rel, k),
              "context_relevance": sum(h.title in rel for h in r.hits) / len(r.hits) if r.hits else 0.0}
    return {"output": "\n".join(f"{i}. {h.title}" for i, h in enumerate(r.hits, 1)), "scores": scores, "execution_id": None,
            "latency_ms": ms, "tokens": 0, "cost": None, "ttft": None, "error": None}


def _cell(v: Any) -> Any:
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, int | float):
        return float(v)
    text = str(v).strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}([ T]00:00:00(\+00:00)?)?", text):
        return text[:10]  # a month or quarter written as a date or as midnight on that date
    return text.lower()


def _covers(got: list[Any], want: list[Any]) -> bool:
    """Every value the reference row asks for appears in the generated row (extra columns are allowed)."""
    pool = [_cell(v) for v in got]
    for w in map(_cell, want):
        hit = next((i for i, g in enumerate(pool) if (g == w if not isinstance(w, float) or not isinstance(g, float)
                                                       else abs(g - w) <= max(0.01, 1e-6 * abs(w)))), None)
        if hit is None:
            return False
        pool.pop(hit)
    return True


def same_result(got: list[list[Any]], want: list[list[Any]]) -> bool:
    """Execution accuracy: the same number of rows, each reference row matched by a different generated row.

    Row order, column order, aliases and extra columns are not errors. Numbers match within rounding; text ignores case.
    When a reference row has numbers, only its numbers are compared, so labels may be formatted differently."""
    if len(got) != len(want):
        return False
    free = list(range(len(got)))
    for row in want:
        nums = [v for v in row if isinstance(v, int | float) and not isinstance(v, bool)]
        key = nums or row
        i = next((i for i in free if _covers(got[i], key)), None)
        if i is None:
            return False
        free.remove(i)
    return True


async def _case_sql(p: Principal, run: EvaluationRun, case: EvaluationCase) -> dict[str, Any]:
    """Execution accuracy: the generated query must return the same values as the reference query."""
    from app.analytics import service as an

    q = await an.create_query(p, case.input, run.target.get("data_source"))
    err, got = None, None
    try:
        row = await an.run_query(p, q.id, interpret=False, model=run.target.get("model"))
        got = row.rows
    except AppError as exc:
        err = exc.message
    src, adapter = await an.load_source(p, run.target.get("data_source"), case.input)
    want = (await adapter.execute(case.expected["sql"], 500, 15)).rows

    ok = err is None and same_result(got or [], want)
    d = await an.query_detail(p, q.id)
    return {"output": d["sql"] or err or "", "scores": {"answer_correctness": float(ok), "valid_sql": float(err is None)},
            "execution_id": None, "latency_ms": d["latency_ms"], "tokens": 0, "cost": None, "ttft": None, "error": err}


async def execute_run(p: Principal, run_id: str) -> EvaluationRun:
    org = p.org_id
    async with tenant_session(org) as db:
        run = await db.scalar(select(EvaluationRun).where(EvaluationRun.organization_id == org, EvaluationRun.id == run_id))
        if not run:
            raise NotFound("Run not found")
        run.status = "running"
        done = set((await db.scalars(select(EvaluationResult.case_id).where(EvaluationResult.run_id == run_id))).all())
    ds, cases = await _dataset(p, run.dataset_id)
    thresholds = {**DEFAULT_THRESHOLDS.get(ds.kind, {}), **(ds.config.get("thresholds") or {})}
    sem = asyncio.Semaphore(int(run.target.get("concurrency", 2)))

    async def one(case: EvaluationCase) -> None:
        async with sem:
            try:
                if ds.kind == "retrieval":
                    r = await _case_retrieval(p, run, case)
                elif ds.kind == "sql":
                    r = await _case_sql(p, run, case)
                else:
                    r = await _case_agent(p, run, ds.kind, case)
            except AppError as exc:
                r = {"output": "", "scores": {}, "execution_id": None, "latency_ms": None, "tokens": 0, "cost": None, "ttft": None,
                     "error": exc.message}
            if run.target.get("judge") and r["output"] and not r["error"]:
                model = run.target.get("judge_model") or get_settings().default_chat_model
                try:
                    ref = case.expected.get("reference") or "; ".join(case.expected.get("facts") or [])
                    j = await judge_mod.judge(p, "answer-quality-v1", case.input, ref, r["output"], model)
                    cal = await judge_mod.latest_calibration(p, "answer-quality-v1", model)
                    r["scores"]["judge_calibrated" if cal and cal.calibrated else "judge_uncalibrated"] = (j["score"] - 1) / 4
                except AppError as exc:
                    log.info("judge failed", extra={"ctx": {"code": exc.code}})
            # A metric that does not apply to a case (a refusal has no claims to ground) cannot fail it.
            fails = [f"{m} {r['scores'][m]:.2f} < {t:.2f}" for m, t in thresholds.items() if m in r["scores"] and r["scores"][m] < t]
            if r["error"]:
                fails.insert(0, r["error"])
            async with tenant_session(org) as db:
                db.add(EvaluationResult(organization_id=org, run_id=run_id, case_id=case.id, output=r["output"],
                                        scores={**r["scores"], **({"_ttft_ms": r["ttft"]} if r["ttft"] else {}),
                                                **({"_cost": r["cost"]} if r["cost"] is not None else {})},
                                        passed=not fails, failure_reasons=fails, execution_id=r["execution_id"],
                                        latency_ms=r["latency_ms"], tokens=r["tokens"]))
            await bus.publish(f"eval:{run_id}", {"type": "case", "case_id": case.id, "passed": not fails})

    with restricted.frame(("evaluation_runs", run_id), tainted=run.restricted):
        async with span(f"evaluation {ds.name}", "evaluation", org, run_id=run_id, cases=len(cases)):
            await restricted.carry(org, p.user_id)
            await asyncio.gather(*(one(c) for c in cases if c.id not in done))
            async with tenant_session(org) as db:
                results = (await db.scalars(select(EvaluationResult).where(EvaluationResult.run_id == run_id))).all()
                run = await db.get(EvaluationRun, run_id)
                run.summary = summarize_results(list(results))
                run.status, run.finished_at = "completed", datetime.now(UTC)
    if run.baseline_run_id:
        comp = await compare(p, run.baseline_run_id, run_id)
        async with tenant_session(org) as db:
            run = await db.get(EvaluationRun, run_id)
            run.comparison = comp
            base = await db.get(EvaluationRun, run.baseline_run_id)
            run.restricted = run.restricted or base.restricted  # the stored comparison quotes both
    await bus.publish(f"eval:{run_id}", {"type": "completed"})
    from app.core.webhooks import publish_event

    await publish_event(org, "evaluation.completed", {"run_id": run_id, "verdict": run.comparison.get("verdict")})
    return run


def summarize_results(results: list[EvaluationResult]) -> dict[str, Any]:
    names = sorted({k for r in results for k in r.scores if not k.startswith("_")})
    passed = sum(r.passed for r in results)
    costs = [r.scores["_cost"] for r in results if "_cost" in r.scores]
    return {
        "cases": len(results), "passed": passed, "failed": len(results) - passed,
        "pass_rate": passed / len(results) if results else 0,
        "metrics": {n: summarize([r.scores[n] for r in results if n in r.scores]) for n in names},
        "latency_ms": percentiles([r.latency_ms for r in results if r.latency_ms]),
        "ttft_ms": percentiles([r.scores["_ttft_ms"] for r in results if "_ttft_ms" in r.scores]),
        "tokens": sum(r.tokens for r in results),
        "cost_usd": sum(costs) if costs else None,
        "cost_per_success_usd": sum(costs) / passed if costs and passed else None,
        "failure_rate": 1 - passed / len(results) if results else 0,
    }


async def compare(p: Principal, baseline_id: str, candidate_id: str) -> dict[str, Any]:
    p.require("evaluation.read")
    async with tenant_session(p.org_id) as db:
        runs = {r.id: r for r in (await db.scalars(select(EvaluationRun).where(
            EvaluationRun.organization_id == p.org_id, EvaluationRun.id.in_([baseline_id, candidate_id])))).all()}
        if len(runs) != 2:
            raise NotFound("Run not found")
        base, cand = runs[baseline_id], runs[candidate_id]
        if base.dataset_id != cand.dataset_id:
            raise ValidationFailed("Runs must use the same dataset")
        res = (await db.scalars(select(EvaluationResult).where(EvaluationResult.run_id.in_([baseline_id, candidate_id])))).all()
        cases = {c.id: c.input for c in (await db.scalars(select(EvaluationCase).where(
            EvaluationCase.dataset_id == base.dataset_id))).all()}
    by = {(r.run_id, r.case_id): r for r in res}
    paired = [c for c in cases if (baseline_id, c) in by and (candidate_id, c) in by]
    names = sorted({k for r in res for k in r.scores if not k.startswith("_")})
    rows = []
    for m in names:
        pairs = [(by[(baseline_id, c)].scores[m], by[(candidate_id, c)].scores[m]) for c in paired
                 if m in by[(baseline_id, c)].scores and m in by[(candidate_id, c)].scores]
        if pairs:
            rows.append(paired_compare(m, [a for a, _ in pairs], [b for _, b in pairs]))
    primary = [r for r in rows if r["metric"] in ("answer_correctness", "faithfulness", "citation_correctness", "recall_at_k",
                                                  "ndcg_at_k", "tool_selection_accuracy", "workflow_completion")]
    if restricted.hidden(base, p, "created_by") or restricted.hidden(cand, p, "created_by"):
        said = None  # someone else's answers from restricted documents
    else:
        said = {k: r.output for k, r in by.items()}
    broke = [c for c in paired if by[(baseline_id, c)].passed and not by[(candidate_id, c)].passed]
    fixed = [c for c in paired if not by[(baseline_id, c)].passed and by[(candidate_id, c)].passed]
    if any(r["verdict"] == "regressed" for r in primary):
        verdict = "regressed"
    elif any(r["verdict"] == "improved" for r in primary) and not broke:
        verdict = "improved"
    elif primary and all(r["verdict"] == "unchanged" for r in primary) and not broke:
        verdict = "unchanged"
    else:
        verdict = "inconclusive"
    reg = [r["metric"] for r in primary if r["verdict"] == "regressed"]
    text = {"regressed": f"Yes. Quality fell on {', '.join(reg)}; the 95% interval of the paired difference excludes zero.",
            "improved": "No. Quality improved on the primary metrics and no passing case broke.",
            "unchanged": "No. The primary metrics did not move by a meaningful amount.",
            "inconclusive": f"The benchmark cannot tell. With {len(paired)} paired cases the difference is within sampling noise."}[verdict]
    return {"verdict": verdict, "answer": text, "metrics": rows, "paired_cases": len(paired),
            "baseline": {"id": base.id, "name": base.name, "target": base.target, "pass_rate": base.summary.get("pass_rate")},
            "candidate": {"id": cand.id, "name": cand.name, "target": cand.target, "pass_rate": cand.summary.get("pass_rate")},
            "newly_failing": [{"case_id": c, "input": cases[c], "reasons": by[(candidate_id, c)].failure_reasons if said else [],
                               "baseline_output": said[(baseline_id, c)] if said else restricted.NOTICE,
                               "candidate_output": said[(candidate_id, c)] if said else restricted.NOTICE}
                              for c in broke],
            "newly_passing": [{"case_id": c, "input": cases[c]} for c in fixed]}


async def latest_regression_report(p: Principal, agent: str | None) -> dict[str, Any]:
    p.require("evaluation.read")
    async with tenant_session(p.org_id) as db:
        rows = (await db.scalars(select(EvaluationRun).where(
            EvaluationRun.organization_id == p.org_id, EvaluationRun.status == "completed", EvaluationRun.baseline_run_id.is_not(None))
            .order_by(EvaluationRun.created_at.desc()).limit(50))).all()
    want = (agent or "").lower().replace(" ", "-")
    run = next((r for r in rows if want and want in str(r.target.get("agent", "")) and r.comparison), None) or \
        next((r for r in rows if r.comparison), None)
    if not run:
        return {"available": False, "message": "No baseline comparison has been run yet."}
    c = run.comparison
    return {"available": True, "agent": run.target.get("agent"), "verdict": c["verdict"], "answer": c["answer"],
            "paired_cases": c["paired_cases"], "baseline_version": c["baseline"]["target"].get("version"),
            "candidate_version": c["candidate"]["target"].get("version"),
            "metrics": [{k: (round(m[k], 3) if isinstance(m[k], float) else m[k]) for k in
                         ("metric", "baseline", "candidate", "difference", "verdict")}
                        for m in c["metrics"] if m["metric"] in ("answer_correctness", "faithfulness", "citation_correctness",
                                                                 "completeness")],
            "newly_failing": [f["input"] for f in c["newly_failing"]],
            # A verdict is computed, so it is stated verbatim; the model may explain it but cannot rephrase it.
            "_artifacts": [{"type": "evaluation_run", "run_id": run.id},
                           {"type": "statement", "text": f"{c['answer']} (version {c['baseline']['target'].get('version')} against "
                                                         f"{c['candidate']['target'].get('version')}, verdict: {c['verdict']})"}]}


async def online_summary(p: Principal, agent_ref: str | None, days: int = 7) -> dict[str, Any]:
    """Score live traffic with the same deterministic checks, plus human ratings."""
    async with tenant_session(p.org_id) as db:
        stmt = select(AgentExecution).where(
            AgentExecution.organization_id == p.org_id, AgentExecution.status.in_(["completed", "failed"]),
            AgentExecution.created_at > func.now() - func.make_interval(0, 0, 0, days),
            (AgentExecution.idempotency_key.is_(None)) | (AgentExecution.idempotency_key.not_like("eval:%")))
        if agent_ref:
            stmt = stmt.where(AgentExecution.agent_id == (await get_agent(db, p, agent_ref)).id)
        rows = (await db.scalars(stmt.order_by(AgentExecution.created_at.desc()).limit(500))).all()
        ids = [r.id for r in rows]
        fb = (await db.scalars(select(HumanFeedback.rating).where(HumanFeedback.execution_id.in_(ids)))).all() if ids else []
        tools = (await db.execute(select(ToolExecution.status, func.count()).where(ToolExecution.execution_id.in_(ids))
                                  .group_by(ToolExecution.status))).all() if ids else []
    grounded = [a for r in rows for a in r.artifacts if a.get("type") == "grounding"]
    cites = [g["citation_accuracy"] for g in grounded if g.get("citation_accuracy") is not None]
    tool_total = sum(n for _, n in tools)
    return {"executions": len(rows), "success_rate": sum(r.status == "completed" for r in rows) / len(rows) if rows else None,
            "grounded_rate": sum(g["grounded_rate"] for g in grounded) / len(grounded) if grounded else None,
            "grounded_samples": len(grounded), "citation_accuracy": sum(cites) / len(cites) if cites else None,
            "tool_success_rate": dict(tools).get("ok", 0) / tool_total if tool_total else None,
            "latency_ms": percentiles([r.latency_ms for r in rows if r.latency_ms]),
            "ttft_ms": percentiles([r.ttft_ms for r in rows if r.ttft_ms]),
            "human_rating": sum(fb) / len(fb) if fb else None, "human_ratings": len(fb)}


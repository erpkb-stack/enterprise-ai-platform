"""Multi-agent patterns: supervisor-worker and planner-executor."""

from __future__ import annotations

import asyncio
import re
from typing import Any

from sqlalchemy import select

from app.agents import runtime
from app.core.config import get_settings
from app.core.errors import AppError, NotFound, ProviderError
from app.database.models import Agent, AgentExecution
from app.database.session import tenant_session
from app.models.base import ChatMessage, ChatRequest
from app.models.gateway import CallContext, gateway
from app.observability import metrics
from app.observability.tracing import span
from app.retrieval import grounding
from app.routing import task_router
from app.security import injection
from app.security.principal import Principal


async def _agents(p: Principal, slugs: list[str]) -> list[Agent]:
    async with tenant_session(p.org_id) as db:
        rows = {a.slug: a for a in (await db.scalars(select(Agent).where(
            Agent.organization_id == p.org_id, Agent.slug.in_(slugs), Agent.status == "active"))).all()}
    if missing := [s for s in slugs if s not in rows]:
        raise NotFound(f"Unknown or archived agents: {', '.join(missing)}")
    return [rows[s] for s in slugs]


async def _plan(p: Principal, task: str, agents: list[Agent], model: str, limit: int, ordered: bool) -> tuple[list[dict[str, str]], str]:
    """Ask the model for an assignment; verify it; fall back to a stated deterministic plan if it is unusable."""
    slugs = [a.slug for a in agents]
    schema = {"type": "object", "required": ["steps"], "properties": {"steps": {"type": "array", "minItems": 1, "maxItems": limit, "items": {
        "type": "object", "required": ["agent", "task"], "properties": {"agent": {"type": "string", "enum": slugs},
                                                                       "task": {"type": "string"}}}}}}
    roster = "\n".join(f"- {a.slug}: {a.description[:110]}" for a in agents)
    ask = ("List the steps in order, each assigned to one specialist." if ordered else
           "Give each relevant specialist one short subtask. Use each specialist at most once.")
    try:
        value, _ = await gateway.structured(
            CallContext(p.org_id, "planning"),
            ChatRequest([ChatMessage("system", f"You delegate work to specialists.\n{roster}\n{ask} Reply as JSON."),
                         ChatMessage("user", task)], max_tokens=60 + 70 * limit, temperature=0.0), schema, model=model)
        steps, used = [], set()
        for s in value["steps"]:
            if s["agent"] in slugs and s["task"].strip() and (ordered or s["agent"] not in used):
                used.add(s["agent"])
                steps.append({"agent": s["agent"], "task": s["task"].strip()[:400]})
        if steps:
            return steps[:limit], "model"
    except AppError:
        metrics.RETRIES.labels(component="planner").inc()
    if not ordered:
        return [{"agent": s, "task": task} for s in slugs[:limit]], "fallback: every specialist receives the whole task"
    parts = task_router.split_subtasks(task) or [task]
    roster_items = [{"slug": a.slug, "name": a.name, "description": a.description} for a in agents]
    out = []
    for part in parts[:limit]:
        d = await task_router.choose_agent(p.org_id, part, roster_items, semantic=False)
        out.append({"agent": d.agent or slugs[0], "task": part})
    return out, "fallback: split by clause and matched by description"


def _evidence(rows: list[tuple[str, AgentExecution]]) -> list[dict[str, Any]]:
    out = []
    for task, r in rows:
        tools = [a for a in r.artifacts if a.get("type") == "tool" and a.get("ok")]
        out.append({"agent": r.routing.get("agent_slug", ""), "task": task, "execution_id": r.id, "status": r.status, "trace_id": r.trace_id,
                    "finding": r.output or "", "error": r.error, "tools": [t["tool"] for t in tools],
                    "raw": "\n".join(t["result"] for t in tools), "latency_ms": r.latency_ms, "artifacts": r.artifacts,
                    "citations": [c for c in r.citations if c.get("cited")]})
    return out


async def _synthesize(p: Principal, task: str, evidence: list[dict[str, Any]], model: str, instructions: str) -> dict[str, Any]:
    good = [e for e in evidence if e["status"] == "completed" and e["finding"]]
    if not good:
        raise ProviderError("Every specialist failed", {"errors": [e["error"] for e in evidence]}, retryable=False)
    blocks = "\n".join(f"[{i}] {e['agent']}\n{injection.wrap_untrusted(e['agent'], e['finding'][:900])}" for i, e in enumerate(good, 1))
    failed = [e["agent"] for e in evidence if e not in good]
    res = await gateway.chat(
        CallContext(p.org_id, "synthesis"),
        ChatRequest([ChatMessage("system", "You combine specialist findings into a report of at most five sentences: the most likely "
                                           "explanation, the evidence for it, and one next step. End every sentence with the number of "
                                           f"the finding it rests on, like [2]. Do not add facts. {instructions} {injection.UNTRUSTED_POLICY}"),
                     ChatMessage("user", f"{blocks}\n\nQuestion: {task}")], max_tokens=300), model=model)
    g = grounding.check(res.text, [f"{e['finding']} {e['raw']}" for e in good])
    return {"report": res.text.strip(), "model": res.model, "grounded_rate": round(g.grounded_rate, 3),
            "citation_accuracy": g.citation_accuracy, "claims": g.claims, "unsupported": [c["text"] for c in g.claims if not c["grounded"]],
            "sources": [{"n": i, "agent": e["agent"], "execution_id": e["execution_id"]} for i, e in enumerate(good, 1)],
            "missing": failed}


async def _work(p: Principal, step: dict[str, str], key: str, parent: str | None, attempts: int = 2) -> tuple[str, AgentExecution]:
    row: AgentExecution | None = None
    for attempt in range(attempts):
        # Idempotent per attempt: a resumed workflow reuses finished work instead of paying for it twice.
        row, _ = await runtime.start(p, step["agent"], step["task"], workflow_execution_id=parent,
                                     idempotency_key=f"{key}:{step['agent']}:{attempt}")
        row = await runtime.run(p, row.id)
        row.routing = {**row.routing, "agent_slug": step["agent"]}
        # A specialist that was given tools and used none has an opinion, not a finding.
        if row.status == "completed" and row.routing.get("tools") and not row.tool_calls:
            row.status, row.error = "no_evidence", "Answered without using its tools"
        if row.status in ("completed", "waiting_approval"):
            break
        metrics.RETRIES.labels(component="specialist").inc()
    assert row is not None
    return step["task"], row


async def supervise(p: Principal, task: str, agent_slugs: list[str], *, key: str, parent: str | None = None, model: str | None = None,
                    instructions: str = "", min_success: int = 1, all_agents: bool = False) -> dict[str, Any]:
    model = model or get_settings().default_chat_model
    async with span("supervisor", "orchestration", p.org_id, agents=agent_slugs) as sp:
        agents = await _agents(p, agent_slugs)
        if all_agents:
            plan, how = [{"agent": a.slug, "task": task} for a in agents], "configured: every specialist"
        else:
            plan, how = await _plan(p, task, agents, model, len(agents), ordered=False)
        sp.set(plan=[f"{s['agent']}: {s['task'][:80]}" for s in plan], planned_by=how)
        rows = await asyncio.gather(*(_work(p, s, key, parent) for s in plan))
        evidence = _evidence(list(rows))
        ok = [e for e in evidence if e["status"] == "completed"]
        if len(ok) < min_success:
            raise ProviderError(f"Only {len(ok)} of {len(plan)} specialists succeeded",
                                {"errors": {e["agent"]: e["error"] for e in evidence if e["error"]}}, retryable=False)
        final = await _synthesize(p, task, evidence, model, instructions)
        sp.set(succeeded=len(ok), failed=len(evidence) - len(ok), grounded_rate=final["grounded_rate"])
    return {"output": final["report"], "plan": plan, "planned_by": how, "evidence": evidence, "synthesis": final}


async def plan_and_execute(p: Principal, task: str, agent_slugs: list[str], *, key: str, parent: str | None = None,
                           model: str | None = None, max_steps: int = 4) -> dict[str, Any]:
    model = model or get_settings().default_chat_model
    async with span("planner", "orchestration", p.org_id, agents=agent_slugs) as sp:
        agents = await _agents(p, agent_slugs)
        plan, how = await _plan(p, task, agents, model, max_steps, ordered=True)
        sp.set(plan=[f"{s['agent']}: {s['task'][:80]}" for s in plan], planned_by=how)
        rows: list[tuple[str, AgentExecution]] = []
        for i, s in enumerate(plan):
            prior = "\n".join(f"Step {j + 1} result: {re.sub(r'\s+', ' ', r.output or '')[:350]}" for j, (_, r) in enumerate(rows))
            t = f"{s['task']}\n\nEarlier results:\n{prior}" if prior else s["task"]
            rows.append(await _work(p, {"agent": s["agent"], "task": t}, f"{key}:{i}", parent))
        evidence = _evidence(rows)
        final = await _synthesize(p, task, evidence, model, "")
    return {"output": final["report"], "plan": plan, "planned_by": how, "evidence": evidence, "synthesis": final}

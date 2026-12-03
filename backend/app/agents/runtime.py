"""Agent runtime: the bounded loop that turns a request into an answer with evidence."""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.agents.schemas import AgentConfig
from app.agents.service import config_of, get_agent, get_version
from app.budgets import service as budgets
from app.core.context import agent_id_var
from app.core.errors import (
    AppError,
    ApprovalRequired,
    Cancelled,
    Conflict,
    NotFound,
    OperationTimeout,
    PermissionDenied,
    PolicyViolation,
    RateLimited,
)
from app.core.events import bus
from app.core.logging import get_logger
from app.database.models import (
    Agent,
    AgentDeployment,
    AgentExecution,
    Approval,
    Conversation,
    KnowledgeBase,
    McpServer,
    Message,
    ModelRequest,
    Organization,
    Tool,
    WorkflowExecution,
)
from app.database.session import tenant_session
from app.memory import service as memory
from app.models.base import ChatMessage, ChatRequest, ToolCall, ToolSpec
from app.models.gateway import CallContext, gateway
from app.observability import metrics
from app.observability.tracing import current_trace_id, preview, span
from app.retrieval import service as retrieval
from app.retrieval.chunking import count_tokens
from app.routing import task_router
from app.routing.model_policy import TaskProfile
from app.security import injection, restricted
from app.security.audit import audit
from app.security.pii import redact
from app.security.principal import Principal
from app.tools.executor import execute_tool

log = get_logger(__name__)
TOOL_CONTEXT_CHARS = 2200


async def start(p: Principal, agent_ref: str, text: str, *, version: int | None = None, environment: str | None = None,
                conversation_id: str | None = None, idempotency_key: str | None = None, model: str | None = None,
                parent_id: str | None = None, workflow_execution_id: str | None = None) -> tuple[AgentExecution, bool]:
    """Create the execution row. Returns (row, created); a repeated idempotency key returns the first row."""
    p.require("agents.execute")
    async with tenant_session(p.org_id) as db:
        agent = await get_agent(db, p, agent_ref)
        if agent.status != "active":
            raise Conflict("This agent is archived")
        if idempotency_key:
            found = await db.scalar(select(AgentExecution).where(AgentExecution.organization_id == p.org_id,
                                                                 AgentExecution.idempotency_key == idempotency_key))
            if found:
                if found.agent_id != agent.id or found.user_id != p.user_id:
                    raise Conflict("This idempotency key was used for a different request")
                return found, False
        if version is None and environment:
            version = await db.scalar(select(AgentDeployment.version).where(AgentDeployment.agent_id == agent.id,
                                                                            AgentDeployment.environment == environment))
            if version is None:
                raise NotFound(f"This agent is not published to {environment}")
        v = await get_version(db, agent, version)
        cfg = config_of(v)
        await budgets.assert_open(p.org_id, p.user_id, agent.id)
        active = await db.scalar(select(func.count()).select_from(AgentExecution).where(
            AgentExecution.agent_id == agent.id, AgentExecution.status.in_(["queued", "running"])))
        if (active or 0) >= cfg.execution_config.max_concurrent:
            raise RateLimited("This agent is at its concurrency limit")
        if conversation_id:
            conv = await db.scalar(select(Conversation).where(Conversation.id == conversation_id,
                                                              Conversation.user_id == p.user_id))
            if not conv:
                raise NotFound("Conversation not found")
        row = AgentExecution(organization_id=p.org_id, agent_id=agent.id, version=v.version, user_id=p.user_id, input=text,
                             conversation_id=conversation_id, idempotency_key=idempotency_key, parent_execution_id=parent_id,
                             workflow_execution_id=workflow_execution_id, overrides={"model": model} if model else {})
        db.add(row)
        try:
            await db.flush()
        except IntegrityError as exc:
            raise Conflict("A request with this idempotency key is already in progress") from exc
        await audit(db, p, "agent.execute", "agent", agent.id, execution_id=row.id, version=v.version)
        return row, True


async def get_execution(p: Principal, execution_id: str) -> AgentExecution:
    async with tenant_session(p.org_id) as db:
        row = await db.scalar(select(AgentExecution).where(AgentExecution.organization_id == p.org_id,
                                                           AgentExecution.id == execution_id))
        if not row:
            raise NotFound("Execution not found")
    if row.restricted:
        await restricted.inherit(p.org_id, p.user_id)
    return row


def recover_tool_call(text: str, offered: set[str]) -> ToolCall | None:
    """Small models sometimes print a tool call instead of making it. Accept only a lone JSON object naming an offered tool."""
    raw = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    if not raw.startswith("{"):
        return None
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        return None
    fn = obj.get("function") if isinstance(obj.get("function"), dict) else obj
    name, args = fn.get("name"), fn.get("parameters", fn.get("arguments", {}))
    if name not in offered or not isinstance(args, dict):
        return None
    return ToolCall(f"call_{uuid.uuid4().hex[:10]}", name, args)


class _Run:
    def __init__(self, p: Principal, row: AgentExecution, agent: Agent, cfg: AgentConfig, org_settings: dict[str, Any]):
        self.p, self.row, self.agent, self.cfg, self.org_settings = p, row, agent, cfg, org_settings
        self.topic = f"exec:{row.id}"
        self.messages: list[ChatMessage] = []
        self.hits: list[retrieval.Hit] = []
        self.artifacts: list[dict[str, Any]] = list(row.artifacts or [])
        self.flags: list[str] = list(row.flags or [])
        self.routing: dict[str, Any] = dict(row.routing or {})
        self.round = 0
        self.calls = row.tool_calls or 0
        self.pending: list[ToolCall] = []
        self.specs: list[ToolSpec] = []
        self.allow: set[str] = set()
        self.model_used: str | None = None
        self.ttft: float | None = None

    async def emit(self, type_: str, **data: Any) -> None:
        await bus.publish(self.topic, {"type": type_, "execution_id": self.row.id, **data})

    async def check_cancelled(self) -> None:
        async with tenant_session(self.p.org_id) as db:
            status = await db.scalar(select(AgentExecution.status).where(AgentExecution.id == self.row.id))
            if status == "cancelled":
                raise Cancelled("Cancelled by user")
            if self.row.workflow_execution_id and await db.scalar(select(WorkflowExecution.cancel_requested).where(
                    WorkflowExecution.id == self.row.workflow_execution_id)):
                raise Cancelled("Workflow cancelled")

    async def load_tools(self) -> list[Tool]:
        """Effective tools = what the agent lists ∩ what the caller may use ∩ what is enabled."""
        async with tenant_session(self.p.org_id) as db:
            names = set(self.cfg.tools)
            stmt = select(Tool).where(Tool.organization_id == self.p.org_id, Tool.enabled)
            rows = list((await db.scalars(stmt.where(Tool.name.in_(names)))).all())
            if self.cfg.mcp_servers:
                ids = (await db.scalars(select(McpServer.id).where(McpServer.organization_id == self.p.org_id,
                                                                   McpServer.enabled,
                                                                   McpServer.name.in_(self.cfg.mcp_servers)))).all()
                rows += [t for t in (await db.scalars(stmt.where(Tool.mcp_server_id.in_(ids)))).all() if t not in rows]
        permitted = [t for t in rows if self.p.has(t.permission_code)]
        if len(permitted) < len(rows):
            self.routing["withheld_tools"] = sorted(t.name for t in rows if t not in permitted)
        return permitted

    async def prepare(self) -> None:
        cfg, p = self.cfg, self.p
        text = self.row.input
        found = injection.scan(text)
        if found:
            self.flags += [f"input:{f}" for f in found]
            await self.emit("guardrail", flags=found)
            if cfg.security_policy.block_on_injection or self.org_settings.get("block_on_injection"):
                raise PolicyViolation("The request looks like an attempt to override instructions", {"flags": found})
        if cfg.security_policy.redact_pii_input:
            text = redact(text).text
        tools = await self.load_tools()
        self.allow = {t.name for t in tools}
        async with tenant_session(p.org_id, p.user_id) as db:
            kb_rows = (await db.execute(select(KnowledgeBase.id, KnowledgeBase.name).where(
                KnowledgeBase.organization_id == p.org_id))).all()
        wanted = cfg.context_config.knowledge_bases
        kb_ids = [k.id for k in kb_rows if not wanted or k.name in wanted or k.id in wanted]
        async with span("route task", "routing", p.org_id) as sp:
            decision = await task_router.decide(
                p.org_id, text,
                [task_router.RoutableTool(t.name, t.description, t.keywords, t.requires_approval) for t in tools],
                retrieval_mode=cfg.context_config.retrieval, has_knowledge=bool(kb_ids) and p.has("knowledge.read"),
                semantic=len(tools) > 1)
            if cfg.execution_config.tool_routing == "all":
                decision.tools = sorted(self.allow)
            self.routing |= decision.to_dict()
            sp.set(**{k: v for k, v in decision.to_dict().items() if k in ("tools", "use_retrieval", "needs_approval", "decompose",
                                                                           "complexity", "confidence", "reasons")})
        await self.emit("routed", routing=self.routing)
        by_name = {t.name: t for t in tools}
        self.specs = [ToolSpec(n, by_name[n].description, by_name[n].input_schema) for n in decision.tools]

        system = [f"You are {self.agent.name}. {cfg.instructions}"]
        if self.specs or decision.use_retrieval:
            system.append(injection.UNTRUSTED_POLICY)
        recalled: list[dict[str, Any]] = []
        if cfg.memory_config.enabled and cfg.memory_config.recall_limit and p.has("memory.read"):
            recalled = await memory.search(p, text, types=cfg.memory_config.recall_types, agent_id=self.agent.id,
                                           conversation_id=self.row.conversation_id, limit=cfg.memory_config.recall_limit)
            if any((m.get("provenance") or {}).get("restricted") for m in recalled):
                await restricted.mark(p.org_id, p.user_id)
            if recalled:
                system.append("Relevant memory:\n" + injection.wrap_untrusted(
                    "memory", "\n".join(f"- ({m['type']}) {m['content'][:300]}" for m in recalled)))
                await self.emit("memory", count=len(recalled))
        user = text
        if decision.use_retrieval:
            r = await retrieval.retrieve(p, text, kb_ids, overrides=cfg.context_config.overrides or None)
            self.hits = r.hits
            await self.emit("retrieved", count=len(r.hits), sources=[h.title for h in r.hits], degraded=r.degraded)
            if r.hits:
                system.append(retrieval.ANSWER_RULES if cfg.context_config.require_citations else "Use the sources provided.")
                user = f"{retrieval.context_block(r.hits)}\n\nQuestion: {text}"
            elif cfg.context_config.require_citations and not self.specs:
                system.append("No sources were found. Say that the knowledge base does not contain the answer.")
        history: list[ChatMessage] = []
        if self.row.conversation_id and cfg.memory_config.history_turns:
            async with tenant_session(p.org_id) as db:
                rows = (await db.scalars(select(Message).where(Message.conversation_id == self.row.conversation_id)
                                         .order_by(Message.created_at.desc()).limit(cfg.memory_config.history_turns * 2))).all()
            history = [ChatMessage(m.role, m.content[:1500]) for m in reversed(rows)]
        async with span("assemble context", "context", p.org_id) as sp:
            budget = cfg.context_config.max_context_tokens
            fixed = count_tokens("\n".join(system)) + count_tokens(user)
            while history and fixed + sum(count_tokens(m.content) for m in history) > budget:
                history.pop(0)  # oldest turns go first
            sp.set(tokens=fixed + sum(count_tokens(m.content) for m in history), history=len(history), memory=len(recalled),
                   sources=len(self.hits))
        self.messages = [ChatMessage("system", "\n\n".join(system)), *history, ChatMessage("user", user)]

    def snapshot(self) -> dict[str, Any]:
        return {"messages": [m.to_dict() for m in self.messages], "round": self.round,
                "pending": [c.to_dict() for c in self.pending], "hits": [h.to_dict() for h in self.hits],
                "specs": [{"name": s.name, "description": s.description, "input_schema": s.input_schema} for s in self.specs],
                "allow": sorted(self.allow)}

    def restore(self, s: dict[str, Any]) -> None:
        self.messages = [ChatMessage.from_dict(m) for m in s["messages"]]
        self.round, self.pending = s["round"], [ToolCall(**c) for c in s["pending"]]
        self.specs, self.allow = [ToolSpec(**x) for x in s["specs"]], set(s["allow"])
        self.hits = [retrieval.Hit(h["chunk_id"], h["document_id"], h["title"], h["heading"], h["content"], h["score"], h["page"],
                                   h["source_uri"], h["ranks"], h["context"], restricted=h.get("restricted", False)) for h in s["hits"]]

    async def run_tool(self, call: ToolCall, approved: bool) -> None:
        await self.emit("tool_start", tool=call.name, arguments=call.arguments)
        need = call.name in self.cfg.security_policy.require_approval_tools and not approved
        if need:
            async with tenant_session(self.p.org_id) as db:
                a = Approval(organization_id=self.p.org_id, kind="tool", title=f"Run {call.name}",
                             payload={"tool": call.name, "arguments": call.arguments, "risk": "agent policy"},
                             agent_execution_id=self.row.id, requested_by=self.p.user_id)
                db.add(a)
                await db.flush()
            raise ApprovalRequired(a.id)
        res = await execute_tool(self.p, call.name, call.arguments, allow=self.allow, execution_id=self.row.id,
                                 agent_id=self.agent.id, approved=approved)
        self.calls += 1
        self.artifacts += [*res.artifacts, {"type": "tool", "tool": call.name, "ok": res.ok, "latency_ms": round(res.latency_ms),
                                            "arguments": call.arguments, "result": preview(res.text, 1200),
                                            "tool_execution_id": res.tool_execution_id}]
        for a in res.artifacts:
            if a["type"] == "sources" and not self.hits:
                self.hits = [retrieval.Hit(h["chunk_id"], h["document_id"], h["title"], h["heading"], h["content"], h["score"],
                                           h["page"], h["source_uri"], h["ranks"], h["context"],
                                           restricted=h.get("restricted", False)) for h in a["items"]]
        if res.flags:
            self.flags += [f"tool:{call.name}:{f}" for f in res.flags]
        body = res.text if len(res.text) <= TOOL_CONTEXT_CHARS else res.text[:TOOL_CONTEXT_CHARS] + "…"
        self.messages.append(ChatMessage("tool", injection.wrap_untrusted(f"tool {call.name}", body), tool_call_id=call.id,
                                         name=call.name))
        await self.emit("tool_end", tool=call.name, ok=res.ok, latency_ms=round(res.latency_ms), error=res.error_code)

    async def loop(self) -> str:
        ms, ex = self.cfg.model_settings, self.cfg.execution_config
        override = (self.row.overrides or {}).get("model")
        while True:
            while self.pending:
                approved = bool((self.row.state or {}).get("approved_call") == self.pending[0].id)
                await self.run_tool(self.pending[0], approved)
                self.pending.pop(0)
            await self.check_cancelled()
            offer = self.specs if self.round < ex.max_tool_rounds and self.calls < ex.max_tool_calls else []
            buf: list[str] = []

            async def on_delta(piece: str, buf: list[str] = buf) -> None:
                buf.append(piece)
                if len(buf) >= 4 or piece.endswith((".", "\n")):
                    await self.emit("token", text="".join(buf))
                    buf.clear()

            req = ChatRequest(self.messages, tools=offer, temperature=ms.temperature, max_tokens=ms.max_tokens,
                              timeout_s=ms.timeout_s)
            chosen = override or ms.model
            res = await gateway.chat(
                CallContext(self.p.org_id, "agent", self.row.id, self.agent.slug), req, model=chosen,
                fallbacks=[] if override else ms.fallbacks,
                task=TaskProfile(complexity=self.routing.get("complexity", 0.3), max_output=ms.max_tokens,
                                 context_tokens=sum(count_tokens(m.content) for m in self.messages),
                                 needs={"tools"} if offer else set(), min_quality=ms.min_quality,
                                 max_cost_usd=ms.max_cost_usd, priority=ms.priority), on_delta=on_delta)
            if buf:
                await self.emit("token", text="".join(buf))
            self.model_used, self.ttft = res.model, self.ttft or res.ttft_ms
            self.routing |= {"model": res.model, "provider": res.provider, "fallback_from": res.fallback_from}
            if offer and not res.tool_calls and (found := recover_tool_call(res.text, {s.name for s in offer})):
                res.tool_calls, res.text = [found], ""
                self.flags.append("model:tool_call_recovered_from_text")
                await self.emit("token_reset")
            if res.tool_calls and offer:
                self.round += 1
                room = max(0, ex.max_tool_calls - self.calls)
                # Small models repeat themselves; identical calls in one turn run once.
                seen: set[str] = set()
                calls = []
                for c in res.tool_calls:
                    key = c.name + json.dumps(c.arguments, sort_keys=True, default=str)
                    if key not in seen:
                        seen.add(key)
                        calls.append(c)
                self.pending = calls[:room]
                self.messages.append(ChatMessage("assistant", res.text, list(self.pending)))
                if res.text:
                    await self.emit("token_reset")
                continue
            return res.text.strip()


async def run(p: Principal, execution_id: str) -> AgentExecution:
    """Run or resume an execution to a terminal or waiting state. Never raises AppError; outcomes are recorded."""
    org = p.org_id
    async with tenant_session(org) as db:
        row = await db.scalar(select(AgentExecution).where(AgentExecution.organization_id == org,
                                                           AgentExecution.id == execution_id).with_for_update())
        if not row:
            raise NotFound("Execution not found")
        if row.status in ("completed", "failed", "cancelled"):
            if row.restricted:
                await restricted.inherit(org, p.user_id)
            return row
        agent = await db.get(Agent, row.agent_id)
        cfg = config_of(await get_version(db, agent, row.version))
        settings = (await db.get(Organization, org)).settings
        row.status = "running"
        conv = await db.get(Conversation, row.conversation_id) if row.conversation_id else None
        tainted = row.restricted or bool(conv and conv.restricted)
    agent_token = agent_id_var.set(agent.id)
    try:
        with restricted.frame(("agent_executions", row.id), ("conversations", row.conversation_id), tainted=tainted):
            return await _run(p, row, agent, cfg, settings)
    finally:
        agent_id_var.reset(agent_token)


async def _run(p: Principal, row: AgentExecution, agent: Agent, cfg: AgentConfig, settings: dict[str, Any]) -> AgentExecution:
    org = p.org_id
    state = _Run(p, row, agent, cfg, settings)
    started = time.perf_counter()
    status, error, output = "completed", None, None
    trace_ref = row.trace_id
    async with span(f"agent {agent.name}", "agent", org, trace_id=trace_ref, agent=agent.slug, version=row.version,
                    execution_id=row.id, input=preview(row.input, 300)) as sp:
        trace_id = current_trace_id()
        async with tenant_session(org) as db:
            await db.execute(update(AgentExecution).where(AgentExecution.id == row.id).values(trace_id=trace_id))
        await restricted.carry(org, p.user_id)
        await state.emit("started", trace_id=trace_id, agent=agent.slug)
        try:
            async with asyncio.timeout(cfg.execution_config.timeout_s):
                if row.state and row.state.get("messages"):
                    state.restore(row.state)
                    if not await retrieval.still_readable(p, state.hits):
                        raise PermissionDenied("You can no longer read a document this run was using")
                    if rejected := row.state.get("rejected_call"):
                        call = next(c for c in state.pending if c.id == rejected)
                        state.pending.remove(call)
                        state.messages.append(ChatMessage("tool", "A human reviewer rejected this action. Do not retry it.",
                                                          tool_call_id=call.id, name=call.name))
                else:
                    await state.prepare()
                output = await state.loop()
        except ApprovalRequired as exc:
            status = "waiting_approval"
            snap = {**state.snapshot(), "approval_id": exc.approval_id}
            await state.emit("waiting_approval", approval_id=exc.approval_id)
        except TimeoutError:
            error = OperationTimeout(f"Execution exceeded {cfg.execution_config.timeout_s:.0f}s")
        except Cancelled as exc:
            status, error = "cancelled", exc
        except AppError as exc:
            error = exc
        except Exception as exc:
            log.exception("agent crashed")
            error = AppError(f"Unexpected {type(exc).__name__}")
        if error and status == "completed":
            status = "failed"
        cites: list[dict[str, Any]] = []
        ground: dict[str, Any] | None = None
        if output is not None:
            statements = [a["text"] for a in state.artifacts if a.get("type") == "statement"]
            if statements:
                output = "\n".join(dict.fromkeys(statements)) + (f"\n\n{output}" if output else "")
            if state.hits:
                cites, ground = retrieval.citations_for(output, state.hits)
            if cfg.security_policy.redact_pii_output and settings.get("pii_redaction", True):
                r = redact(output)
                output = r.text
                if r.counts:
                    state.flags.append("output:pii_redacted")
            if not output:
                output = "The model returned no text."
                state.flags.append("output:empty")
        latency = (time.perf_counter() - started) * 1000
        async with tenant_session(org) as db:
            usage = (await db.execute(select(
                func.coalesce(func.sum(ModelRequest.input_tokens), 0), func.coalesce(func.sum(ModelRequest.output_tokens), 0),
                func.sum(ModelRequest.cost_usd)).where(ModelRequest.execution_id == row.id))).one()
            cur = await db.scalar(select(AgentExecution).where(AgentExecution.id == row.id).with_for_update())
            if cur.status == "cancelled":
                status = "cancelled"
            cur.status, cur.output, cur.citations, cur.artifacts = status, output, cites, state.artifacts
            if ground:
                cur.artifacts = [*cur.artifacts, {"type": "grounding", **ground}]
            cur.routing, cur.flags, cur.tool_calls = state.routing, sorted(set(state.flags)), state.calls
            cur.model_name, cur.ttft_ms = state.model_used, state.ttft
            cur.input_tokens, cur.output_tokens, cur.cost_usd = usage[0], usage[1], usage[2]
            cur.latency_ms = (cur.latency_ms or 0) + latency
            cur.state = snap if status == "waiting_approval" else {}
            cur.error_code, cur.error = (error.code, error.message) if error else (None, None)
            cur.finished_at = None if status == "waiting_approval" else datetime.now(UTC)
            if status == "completed" and cur.conversation_id:
                db.add(Message(organization_id=org, conversation_id=cur.conversation_id, role="user", content=cur.input,
                               execution_id=cur.id))
                await db.flush()
                db.add(Message(organization_id=org, conversation_id=cur.conversation_id, role="assistant", content=output,
                               execution_id=cur.id))
            row = cur
        sp.set(status=status, output=preview(output or "", 400), tokens=row.input_tokens + row.output_tokens,
               tool_calls=state.calls, grounded_rate=ground["grounded_rate"] if ground else None,
               error=error.message if error else None)
        if status != "waiting_approval":
            metrics.AGENT_RUNS.labels(status=status).inc()
            metrics.AGENT_LATENCY.observe(latency / 1000)
        if status == "completed" and cfg.memory_config.store_episodes and p.has("memory.write"):
            try:
                await memory.create(p, "episodic", f"Asked: {row.input[:400]}\nAnswered: {(output or '')[:600]}", agent_id=agent.id,
                                    conversation_id=row.conversation_id,
                                    provenance={"source": "execution", "execution_id": row.id, "restricted": restricted.active()})
            except AppError:
                log.warning("episode not stored")
        await state.emit(status, output=output, error=error.message if error else None)
    from app.core.webhooks import publish_event

    if status in ("completed", "failed"):
        await publish_event(org, f"agent.execution.{status}", {"execution_id": row.id, "agent": agent.slug, "status": status})
    return row


async def run_agent(p: Principal, agent_ref: str, text: str, **kw: Any) -> AgentExecution:
    row, _ = await start(p, agent_ref, text, **kw)
    return await run(p, row.id)


async def cancel(p: Principal, execution_id: str) -> AgentExecution:
    p.require("agents.execute")
    async with tenant_session(p.org_id) as db:
        row = await db.scalar(select(AgentExecution).where(AgentExecution.organization_id == p.org_id,
                                                           AgentExecution.id == execution_id).with_for_update())
        if not row:
            raise NotFound("Execution not found")
        if row.status in ("queued", "running", "waiting_approval"):
            row.status, row.finished_at = "cancelled", datetime.now(UTC)
            await audit(db, p, "agent.cancel", "agent_execution", row.id)
        return row

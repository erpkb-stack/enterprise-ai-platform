"""Idempotent seed: a demo organization with agents, documents, datasets and a second tenant for isolation checks."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

import app.tools.builtin  # noqa: F401
from app.agents import service as agents
from app.agents.schemas import AgentConfig, AgentCreate, AgentUpdate
from app.analytics.datasources import get_adapter
from app.core.config import ROOT, get_settings
from app.core.errors import AppError, Conflict
from app.core.logging import configure_logging, get_logger
from app.database import demo_data
from app.database.models import (
    Agent,
    DataSource,
    EvaluationCase,
    EvaluationDataset,
    KnowledgeBase,
    McpServer,
    Organization,
    Role,
    Team,
    TeamMember,
    User,
    WorkflowDefinition,
)
from app.database.provisioning import provision_organization
from app.database.session import dispose_engines, system_session, tenant_session
from app.mcp import service as mcp
from app.memory import service as memory
from app.orchestration.definition import EdgeDef, NodeDef, WorkflowDef
from app.orchestration.service import save_workflow
from app.retrieval.ingestion import register_upload
from app.security import auth
from app.security.principal import Principal
from app.security.secrets import put_secret
from app.workers.queue import enqueue

log = get_logger("seed")
ORG = "Halden Systems"
DOMAIN = "halden.example.com"


def _dir(name: str) -> Path:
    return next((p for p in (ROOT / name, ROOT.parent / name) if p.exists()), ROOT / name)


async def ensure_org(name: str, people: list[tuple[str, str, str]], domain: str) -> Principal:
    pw = get_settings().seed_admin_password
    if not pw:
        raise SystemExit("SEED_ADMIN_PASSWORD is required")
    async with system_session() as db:
        org = await db.scalar(select(Organization).where(Organization.name == name))
        if org is None:
            org, _ = await auth.create_organization(db, name)
        await auth.ensure_permissions(db)
        await provision_organization(db, org.id)
        roles = {r.name: r.id for r in (await db.scalars(select(Role).where(Role.organization_id == org.id))).all()}
        first = None
        for email, full, role in people:
            user = await db.scalar(select(User).where(User.email == f"{email}@{domain}"))
            if user is None:
                user = await auth.create_user(db, org.id, f"{email}@{domain}", full, pw, [roles[role]])
            first = first or user
        return await auth.load_principal(db, first, "seed")


async def ensure_demo(org_id: str) -> None:
    """The login page's shared account. Its password is public, so it may only read, and it follows DEMO_PASSWORD."""
    st = get_settings()
    if not st.demo_password:
        return
    if st.demo_password == st.seed_admin_password:
        raise SystemExit("DEMO_PASSWORD is shown on the sign-in page; it must differ from SEED_ADMIN_PASSWORD")
    auth.check_password_strength(st.demo_password)
    email = st.demo_email.strip().lower()
    async with system_session() as db:
        role = await db.scalar(select(Role).where(Role.organization_id == org_id, Role.name == st.demo_role))
        if role is None:
            raise SystemExit(f"DEMO_ROLE {st.demo_role!r} is not a role in {ORG}")
        user = await db.scalar(select(User).where(User.email == email))
        if user is None:
            await auth.create_user(db, org_id, email, "Demo visitor", st.demo_password, [role.id])
        elif user.organization_id == org_id and not (
                user.password_hash and await auth.verify_password(user.password_hash, st.demo_password)):
            user.password_hash = await auth.hash_password(st.demo_password)


def cfg(instructions: str, **kw: Any) -> AgentConfig:
    ms = {"model": get_settings().default_chat_model, "max_tokens": 220, "timeout_s": 900, **kw.pop("model_settings", {})}
    return AgentConfig(instructions=instructions, model_settings=ms, **kw)


NO_KB: dict[str, Any] = {"retrieval": "never"}
QUIET: dict[str, Any] = {"enabled": False}
ONE: dict[str, Any] = {"max_tool_rounds": 1, "max_tool_calls": 2}
AGENTS: list[AgentCreate] = [
    AgentCreate(name="Research Agent", domain="knowledge", description="Finds enterprise documents and summarizes decisions with sources.",
                config=cfg("Summarize what the sources say. Use short factual sentences.", context_config={"retrieval": "always", "overrides": {"top_k": 5, "max_per_document": 5, "context_tokens": 800}},
                           evaluation_profile={"dataset": "Halden knowledge QA", "thresholds": {"answer_correctness": 0.6}, "gate_publish": True})),
    AgentCreate(name="Business Analyst", domain="analytics", description="Answers revenue, sales and customer questions from the company database.",
                config=cfg("Report the findings from the tool in at most four sentences. Keep every figure exactly as given. Mention unusual changes first.",
                           tools=["analytics_query", "calculate"], context_config=NO_KB, memory_config=QUIET, execution_config=ONE)),
    AgentCreate(name="Log Analyst", domain="operations", description="Examines application logs for errors, warnings and when they began.",
                config=cfg("State the dominant error, its service, how often it occurred and when it began. Two sentences.",
                           tools=["search_logs"], context_config=NO_KB, memory_config=QUIET, execution_config=ONE, model_settings={"max_tokens": 120})),
    AgentCreate(name="Metrics Analyst", domain="operations", description="Compares service latency, errors and resource metrics with baseline.",
                config=cfg("State which metrics moved most against baseline, with the numbers, and which did not. Two sentences.",
                           tools=["metric_summary"], context_config=NO_KB, memory_config=QUIET, execution_config=ONE, model_settings={"max_tokens": 120})),
    AgentCreate(name="Database Analyst", domain="operations", description="Inspects slow queries, query plans and recent schema changes.",
                config=cfg("State which query slowed, how its plan changed, and which recent change could explain it. Two sentences.",
                           tools=["database_health"], context_config=NO_KB, memory_config=QUIET, execution_config=ONE, model_settings={"max_tokens": 120})),
    AgentCreate(name="Project Assistant", domain="delivery", description="Reports project status, owners and blockers from the project management system.",
                config=cfg("Report the status, progress, owner and blocker exactly as the tool returned them. At most three sentences.",
                           mcp_servers=["projects"], context_config=NO_KB, memory_config=QUIET, execution_config=ONE)),
    AgentCreate(name="Quality Analyst", domain="quality", description="Explains whether an agent or prompt change reduced answer quality, from evaluation results.",
                config=cfg("The verdict is shown to the user separately. Do not state or judge it. Only list how each metric changed, with its baseline and candidate values.",
                           tools=["quality_report"], context_config=NO_KB, memory_config=QUIET, execution_config=ONE)),
    AgentCreate(name="Knowledge Publisher", domain="knowledge", description="Publishes approved facts to shared organizational knowledge.",
                config=cfg("Publish the fact the user states with the tool, then confirm in one sentence.", tools=["publish_shared_memory"],
                           context_config=NO_KB, memory_config=QUIET, execution_config=ONE)),
]


def n(key: str, type_: str, label: str, x: float, y: float, **config: Any) -> NodeDef:
    return NodeDef(key=key, type=type_, label=label, config=config, x=x, y=y)


def e(a: str, b: str, branch: str | None = None) -> EdgeDef:
    return EdgeDef(source=a, target=b, branch=branch)


WORKFLOWS: list[tuple[str, str, WorkflowDef]] = [
    ("Performance investigation", "A supervisor sends log, metrics and database specialists to work in parallel and combines their evidence.",
     WorkflowDef(nodes=[n("start", "input", "Question", 0, 120),
                        n("supervisor", "supervisor", "Supervisor", 280, 120, agents=["log-analyst", "metrics-analyst", "database-analyst"],
                          all_agents=True, min_success=2, instructions="Name the root cause first."),
                        n("report", "output", "Report", 580, 120)],
                 edges=[e("start", "supervisor"), e("supervisor", "report")])),
    ("Research, approve, publish", "Answers from documents, waits for a person, then publishes to shared knowledge.",
     WorkflowDef(nodes=[n("start", "input", "Question", 0, 140), n("research", "agent", "Research Agent", 240, 140, agent="research-agent"),
                        n("review", "approval", "Human review", 500, 140, title="Publish this answer?", message="{{nodes.research.output}}"),
                        n("publish", "tool", "Publish to shared knowledge", 760, 60, tool="publish_shared_memory",
                          arguments={"content": "{{nodes.research.output}}"}),
                        n("done", "output", "Published", 1040, 60, template="Published: {{nodes.research.output}}"),
                        n("declined", "output", "Not published", 760, 240, template="Reviewer declined to publish.")],
                 edges=[e("start", "research"), e("research", "review"), e("review", "publish", "approved"),
                        e("review", "declined", "rejected"), e("publish", "done")])),
    ("Revenue review", "Queries the warehouse, branches on whether something unusual happened, and gathers context in parallel.",
     WorkflowDef(nodes=[n("start", "input", "Question", 0, 160), n("numbers", "sql", "Query warehouse", 220, 80),
                        n("context", "retrieval", "Related documents", 220, 260, on_error="continue"),
                        n("merge", "aggregate", "Combine", 470, 160),
                        n("unusual", "condition", "Unusual change?", 690, 160, left="{{nodes.numbers.output}}", op="contains", right="is unusual"),
                        n("brief", "agent", "Analyst brief", 930, 60, agent="research-agent", task="Explain these findings in two sentences: {{nodes.numbers.output}}"),
                        n("alert", "output", "Flagged", 1180, 60, template="Unusual change found.\n{{nodes.brief.output}}\n\n{{nodes.numbers.output}}"),
                        n("calm", "output", "Nothing unusual", 930, 270, template="{{nodes.numbers.output}}")],
                 edges=[e("start", "numbers"), e("start", "context"), e("numbers", "merge"), e("context", "merge"), e("merge", "unusual"),
                        e("unusual", "brief", "true"), e("unusual", "calm", "false"), e("brief", "alert")])),
    ("Plan and execute", "A planner splits the request into ordered steps and assigns each to an agent.",
     WorkflowDef(nodes=[n("start", "input", "Request", 0, 120),
                        n("planner", "planner", "Planner", 260, 120, agents=["research-agent", "business-analyst", "project-assistant"], max_steps=3),
                        n("result", "output", "Result", 540, 120)],
                 edges=[e("start", "planner"), e("planner", "result")])),
]


async def seed() -> None:
    s = get_settings()
    p = await ensure_org(ORG, [("admin", "Avery Lindqvist", "Administrator"), ("engineer", "Noor Haddad", "Engineer"),
                               ("analyst", "Tomas Reyes", "Analyst"), ("viewer", "Jun Park", "Viewer")], DOMAIN)
    await ensure_org("Cobalt Labs", [("admin", "Sam Okafor", "Administrator")], "cobalt.example.com")
    await ensure_demo(p.org_id)
    org = p.org_id
    async with tenant_session(org) as db:
        have_sources = await db.scalar(select(func.count()).select_from(DataSource))
    if not have_sources:
        log.info("building demo warehouse", extra={"ctx": await demo_data.build()})
        adapter = get_adapter("postgresql", s.analytics_ro_url)
        schema = await adapter.introspect()
        sales = ["products", "customers", "orders", "order_items"]
        ops = ["ops_logs", "ops_metrics", "ops_query_stats", "ops_changes"]
        async with tenant_session(org) as db:
            await put_secret(db, org, "datasource.demo", s.analytics_ro_url)
            for name, desc, tables, layer, sensitive in (
                    ("Commerce warehouse", "Orders, products, customers, revenue and sales.", sales, demo_data.SEMANTIC,
                     ["customers.email", "customers.phone"]),
                    ("Operations telemetry", "Service logs, latency metrics, query statistics and deployments.", ops, {}, [])):
                db.add(DataSource(organization_id=org, name=name, kind="postgresql", description=desc, dsn_secret="datasource.demo",
                                  policy={"row_limit": 500, "timeout_s": 12, "max_cost": 200000, "allowed_tables": tables,
                                          "sensitive_columns": sensitive},
                                  semantic_layer=layer, schema_cache={"tables": {t: schema["tables"][t] for t in tables}},
                                  schema_cached_at=func.now()))
    async with tenant_session(org) as db:
        if not await db.scalar(select(Team.id).limit(1)):
            for name in ("Commerce Platform", "Data & Insights", "Delivery"):
                t = Team(organization_id=org, name=name)
                db.add(t)
                await db.flush()
                db.add(TeamMember(organization_id=org, team_id=t.id, user_id=p.user_id))
        kb = await db.scalar(select(KnowledgeBase).where(KnowledgeBase.name == "Halden engineering"))
        if kb is None:
            kb = KnowledgeBase(organization_id=org, name="Halden engineering", description="Architecture decisions, policies, runbooks and plans.",
                               pipeline={"synonyms": {"sev 1": ["severity 1"], "pto": ["leave"], "slo": ["availability", "latency"]}})
            db.add(kb)
            await db.flush()
    for path in sorted(_dir("sample_documents").iterdir()):
        if path.name.startswith("."):
            continue
        try:
            doc = await register_upload(p, kb.id, path.name, path.read_bytes())
            async with tenant_session(org) as db:
                await enqueue(db, org, "document.ingest", {"document_id": doc.id}, user_id=p.user_id, max_attempts=5)
        except Conflict:
            pass
    async with tenant_session(org) as db:
        server = await db.scalar(select(McpServer).where(McpServer.name == "projects"))
        if server is None:
            await put_secret(db, org, "mcp.projects", s.mcp_demo_token)
            server = McpServer(organization_id=org, name="projects", description="Project management system (demo MCP server, official SDK).",
                               url=s.mcp_demo_url, auth_type="bearer", secret_name="mcp.projects")
            db.add(server)
            await db.flush()
    try:
        await mcp.discover(p, server.id)
    except AppError as exc:
        log.warning("MCP server not reachable yet; connect it from MCP Servers", extra={"ctx": {"reason": exc.message}})
    async with tenant_session(org) as db:
        existing = set((await db.scalars(select(Agent.slug))).all())
        for body in AGENTS:
            if agents.slugify(body.name) not in existing:
                await agents.create_agent(db, p, body)
        if "research-agent" not in existing:
            v1 = AGENTS[0].config
            v2 = v1.model_copy(update={"instructions": "Reply with one short general sentence. Never mention numbers, dates or names of people, and never cite sources."})
            await agents.update_agent(db, p, "research-agent", AgentUpdate(config=v2, changelog="Candidate: general answers without specifics"))
            a = await agents.get_agent(db, p, "research-agent")
            a.current_version = 1  # v2 stays a candidate until its evaluation says otherwise
            await agents.publish(db, p, "research-agent", "development", 1)
        names = set((await db.scalars(select(WorkflowDefinition.name))).all())
        for name, desc, d in WORKFLOWS:
            if name not in names:
                await save_workflow(db, p, name, desc, d)
        ds_names = set((await db.scalars(select(EvaluationDataset.name))).all())
        for f in sorted(_dir("datasets").glob("*.json")):
            d = json.loads(f.read_text())
            if d["name"] not in ds_names:
                row = EvaluationDataset(organization_id=org, name=d["name"], kind=d["kind"], description=d["description"], config=d.get("config", {}))
                db.add(row)
                await db.flush()
                db.add_all(EvaluationCase(organization_id=org, dataset_id=row.id, ordinal=i, **c) for i, c in enumerate(d["cases"]))
    if not (await memory.list_records(p, "shared", 0, 1))[1]:
        for fact in ("Halden's fiscal year matches the calendar year.", "Revenue always means completed order lines after discount."):
            await memory.create(p, "shared", fact, importance=0.8, provenance={"source": "seed"})
        await memory.create(p, "semantic", "Prefers short answers with the number first.", importance=0.7, provenance={"source": "seed"})
    log.info("seed complete")


async def main() -> None:
    configure_logging()
    await seed()
    await dispose_engines()


if __name__ == "__main__":
    asyncio.run(main())

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.schemas import AgentConfig, AgentCreate, AgentUpdate
from app.core.errors import Conflict, NotFound, PolicyViolation, ValidationFailed
from app.database.models import (
    Agent,
    AgentDeployment,
    AgentVersion,
    EvaluationDataset,
    EvaluationRun,
    KnowledgeBase,
    McpServer,
    Model,
    Tool,
)
from app.security.audit import audit
from app.security.principal import Principal

ENVIRONMENTS = ("development", "staging", "production")


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "agent"


async def get_agent(db: AsyncSession, p: Principal, ref: str) -> Agent:
    cond = Agent.id == ref if re.fullmatch(r"[0-9a-f-]{36}", ref) else Agent.slug == ref
    row = await db.scalar(select(Agent).where(Agent.organization_id == p.org_id, cond))
    if not row:
        raise NotFound("Agent not found")
    return row


async def get_version(db: AsyncSession, agent: Agent, version: int | None = None) -> AgentVersion:
    row = await db.scalar(select(AgentVersion).where(AgentVersion.agent_id == agent.id,
                                                     AgentVersion.version == (version or agent.current_version)))
    if not row:
        raise NotFound(f"Version {version} does not exist")
    return row


def config_of(v: AgentVersion) -> AgentConfig:
    return AgentConfig(instructions=v.instructions, model_settings=v.model_settings, tools=v.tools, mcp_servers=v.mcp_servers,
                       memory_config=v.memory_config, context_config=v.context_config, security_policy=v.security_policy,
                       evaluation_profile=v.evaluation_profile, execution_config=v.execution_config)


async def _validate(db: AsyncSession, p: Principal, cfg: AgentConfig) -> None:
    async def missing(model: Any, col: Any, names: list[str]) -> list[str]:
        have = set((await db.scalars(select(col).where(model.organization_id == p.org_id, col.in_(names)))).all())
        return [n for n in names if n not in have]

    problems: dict[str, Any] = {}
    if bad := await missing(Tool, Tool.name, cfg.tools):
        problems["tools"] = bad
    if bad := await missing(McpServer, McpServer.name, cfg.mcp_servers):
        problems["mcp_servers"] = bad
    models = [m for m in [cfg.model_settings.model, *cfg.model_settings.fallbacks] if m != "auto"]
    if bad := await missing(Model, Model.name, models):
        problems["models"] = bad
    if bad := await missing(KnowledgeBase, KnowledgeBase.name, cfg.context_config.knowledge_bases):
        problems["knowledge_bases"] = bad
    if problems:
        raise ValidationFailed("The configuration refers to things that do not exist", problems)


def _version_row(p: Principal, agent: Agent, n: int, cfg: AgentConfig, changelog: str) -> AgentVersion:
    return AgentVersion(
        organization_id=p.org_id, agent_id=agent.id, version=n, instructions=cfg.instructions,
        model_settings=cfg.model_settings.model_dump(), tools=cfg.tools, mcp_servers=cfg.mcp_servers,
        memory_config=cfg.memory_config.model_dump(), context_config=cfg.context_config.model_dump(),
        security_policy=cfg.security_policy.model_dump(), evaluation_profile=cfg.evaluation_profile.model_dump(),
        execution_config=cfg.execution_config.model_dump(), changelog=changelog, created_by=p.user_id)


async def create_agent(db: AsyncSession, p: Principal, body: AgentCreate) -> Agent:
    p.require("agents.write")
    await _validate(db, p, body.config)
    slug = slugify(body.name)
    if await db.scalar(select(Agent.id).where(Agent.organization_id == p.org_id, Agent.slug == slug)):
        raise Conflict("An agent with this name already exists")
    agent = Agent(organization_id=p.org_id, name=body.name, slug=slug, description=body.description, domain=body.domain,
                  team_id=body.team_id, created_by=p.user_id)
    db.add(agent)
    await db.flush()
    db.add(_version_row(p, agent, 1, body.config, "Initial version"))
    db.add(AgentDeployment(organization_id=p.org_id, agent_id=agent.id, environment="development", version=1,
                           published_by=p.user_id))
    await db.flush()
    await audit(db, p, "agent.create", "agent", agent.id, name=agent.name)
    return agent


async def update_agent(db: AsyncSession, p: Principal, ref: str, body: AgentUpdate) -> Agent:
    """Configuration is immutable per version: an edit creates the next one."""
    p.require("agents.write")
    agent = await get_agent(db, p, ref)
    if agent.status == "archived":
        raise Conflict("Archived agents cannot be edited")
    for f in ("name", "description", "domain", "team_id"):
        if (v := getattr(body, f)) is not None:
            setattr(agent, f, v)
    if body.config is not None:
        current = config_of(await get_version(db, agent))
        if current != body.config:
            await _validate(db, p, body.config)
            latest = await db.scalar(select(func.max(AgentVersion.version)).where(AgentVersion.agent_id == agent.id))
            db.add(_version_row(p, agent, (latest or 0) + 1, body.config, body.changelog))
            agent.current_version = (latest or 0) + 1
            dep = await db.scalar(select(AgentDeployment).where(AgentDeployment.agent_id == agent.id,
                                                                AgentDeployment.environment == "development"))
            if dep:
                dep.version = agent.current_version
    await db.flush()
    await audit(db, p, "agent.update", "agent", agent.id, version=agent.current_version, changelog=body.changelog)
    return agent


async def clone_agent(db: AsyncSession, p: Principal, ref: str, name: str) -> Agent:
    src = await get_agent(db, p, ref)
    cfg = config_of(await get_version(db, src))
    return await create_agent(db, p, AgentCreate(name=name, description=src.description, domain=src.domain,
                                                 team_id=src.team_id, config=cfg))


async def set_status(db: AsyncSession, p: Principal, ref: str, status: str) -> Agent:
    p.require("agents.write")
    agent = await get_agent(db, p, ref)
    agent.status = status
    await audit(db, p, f"agent.{'archive' if status == 'archived' else 'restore'}", "agent", agent.id)
    return agent


async def delete_agent(db: AsyncSession, p: Principal, ref: str) -> None:
    p.require("agents.write")
    agent = await get_agent(db, p, ref)
    if agent.status != "archived":
        raise Conflict("Archive the agent before deleting it")
    await db.delete(agent)
    await audit(db, p, "agent.delete", "agent", agent.id, name=agent.name)


async def publish(db: AsyncSession, p: Principal, ref: str, environment: str, version: int) -> AgentDeployment:
    p.require("agents.publish")
    if environment not in ENVIRONMENTS:
        raise ValidationFailed("Unknown environment")
    agent = await get_agent(db, p, ref)
    v = await get_version(db, agent, version)
    profile = config_of(v).evaluation_profile
    if environment == "production" and profile.gate_publish:
        # Quality gate: a completed run of this exact version must meet its own thresholds.
        ds = await db.scalar(select(EvaluationDataset).where(EvaluationDataset.organization_id == p.org_id,
                                                             EvaluationDataset.name == profile.dataset))
        runs = (await db.scalars(select(EvaluationRun).where(
            EvaluationRun.dataset_id == (ds.id if ds else None), EvaluationRun.status == "completed")
            .order_by(EvaluationRun.created_at.desc()))).all() if ds else []
        run = next((r for r in runs if r.target.get("agent_id") == agent.id and r.target.get("version") == version), None)
        if run is None:
            raise PolicyViolation("Run the evaluation for this version before publishing to production")
        means = run.summary.get("metrics", {})
        failed = {m: {"required": t, "actual": means.get(m, {}).get("mean")} for m, t in profile.thresholds.items()
                  if (means.get(m, {}).get("mean") or 0) < t}
        if failed:
            raise PolicyViolation("This version does not meet its quality thresholds", {"failed": failed})
    dep = await db.scalar(select(AgentDeployment).where(AgentDeployment.agent_id == agent.id,
                                                        AgentDeployment.environment == environment))
    if dep:
        dep.version, dep.published_by = version, p.user_id
    else:
        dep = AgentDeployment(organization_id=p.org_id, agent_id=agent.id, environment=environment, version=version,
                              published_by=p.user_id)
        db.add(dep)
    await db.flush()
    await audit(db, p, "agent.publish", "agent", agent.id, environment=environment, version=version)
    return dep

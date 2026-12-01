from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, text

from app.api.deps import CurrentUser, Db, dump
from app.core.egress import assert_egress_allowed
from app.core.errors import Conflict, NotFound
from app.core.responses import Page, ok, page_params, paged
from app.database.models import Model, ModelProvider, ModelRequest
from app.models.base import ChatMessage, ChatRequest
from app.models.gateway import CallContext, gateway
from app.routing.model_policy import TaskProfile
from app.security.audit import audit
from app.security.secrets import put_secret

router = APIRouter(tags=["Models"])


class ProviderBody(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    kind: Literal["openai_compatible", "anthropic", "gemini", "huggingface", "ollama", "transformers"]
    base_url: str = ""
    api_key: str | None = Field(None, max_length=4000)


class ProviderPatch(BaseModel):
    enabled: bool | None = None
    api_key: str | None = Field(None, max_length=4000)
    rate_limit_rpm: int | None = Field(None, ge=1, le=100000)


class ModelBody(BaseModel):
    provider_id: str
    name: str = Field(min_length=1, max_length=160)
    display_name: str = Field(min_length=1, max_length=120)
    capabilities: list[str] = ["chat"]
    context_window: int = Field(8192, ge=256)
    max_output: int = Field(1024, ge=16)
    quality_tier: int = Field(2, ge=1, le=5)
    cost_input_per_m: float | None = Field(None, ge=0)
    cost_output_per_m: float | None = Field(None, ge=0)
    options: dict[str, Any] = {}


class ModelPatch(BaseModel):
    enabled: bool | None = None
    quality_tier: int | None = Field(None, ge=1, le=5)
    cost_input_per_m: float | None = Field(None, ge=0)
    cost_output_per_m: float | None = Field(None, ge=0)


class RouteBody(BaseModel):
    complexity: float = Field(0.3, ge=0, le=1)
    context_tokens: int = Field(500, ge=0)
    max_output: int = Field(512, ge=1)
    needs: list[str] = []
    min_quality: int = Field(1, ge=1, le=5)
    max_latency_ms: float | None = None
    max_cost_usd: float | None = None
    priority: Literal["balanced", "quality", "latency", "cost"] = "balanced"


class ChatBody(BaseModel):
    model_config = ConfigDict(protected_namespaces=())
    messages: list[dict[str, str]] = Field(min_length=1, max_length=100)
    model: str = "auto"
    max_tokens: int = Field(256, ge=1, le=8000)
    temperature: float | None = 0.1


@router.get("/providers")
async def providers(p: CurrentUser, db: Db) -> Any:
    p.require("models.read")
    rows = (await db.scalars(select(ModelProvider).order_by(ModelProvider.name))).all()
    n = dict((await db.execute(select(Model.provider_id, func.count()).group_by(Model.provider_id))).all())
    return ok([dump(r, "secret_name", configured=await gateway.is_configured(db, r), models=n.get(r.id, 0)) for r in rows])


@router.post("/providers", status_code=201)
async def create_provider(body: ProviderBody, p: CurrentUser, db: Db) -> Any:
    p.require("models.manage")
    if body.base_url:
        await assert_egress_allowed(body.base_url)
    if await db.scalar(select(ModelProvider.id).where(ModelProvider.organization_id == p.org_id, ModelProvider.name == body.name)):
        raise Conflict("A provider with this name exists")
    row = ModelProvider(organization_id=p.org_id, name=body.name, kind=body.kind, base_url=body.base_url)
    db.add(row)
    await db.flush()
    if body.api_key:
        row.secret_name = f"provider.{row.id}"
        await put_secret(db, p.org_id, row.secret_name, body.api_key)
    await audit(db, p, "provider.create", "model_provider", row.id, name=body.name, kind=body.kind)
    return ok(dump(row, "secret_name", configured=await gateway.is_configured(db, row)))


async def _provider(db: Any, p: Any, pid: str) -> ModelProvider:
    row = await db.scalar(select(ModelProvider).where(ModelProvider.organization_id == p.org_id, ModelProvider.id == pid))
    if not row:
        raise NotFound("Provider not found")
    return row


@router.patch("/providers/{pid}")
async def update_provider(pid: str, body: ProviderPatch, p: CurrentUser, db: Db) -> Any:
    p.require("models.manage")
    row = await _provider(db, p, pid)
    if body.api_key:
        row.secret_name = row.secret_name or f"provider.{row.id}"
        await put_secret(db, p.org_id, row.secret_name, body.api_key)
    if body.enabled is not None:
        row.enabled = body.enabled
    if body.rate_limit_rpm:
        row.rate_limit_rpm = body.rate_limit_rpm
    await audit(db, p, "provider.update", "model_provider", pid, key_replaced=bool(body.api_key), enabled=body.enabled)
    return ok(dump(row, "secret_name", configured=await gateway.is_configured(db, row)))


@router.post("/providers/{pid}/check")
async def check(pid: str, p: CurrentUser, db: Db) -> Any:
    p.require("models.read")
    return ok(await gateway.check_health(db, await _provider(db, p, pid)))


@router.get("/models")
async def models(p: CurrentUser, db: Db) -> Any:
    p.require("models.read")
    rows = (await db.execute(select(Model, ModelProvider).join(ModelProvider, ModelProvider.id == Model.provider_id)
                             .order_by(ModelProvider.name, Model.name))).all()
    st = {str(r.model_id): r for r in (await db.execute(text("""
        SELECT model_id, count(*) n, avg((status='ok')::int) ok, sum(input_tokens) ti, sum(output_tokens) tok, sum(cost_usd) cost,
          percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) p50, percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) p95,
          percentile_cont(0.5) WITHIN GROUP (ORDER BY ttft_ms) ttft
        FROM model_requests WHERE created_at > now() - interval '30 days' AND model_id IS NOT NULL GROUP BY 1"""))).all()}
    out = []
    for m, pr in rows:
        s = st.get(m.id)
        out.append(dump(m, provider=pr.name, provider_kind=pr.kind, configured=await gateway.is_configured(db, pr),
                        stats={"requests": s.n, "success_rate": float(s.ok), "input_tokens": s.ti, "output_tokens": s.tok,
                               "cost_usd": s.cost, "p50_ms": s.p50, "p95_ms": s.p95, "ttft_ms": s.ttft} if s else None))
    return ok(out)


@router.post("/models", status_code=201)
async def create_model(body: ModelBody, p: CurrentUser, db: Db) -> Any:
    p.require("models.manage")
    await _provider(db, p, body.provider_id)
    if await db.scalar(select(Model.id).where(Model.provider_id == body.provider_id, Model.name == body.name)):
        raise Conflict("This model is already registered")
    row = Model(organization_id=p.org_id, **body.model_dump())
    db.add(row)
    await db.flush()
    await audit(db, p, "model.register", "model", row.id, name=body.name)
    return ok(dump(row))


@router.patch("/models/{mid}")
async def update_model(mid: str, body: ModelPatch, p: CurrentUser, db: Db) -> Any:
    p.require("models.manage")
    row = await db.scalar(select(Model).where(Model.organization_id == p.org_id, Model.id == mid))
    if not row:
        raise NotFound("Model not found")
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(row, k, v)
    await audit(db, p, "model.update", "model", mid, **body.model_dump(exclude_unset=True))
    return ok(dump(row))


@router.post("/models/route")
async def route(body: RouteBody, p: CurrentUser) -> Any:
    """Explain which model the gateway would choose for a task, and why the others were not."""
    p.require("models.read")
    d = body.model_dump()
    return ok([s.to_dict() for s in await gateway.rank(p.org_id, TaskProfile(**{**d, "needs": set(d["needs"])}))])


@router.post("/models/chat")
async def chat(body: ChatBody, p: CurrentUser) -> Any:
    p.require("models.invoke")
    res = await gateway.chat(CallContext(p.org_id, "direct"), ChatRequest(
        [ChatMessage(m.get("role", "user"), m.get("content", "")) for m in body.messages], max_tokens=body.max_tokens,
        temperature=body.temperature), model=body.model)
    return ok({"text": res.text, "model": res.model, "provider": res.provider, "input_tokens": res.input_tokens,
               "output_tokens": res.output_tokens, "cost_usd": res.cost_usd, "latency_ms": res.latency_ms, "ttft_ms": res.ttft_ms,
               "fallback_from": res.fallback_from})


@router.get("/model-requests")
async def requests(p: CurrentUser, db: Db, page: Page = Depends(page_params)) -> Any:
    p.require("models.read")
    total = await db.scalar(select(func.count()).select_from(ModelRequest))
    rows = (await db.scalars(select(ModelRequest).order_by(ModelRequest.created_at.desc()).offset(page.offset).limit(page.page_size))).all()
    return paged([dump(r) for r in rows], total or 0, page)

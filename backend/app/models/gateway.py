"""Model gateway: one door for every model call.

resolve → rate limit → circuit breaker → retry with backoff → fallback → account (tokens, cost, latency, TTFT).
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

import jsonschema
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert

from app.budgets import service as budgets
from app.core.config import get_settings
from app.core.context import agent_id_var, user_id_var
from app.core.errors import AppError, Cancelled, NotFound, OperationTimeout, ProviderError, ProviderUnconfigured, RateLimited
from app.core.logging import get_logger
from app.core.plugins import registry
from app.database.models import Model, ModelProvider, ModelRequest, UsageMetric
from app.database.session import tenant_session
from app.models import providers as p
from app.models.base import ChatMessage, ChatRequest, ToolCall
from app.models.test_engine import TestEngineProvider
from app.observability import metrics
from app.observability.tracing import current_trace_id, span
from app.routing.model_policy import ModelStats, Scored, TaskProfile, estimate_cost, rank
from app.security import ratelimit
from app.security.secrets import get_secret

log = get_logger(__name__)
OnDelta = Callable[[str], Awaitable[None]]

FACTORIES: dict[str, Callable[..., Any]] = {
    "ollama": p.OllamaProvider, "openai_compatible": p.OpenAICompatibleProvider, "anthropic": p.AnthropicProvider,
    "gemini": p.GeminiProvider, "huggingface": p.HuggingFaceProvider, "transformers": p.TransformersProvider,
    "test_engine": TestEngineProvider,
}


@dataclass
class ChatResult:
    text: str
    tool_calls: list[ToolCall]
    model: str
    model_id: str
    provider: str
    input_tokens: int
    output_tokens: int
    cost_usd: float | None
    latency_ms: float
    ttft_ms: float | None
    finish_reason: str
    fallback_from: str | None = None
    attempts: int = 1


@dataclass
class _Breaker:
    failures: int = 0
    opened_at: float = 0.0
    threshold: int = 4
    cooldown: float = 30.0

    @property
    def open(self) -> bool:
        return self.failures >= self.threshold and time.monotonic() - self.opened_at < self.cooldown

    def record(self, ok: bool) -> None:
        if ok:
            self.failures = 0
        else:
            self.failures += 1
            if self.failures >= self.threshold:
                self.opened_at = time.monotonic()


@dataclass
class CallContext:
    org_id: str
    purpose: str = "chat"
    execution_id: str | None = None
    agent_key: str = ""

    async def reserve(self, model: Model, tokens_in: int, max_out: int, ttl_s: float) -> budgets.Hold:
        return await budgets.reserve(self.org_id, user_id_var.get(), agent_id_var.get(),
                                     estimate_cost(model, tokens_in, max_out), tokens_in + max_out, ttl_s)


def _request_tokens(req: ChatRequest, chars_per_token: int) -> int:
    chars = sum(len(m.content) + sum(len(json.dumps(c.to_dict())) for c in m.tool_calls) for m in req.messages)
    chars += sum(len(t.name) + len(t.description) + len(json.dumps(t.input_schema)) for t in req.tools)
    return chars // chars_per_token + 16 * len(req.messages) + 1


@dataclass
class ModelGateway:
    _clients: dict[tuple[str, str, str], Any] = field(default_factory=dict)
    _breakers: dict[str, _Breaker] = field(default_factory=dict)
    # A CPU-bound local model serves one generation at a time; queue here rather than thrash there.
    _local_slots: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(1))

    # -- configuration -------------------------------------------------------------------------------------
    async def _key(self, db: Any, provider: ModelProvider) -> str:
        secret = await get_secret(db, provider.organization_id, provider.secret_name)
        return secret or (os.environ.get(provider.env_key, "") or getattr(get_settings(), provider.env_key.lower(), "")
                          if provider.env_key else "")

    async def client(self, db: Any, provider: ModelProvider) -> Any:
        key = await self._key(db, provider)
        base = provider.base_url
        if provider.kind == "ollama":
            base = get_settings().ollama_base_url
        cache_key = (provider.id, base, key)
        if cache_key not in self._clients:
            factory = registry.providers.get(provider.kind) or FACTORIES.get(provider.kind)
            if factory is None:
                raise ProviderUnconfigured(f"Unknown provider kind {provider.kind}")
            self._clients[cache_key] = factory(base, key)
        return self._clients[cache_key]

    async def is_configured(self, db: Any, provider: ModelProvider) -> bool:
        if provider.kind in ("ollama", "test_engine"):
            return True
        if provider.kind == "transformers":
            import importlib.util

            return importlib.util.find_spec("transformers") is not None
        if provider.kind == "openai_compatible" and "api.openai.com" not in provider.base_url:
            return bool(provider.base_url)
        return bool(await self._key(db, provider))

    async def check_health(self, db: Any, provider: ModelProvider) -> dict[str, Any]:
        provider.checked_at = datetime.now(UTC)
        if not await self.is_configured(db, provider):
            provider.health, provider.health_detail = "unconfigured", "No credentials"
            return {"health": provider.health, "detail": provider.health_detail, "models": []}
        try:
            names = await asyncio.wait_for((await self.client(db, provider)).list_models(), 10)
            provider.health, provider.health_detail = "healthy", f"{len(names)} models visible"
            return {"health": "healthy", "detail": provider.health_detail, "models": names[:200]}
        except (AppError, TimeoutError) as exc:
            provider.health, provider.health_detail = "unhealthy", str(exc)[:300] or "timeout"
            return {"health": "unhealthy", "detail": provider.health_detail, "models": []}

    # -- routing -------------------------------------------------------------------------------------------
    async def rank(self, org_id: str, task: TaskProfile) -> list[Scored]:
        async with tenant_session(org_id) as db:
            rows = (await db.execute(select(Model, ModelProvider).join(ModelProvider, Model.provider_id == ModelProvider.id)
                                     .where(Model.organization_id == org_id))).all()
            configured = {pr.id: await self.is_configured(db, pr) for pr in {r[1].id: r[1] for r in rows}.values()}
            stat_rows = (await db.execute(text("""
                SELECT model_id, percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status='ok') p50,
                       avg((status='ok')::int) ok, count(*) n
                FROM model_requests WHERE created_at > now() - interval '7 days' AND model_id IS NOT NULL
                  AND purpose <> 'embed' GROUP BY model_id"""))).all()
        stats = {str(r.model_id): ModelStats(r.p50, float(r.ok), r.n) for r in stat_rows}
        return rank([(m, pr) for m, pr in rows], task, stats, {k for k, b in self._breakers.items() if b.open}, configured)

    async def _resolve(self, org_id: str, name_or_id: str) -> tuple[Model, ModelProvider]:
        async with tenant_session(org_id) as db:
            stmt = select(Model, ModelProvider).join(ModelProvider, Model.provider_id == ModelProvider.id)
            by_id = re.fullmatch(r"[0-9a-f]{8}-[0-9a-f-]{27}", name_or_id)
            row = (await db.execute(stmt.where(Model.id == name_or_id if by_id else Model.name == name_or_id))).first()
        if not row:
            raise NotFound(f"Model {name_or_id} is not registered")
        return row[0], row[1]

    # -- calls ---------------------------------------------------------------------------------------------
    async def chat(self, ctx: CallContext, req: ChatRequest, *, model: str | None = None, task: TaskProfile | None = None,
                   fallbacks: list[str] | None = None, retries: int = 1, on_delta: OnDelta | None = None) -> ChatResult:
        if model and model != "auto":
            chain = [await self._resolve(ctx.org_id, m) for m in [model, *(fallbacks or [])]]
        else:
            task = task or TaskProfile(context_tokens=sum(len(m.content) for m in req.messages) // 4,
                                       max_output=req.max_tokens, needs={"tools"} if req.tools else set())
            ranked = [s for s in await self.rank(ctx.org_id, task) if not s.rejected]
            if not ranked:
                raise ProviderUnconfigured("No configured model can serve this request")
            chain = [(s.model, s.provider) for s in ranked[:3]]
        first_error: AppError | None = None
        for position, (m, pr) in enumerate(chain):
            emitted = False

            async def relay(piece: str) -> None:
                nonlocal emitted
                emitted = True
                if on_delta:
                    await on_delta(piece)

            attempt = waits = 0
            while attempt <= retries:
                attempt += 1
                try:
                    return await self._attempt(ctx, req, m, pr, attempt,
                                               chain[0][0].name if position else None, relay)
                except RateLimited as exc:
                    # Platform work waits for capacity; a direct caller is told at once and decides for itself.
                    first_error = first_error or exc
                    if ctx.purpose == "direct" or waits >= 7:
                        break
                    waits += 1
                    attempt -= 1
                    metrics.RETRIES.labels(component="rate_limit").inc()
                    await asyncio.sleep(min(10, 2 ** (waits - 1)) * (0.7 + 0.6 * random.random()))
                except AppError as exc:
                    first_error = first_error or exc
                    # Never re-run a generation whose text already reached the caller.
                    if emitted or not exc.retryable:
                        if emitted:
                            raise
                        break
                    if attempt <= retries:
                        metrics.RETRIES.labels(component="model").inc()
                        await asyncio.sleep(min(8, 0.5 * 2 ** (attempt - 1)) + random.random() * 0.3)
        assert first_error is not None
        raise first_error

    async def _attempt(self, ctx: CallContext, req: ChatRequest, model: Model, provider: ModelProvider, attempt: int,
                       fallback_from: str | None, on_delta: OnDelta) -> ChatResult:
        breaker = self._breakers.setdefault(model.id, _Breaker())
        if breaker.open:
            raise ProviderError(f"{model.display_name} is temporarily disabled after repeated failures", retryable=False)
        await ratelimit.check(f"model:{provider.id}", provider.rate_limit_rpm)
        async with tenant_session(ctx.org_id) as db:
            client = await self.client(db, provider)
        req = replace(req, model=model.name, max_tokens=min(req.max_tokens, model.max_output),
                      options={**model.options, **req.options})
        async with span(f"model {model.name}", "model", ctx.org_id, provider=provider.kind, purpose=ctx.purpose,
                        attempt=attempt, fallback_from=fallback_from) as sp:
            text_parts: list[str] = []
            calls: list[ToolCall] = []
            tok_in = tok_out = 0
            finish, ttft = "stop", None
            error: AppError | None = None
            cancelled = False
            slot = self._local_slots if provider.kind in ("ollama", "transformers") else None
            queued = time.perf_counter()
            if slot:
                await slot.acquire()
            # Worst case at three characters per token: an over-estimate costs headroom for a moment, an under-estimate costs money.
            # Reserved after the wait for a local slot, so a reservation never outlives its call.
            try:
                hold = await ctx.reserve(model, _request_tokens(req, 3), req.max_tokens, req.timeout_s)
            except BaseException:
                if slot:
                    slot.release()
                raise
            queue_ms = (time.perf_counter() - queued) * 1000
            start = time.perf_counter()
            try:
                async with asyncio.timeout(req.timeout_s):
                    async for d in client.stream(req):
                        if ttft is None and (d.text or d.tool_call):
                            ttft = (time.perf_counter() - start) * 1000
                        if d.text:
                            text_parts.append(d.text)
                            await on_delta(d.text)
                        if d.tool_call:
                            calls.append(d.tool_call)
                        tok_in = d.input_tokens if d.input_tokens is not None else tok_in
                        tok_out = d.output_tokens if d.output_tokens is not None else tok_out
                        finish = d.finish_reason or finish
            except TimeoutError:
                error = OperationTimeout(f"{model.display_name} exceeded {req.timeout_s:.0f}s")
            except AppError as exc:
                error = exc
            except asyncio.CancelledError:
                cancelled, error = True, Cancelled("The caller stopped waiting")
            except BaseException:
                await budgets.release(hold)
                raise
            finally:
                if slot:
                    slot.release()
            latency = (time.perf_counter() - start) * 1000
            estimated = False
            if not tok_in and not tok_out and (text_parts or error is None or isinstance(error, OperationTimeout | Cancelled)):
                # The provider did the work but never reported usage. Charge an estimate rather than nothing, and say so.
                estimated, tok_in, tok_out = True, _request_tokens(req, 4), sum(map(len, text_parts)) // 4
            breaker.record(error is None or isinstance(error, ProviderUnconfigured | Cancelled))
            metrics.BREAKER.labels(target=model.name).set(int(breaker.open))
            cost = estimate_cost(model, tok_in, tok_out)
            sp.set(latency_ms=round(latency), queue_ms=round(queue_ms), input_tokens=tok_in, output_tokens=tok_out, ttft_ms=ttft, cost_usd=cost, finish_reason=finish,
                   status="error" if error else "ok", tool_calls=[c.name for c in calls])
            await self._account(ctx, model, provider, error, attempt, fallback_from, tok_in, tok_out, cost, latency, ttft,
                                hold, estimated)
            if cancelled:
                raise asyncio.CancelledError
            if error:
                raise error
            return ChatResult("".join(text_parts), calls, model.name, model.id, provider.kind, tok_in, tok_out, cost, latency,
                              ttft, finish, fallback_from, attempt)

    async def _account(self, ctx: CallContext, model: Model, provider: ModelProvider, error: AppError | None, attempt: int,
                       fallback_from: str | None, tok_in: int, tok_out: int, cost: float | None, latency: float,
                       ttft: float | None, hold: budgets.Hold, estimated: bool = False) -> None:
        status = "error" if error else "ok"
        lab = {"provider": provider.kind, "model": model.name}
        metrics.MODEL_CALLS.labels(**lab, status=status).inc()
        metrics.MODEL_LATENCY.labels(**lab).observe(latency / 1000)
        if ttft:
            metrics.MODEL_TTFT.labels(**lab).observe(ttft / 1000)
        metrics.MODEL_TOKENS.labels(**lab, direction="input").inc(tok_in)
        metrics.MODEL_TOKENS.labels(**lab, direction="output").inc(tok_out)
        if cost:
            metrics.MODEL_COST.labels(**lab).inc(cost)
        async with tenant_session(ctx.org_id) as db:
            db.add(ModelRequest(
                organization_id=ctx.org_id, model_id=model.id, provider_kind=provider.kind, model_name=model.name,
                purpose=ctx.purpose, execution_id=ctx.execution_id, user_id=user_id_var.get(), agent_id=agent_id_var.get(),
                estimated=estimated, trace_id=current_trace_id(), status=status,
                error_code=error.code if error else None, attempt=attempt, fallback_from=fallback_from, input_tokens=tok_in,
                output_tokens=tok_out, cost_usd=cost, latency_ms=latency, ttft_ms=ttft))
            await db.flush()
            # Budget rows, then the usage counter: always this order, and as late as possible.
            await budgets.settle(db, hold, cost, tok_in + tok_out)
            vals = {"requests": 1, "failures": int(error is not None), "input_tokens": tok_in, "output_tokens": tok_out,
                    "cost_usd": cost or 0.0, "unpriced_requests": int(cost is None)}
            stmt = insert(UsageMetric).values(organization_id=ctx.org_id, day=datetime.now(UTC).date(),
                                              model_name=model.name, agent_key=ctx.agent_key, **vals)
            await db.execute(stmt.on_conflict_do_update(
                index_elements=["organization_id", "day", "model_name", "agent_key"],
                set_={k: getattr(UsageMetric, k) + v for k, v in vals.items()}))

    async def structured(self, ctx: CallContext, req: ChatRequest, schema: dict[str, Any], **kw: Any) -> tuple[Any, ChatResult]:
        """Constrained decoding where the vendor supports it, validation always, one repair round."""
        req = replace(req, response_schema=schema)
        for round_ in range(2):
            result = await self.chat(ctx, req, **kw)
            try:
                raw = re.sub(r"^```(?:json)?|```$", "", result.text.strip(), flags=re.M).strip()
                start = min((i for i in (raw.find("{"), raw.find("[")) if i >= 0), default=0)
                value = json.loads(raw[start:])
                jsonschema.validate(value, schema)
                return value, result
            except (json.JSONDecodeError, jsonschema.ValidationError) as exc:
                if round_:
                    raise ProviderError("The model did not return valid structured output", {"reason": str(exc)[:200]},
                                        retryable=False) from exc
                req = replace(req, messages=[*req.messages, ChatMessage("assistant", result.text),
                                             ChatMessage("user", f"Invalid: {str(exc)[:200]}. Return only corrected JSON.")])
        raise AssertionError

    async def embed(self, org_id: str, texts: list[str], model: str | None = None) -> list[list[float]]:
        model = model or get_settings().embedding_model
        if not texts:
            return []
        m, provider = await self._resolve(org_id, model)
        async with tenant_session(org_id) as db:
            client = await self.client(db, provider)
        ctx = CallContext(org_id, "embed")
        hold = await ctx.reserve(m, sum(len(t) for t in texts) // 3 + len(texts), 0, 600)
        async with span(f"embed {model}", "embedding", org_id, provider=provider.kind, count=len(texts)):
            start = time.perf_counter()
            out: list[list[float]] = []
            try:
                for i in range(0, len(texts), 16):
                    batch = texts[i:i + 16]
                    for attempt in range(3):
                        try:
                            out += await client.embed(model, batch)
                            break
                        except AppError as exc:
                            if attempt == 2 or not exc.retryable:
                                raise
                            metrics.RETRIES.labels(component="embedding").inc()
                            await asyncio.sleep(0.5 * 2**attempt)
            except BaseException:
                await budgets.release(hold)
                raise
            tokens = sum(len(t) for t in texts) // 4
            await self._account(ctx, m, provider, None, 1, None, tokens, 0,
                                estimate_cost(m, tokens, 0), (time.perf_counter() - start) * 1000, None, hold)
        bad = [len(v) for v in out if len(v) != get_settings().embedding_dim]
        if bad:
            raise ProviderError(f"Embedding dimension {bad[0]} does not match {get_settings().embedding_dim}", retryable=False)
        return out


gateway = ModelGateway()

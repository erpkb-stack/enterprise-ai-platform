"""Retrieval pipeline: expand → keyword + vector → fuse → rerank → compress → cite."""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text

from app.core.config import get_settings
from app.core.errors import AppError, NotFound, ValidationFailed
from app.core.logging import get_logger
from app.database.models import KnowledgeBase
from app.database.session import tenant_session
from app.models.base import ChatMessage, ChatRequest
from app.models.gateway import CallContext, ChatResult, OnDelta, gateway
from app.models.test_engine import stem, words
from app.observability import metrics
from app.observability.tracing import preview, span
from app.retrieval import grounding
from app.retrieval.chunking import count_tokens, sentences
from app.retrieval.rerank import get_reranker
from app.security import injection, restricted
from app.security.principal import Principal

log = get_logger(__name__)

DEFAULT_PIPELINE: dict[str, Any] = {
    "chunk_strategy": "structure", "chunk_size": 220, "chunk_overlap": 40, "embedding_model": "",
    "mode": "hybrid", "candidates": 24, "top_k": 4, "rrf_k": 60, "keyword_weight": 1.0, "vector_weight": 1.0,
    "query_expansion": True, "multi_query": False, "synonyms": {}, "reranker": "lexical", "rerank_weight": 0.5,
    "compress": True, "context_tokens": 700, "max_per_document": 3, "min_relative_score": 0.3, "exclude_flagged": True,
}


def validate_pipeline(p: dict[str, Any]) -> dict[str, Any]:
    unknown = set(p) - set(DEFAULT_PIPELINE)
    if unknown:
        raise ValidationFailed(f"Unknown pipeline settings: {', '.join(sorted(unknown))}")
    out = {**DEFAULT_PIPELINE, **p}
    if out["mode"] not in ("hybrid", "keyword", "semantic"):
        raise ValidationFailed("mode must be hybrid, keyword or semantic")
    if out["chunk_strategy"] not in ("structure", "sentence", "fixed"):
        raise ValidationFailed("chunk_strategy must be structure, sentence or fixed")
    if not 1 <= int(out["top_k"]) <= 20 or not 5 <= int(out["candidates"]) <= 100:
        raise ValidationFailed("top_k must be 1-20 and candidates 5-100")
    get_reranker(out["reranker"])
    return out


@dataclass
class Hit:
    chunk_id: str
    document_id: str
    title: str
    heading: str
    content: str
    score: float
    page: int | None = None
    source_uri: str = ""
    ranks: dict[str, Any] = field(default_factory=dict)
    compressed: str = ""
    flags: list[str] = field(default_factory=list)
    restricted: bool = False

    @property
    def context(self) -> str:
        return self.compressed or self.content

    def to_dict(self, n: int | None = None) -> dict[str, Any]:
        return {"n": n, "chunk_id": self.chunk_id, "document_id": self.document_id, "title": self.title,
                "heading": self.heading, "content": self.content, "context": self.context, "score": round(self.score, 4),
                "page": self.page, "source_uri": self.source_uri, "ranks": self.ranks, "flags": self.flags,
                "restricted": self.restricted}


@dataclass
class Retrieval:
    query: str
    queries: list[str]
    hits: list[Hit]
    pipeline: dict[str, Any]
    latency_ms: float
    degraded: list[str]
    timings: dict[str, float]

    def to_dict(self) -> dict[str, Any]:
        return {"query": self.query, "queries": self.queries, "hits": [h.to_dict(i) for i, h in enumerate(self.hits, 1)],
                "latency_ms": round(self.latency_ms, 1), "degraded": self.degraded,
                "timings": {k: round(v, 1) for k, v in self.timings.items()}, "pipeline": self.pipeline}


def expand(query: str, synonyms: dict[str, list[str]]) -> str:
    low = query.lower()
    extra = [s for key, vals in synonyms.items() if re.search(rf"\b{re.escape(key.lower())}\b", low) for s in vals]
    return f"{query} {' '.join(extra)}" if extra else query


async def _kbs(org: str, user: str, kb_ids: list[str] | None) -> list[KnowledgeBase]:
    from sqlalchemy import select

    async with tenant_session(org, user) as db:  # RLS hides bases this user may not read
        stmt = select(KnowledgeBase).where(KnowledgeBase.organization_id == org)
        if kb_ids:
            stmt = stmt.where(KnowledgeBase.id.in_(kb_ids))
        rows = list((await db.scalars(stmt)).all())
    if kb_ids and len(rows) != len(set(kb_ids)):
        raise NotFound("Knowledge base not found")
    return rows


_SELECT = """c.id chunk_id, c.document_id, d.title, c.heading, c.content, c.meta, d.source_uri,
    (d.visibility = 'restricted' OR k.visibility = 'restricted') restricted"""
_GRANT = """EXISTS (SELECT 1 FROM access_grants g WHERE g.organization_id = :org AND g.resource_type = '{kind}' AND g.resource_id = {id} AND (
    (g.subject_type = 'user' AND g.subject_id = CAST(:uid AS uuid))
    OR (g.subject_type = 'team' AND g.subject_id IN (SELECT team_id FROM team_members WHERE user_id = CAST(:uid AS uuid)))
    OR (g.subject_type = 'role' AND g.subject_id IN (SELECT role_id FROM user_roles WHERE user_id = CAST(:uid AS uuid)))))"""
# The same rule the database enforces (migration 0003), stated again here so that either layer alone is sufficient.
READABLE = f"""(k.visibility = 'organization' OR k.created_by = CAST(:uid AS uuid) OR {_GRANT.format(kind='knowledge_base', id='k.id')})
    AND (d.visibility = 'inherit' OR d.uploaded_by = CAST(:uid AS uuid) OR {_GRANT.format(kind='document', id='d.id')})"""


async def _keyword(org: str, user: str, kbs: list[str], query: str, n: int, filters: dict[str, Any]) -> list[Any]:
    # OR semantics: natural-language questions rarely contain only words present in the answer.
    async with tenant_session(org, user) as db:
        return list((await db.execute(text(f"""
            WITH q AS (SELECT to_tsquery('english', nullif(array_to_string(array(
                SELECT quote_literal(lexeme) FROM unnest(to_tsvector('english', :q))), ' | '), '')) tsq)
            SELECT {_SELECT}, ts_rank_cd(c.tsv, q.tsq, 33) s FROM document_chunks c
            JOIN documents d ON d.id = c.document_id JOIN knowledge_bases k ON k.id = d.knowledge_base_id, q
            WHERE c.organization_id = :org AND c.knowledge_base_id = ANY(CAST(:kbs AS uuid[])) AND c.tsv @@ q.tsq
              AND d.status = 'ready' AND d.meta @> CAST(:f AS jsonb) AND {READABLE}
            ORDER BY s DESC LIMIT :n"""), {"q": query, "org": org, "uid": user, "kbs": kbs, "n": n, "f": _json(filters)})).all())


async def _semantic(org: str, user: str, kbs: list[str], vec: list[float], model: str, n: int, filters: dict[str, Any]) -> list[Any]:
    async with tenant_session(org, user) as db:
        await db.execute(text("SET LOCAL hnsw.iterative_scan = 'relaxed_order'"))
        return list((await db.execute(text(f"""
            SELECT {_SELECT}, 1 - (e.vector <=> CAST(:v AS vector)) s FROM embeddings e
            JOIN document_chunks c ON c.id = e.chunk_id JOIN documents d ON d.id = c.document_id
            JOIN knowledge_bases k ON k.id = d.knowledge_base_id
            WHERE e.organization_id = :org AND e.model = :m AND c.knowledge_base_id = ANY(CAST(:kbs AS uuid[]))
              AND d.status = 'ready' AND d.meta @> CAST(:f AS jsonb) AND {READABLE}
            ORDER BY e.vector <=> CAST(:v AS vector) LIMIT :n"""),
            {"v": str(vec), "org": org, "uid": user, "m": model, "kbs": kbs, "n": n, "f": _json(filters)})).all())


def _json(v: Any) -> str:
    import json

    return json.dumps(v)


def compress(query: str, content: str, budget: int) -> str:
    """Keep the sentences that bear on the question, in original order, plus the lead sentence for context."""
    sents = sentences(content)
    if count_tokens(content) <= budget or len(sents) < 3:
        return content
    q = {stem(w) for w in words(query)}
    scored = sorted(range(len(sents)), key=lambda i: (-len(q & {stem(w) for w in words(sents[i])}), i))
    keep: set[int] = {0}
    used = count_tokens(sents[0])
    for i in scored:
        n = count_tokens(sents[i])
        if i not in keep and used + n <= budget:
            keep.add(i)
            used += n
    out, prev = [], -1
    for i in sorted(keep):
        if prev >= 0 and i != prev + 1:
            out.append("…")
        out.append(sents[i])
        prev = i
    return " ".join(out)


async def embed_query(org: str, query: str, model: str) -> list[float]:
    prefix = "search_query: " if "nomic" in model else ""
    return (await gateway.embed(org, [prefix + query], model))[0]


async def retrieve(principal: Principal, query: str, kb_ids: list[str] | None = None, *, overrides: dict[str, Any] | None = None,
                   filters: dict[str, Any] | None = None) -> Retrieval:
    principal.require("knowledge.read")
    org, start = principal.org_id, time.perf_counter()
    kbs = await _kbs(org, principal.user_id, kb_ids)
    cfg = validate_pipeline({**(kbs[0].pipeline if kbs else {}), **(overrides or {})})
    if not kbs:
        return Retrieval(query, [query], [], cfg, 0, [], {})
    ids = [k.id for k in kbs]
    model = cfg["embedding_model"] or get_settings().embedding_model
    degraded: list[str] = []
    timings: dict[str, float] = {}
    async with span("retrieve", "retrieval", org, query=preview(query, 200), mode=cfg["mode"],
                    knowledge_bases=[k.name for k in kbs]) as sp:
        queries = [expand(query, cfg["synonyms"]) if cfg["query_expansion"] else query]
        if cfg["multi_query"]:
            try:
                value, _ = await gateway.structured(
                    CallContext(org, "query_expansion"),
                    ChatRequest([ChatMessage("user", f"Rewrite this search query two different ways. Query: {query}")],
                                max_tokens=120),
                    {"type": "object", "properties": {"queries": {"type": "array", "items": {"type": "string"}}},
                     "required": ["queries"]}, model=get_settings().default_chat_model)
                queries += [q for q in value["queries"][:2] if q.strip()]
            except AppError as exc:
                degraded.append(f"multi-query unavailable: {exc.code}")
        fused: dict[str, Hit] = {}
        for qi, q in enumerate(queries):
            t0 = time.perf_counter()
            tasks: list[Any] = []
            if cfg["mode"] in ("hybrid", "keyword"):
                tasks.append(("keyword", _keyword(org, principal.user_id, ids, q, cfg["candidates"], filters or {}), cfg["keyword_weight"]))
            if cfg["mode"] in ("hybrid", "semantic"):
                try:
                    vec = await embed_query(org, q, model)
                    tasks.append(("semantic", _semantic(org, principal.user_id, ids, vec, model, cfg["candidates"], filters or {}),
                                  cfg["vector_weight"]))
                except AppError as exc:
                    if cfg["mode"] == "semantic":
                        raise
                    degraded.append(f"semantic search unavailable ({exc.code}); keyword only")
            results = await asyncio.gather(*(t[1] for t in tasks))
            timings[f"search_{qi}"] = (time.perf_counter() - t0) * 1000
            for (kind, _, weight), rows in zip(tasks, results, strict=True):
                for rank, r in enumerate(rows, 1):
                    h = fused.setdefault(str(r.chunk_id), Hit(str(r.chunk_id), str(r.document_id), r.title, r.heading,
                                                              r.content, 0.0, (r.meta or {}).get("page"), r.source_uri,
                                                              flags=(r.meta or {}).get("injection", []),
                                                              restricted=r.restricted))
                    h.score += weight / (cfg["rrf_k"] + rank)
                    h.ranks.setdefault(kind, {"rank": rank, "score": round(float(r.s), 4)})
        pool = sorted(fused.values(), key=lambda h: -h.score)
        if cfg["exclude_flagged"]:
            dropped = [h for h in pool if h.flags]
            if dropped:
                degraded.append(f"{len(dropped)} passage(s) withheld: possible embedded instructions")
                pool = [h for h in pool if not h.flags]
        pool = pool[: cfg["candidates"]]
        if pool:
            t0 = time.perf_counter()
            top = pool[0].score or 1
            try:
                scores = await get_reranker(cfg["reranker"]).score(query, [f"{h.title} {h.heading} {h.content}" for h in pool])
                w = float(cfg["rerank_weight"])
                for h, s in zip(pool, scores, strict=True):
                    h.ranks["rerank"] = round(s, 4)
                    h.score = (1 - w) * h.score / top + w * s
                pool.sort(key=lambda h: -h.score)
            except AppError as exc:
                degraded.append(f"reranker unavailable: {exc.message}")
            timings["rerank"] = (time.perf_counter() - t0) * 1000
        hits: list[Hit] = []
        per_doc: dict[str, int] = {}
        floor = float(cfg["min_relative_score"]) * (pool[0].score if pool else 0)
        for h in pool:
            if h.score < floor:
                break
            if per_doc.get(h.document_id, 0) < cfg["max_per_document"]:
                per_doc[h.document_id] = per_doc.get(h.document_id, 0) + 1
                hits.append(h)
            if len(hits) == cfg["top_k"]:
                break
        if cfg["compress"] and hits:
            budget = max(50, int(cfg["context_tokens"]) // len(hits))
            for h in hits:
                h.compressed = compress(query, h.content, budget)
        if any(h.restricted for h in hits):
            await restricted.mark(org, principal.user_id)  # before anyone else could see what this run derives from them
        latency = (time.perf_counter() - start) * 1000
        metrics.RETRIEVALS.labels(strategy=cfg["mode"]).observe(latency / 1000)
        sp.set(hits=len(hits), top_score=hits[0].score if hits else 0, degraded=degraded, documents=[h.title for h in hits])
    return Retrieval(query, queries, hits, cfg, latency, degraded, timings)


async def still_readable(principal: Principal, hits: list[Hit]) -> bool:
    """Whether someone resuming earlier work may still read what it was built from."""
    ids = {h.document_id for h in hits if h.restricted}
    if not ids:
        return True
    async with tenant_session(principal.org_id, principal.user_id) as db:
        n = await db.scalar(text("SELECT count(*) FROM documents WHERE id = ANY(CAST(:i AS uuid[]))"), {"i": list(ids)})
    return n == len(ids)


def context_block(hits: list[Hit]) -> str:
    return "\n".join(f"[{i}] {h.title}{' - ' + h.heading if h.heading else ''}\n"
                     f"{injection.wrap_untrusted(f'source {i}', h.context)}" for i, h in enumerate(hits, 1))


ANSWER_RULES = (
    "Answer using only the numbered sources. Put the source number in brackets after each statement, like [1]. "
    "If the sources do not contain the answer, say that they do not. Be concise. " + injection.UNTRUSTED_POLICY
)


def citations_for(answer: str, hits: list[Hit]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    g = grounding.check(answer, [f"{h.title} {h.heading} {h.content}" for h in hits])
    used = {n for c in g.claims for n in c["citations"] if 1 <= n <= len(hits)}
    cites = [{**h.to_dict(i), "cited": i in used} for i, h in enumerate(hits, 1)]
    return cites, {"grounded_rate": round(g.grounded_rate, 3), "claims": g.claims, "invalid_citations": g.invalid_citations,
                   "citation_accuracy": None if g.citation_accuracy is None else round(g.citation_accuracy, 3)}


async def answer(principal: Principal, question: str, kb_ids: list[str] | None = None, *, model: str | None = None,
                 overrides: dict[str, Any] | None = None, execution_id: str | None = None,
                 on_delta: OnDelta | None = None) -> dict[str, Any]:
    r = await retrieve(principal, question, kb_ids, overrides=overrides)
    if not r.hits:
        return {"answer": "No relevant sources were found.", "citations": [], "grounding": None, "retrieval": r.to_dict(),
                "model": None}
    result: ChatResult = await gateway.chat(
        CallContext(principal.org_id, "rag", execution_id),
        ChatRequest([ChatMessage("system", ANSWER_RULES),
                     ChatMessage("user", f"{context_block(r.hits)}\n\nQuestion: {question}")], max_tokens=260),
        model=model or get_settings().default_chat_model, on_delta=on_delta)
    cites, ground = citations_for(result.text, r.hits)
    return {"answer": result.text, "citations": cites, "grounding": ground, "retrieval": r.to_dict(), "model": result.model,
            "provider": result.provider, "latency_ms": result.latency_ms, "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens}

"""Memory: six types, strict ownership.

`shared` records are organizational facts: they need `memory.share` to write and have no owner. Every other type belongs
to one user and is never visible to another, including administrators. RLS blocks other tenants underneath all of this.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Select, and_, func, or_, select, update

from app.core.errors import AppError, NotFound, ValidationFailed
from app.core.logging import get_logger
from app.database.models import MemoryRecord
from app.database.session import tenant_session
from app.models.gateway import gateway
from app.models.test_engine import stem, words
from app.observability.tracing import preview, span
from app.retrieval.service import embed_query
from app.security import injection, restricted
from app.security.audit import audit
from app.security.principal import Principal

log = get_logger(__name__)
TYPES = ("working", "conversation", "episodic", "semantic", "long_term", "shared")
DEFAULT_TTL: dict[str, timedelta | None] = {
    "working": timedelta(hours=1), "conversation": timedelta(days=30), "episodic": timedelta(days=90),
    "semantic": None, "long_term": None, "shared": None}


def _visible(p: Principal) -> Any:
    perms = list(p.permissions)
    return and_(
        MemoryRecord.organization_id == p.org_id,
        or_(MemoryRecord.type == "shared", MemoryRecord.user_id == p.user_id),
        or_(MemoryRecord.access_permission.is_(None), MemoryRecord.access_permission.in_(perms)),
        MemoryRecord.superseded_by.is_(None),
        or_(MemoryRecord.expires_at.is_(None), MemoryRecord.expires_at > func.now()))


async def _embed(org: str, content: str) -> list[float] | None:
    from app.core.config import get_settings

    model = get_settings().embedding_model
    try:
        prefix = "search_document: " if "nomic" in model else ""
        return (await gateway.embed(org, [prefix + content], model))[0]
    except AppError as exc:
        log.warning("memory stored without vector", extra={"ctx": {"code": exc.code}})
        return None


async def create(p: Principal, type_: str, content: str, *, agent_id: str | None = None, conversation_id: str | None = None,
                 importance: float = 0.5, provenance: dict[str, Any] | None = None, ttl_seconds: int | None = None,
                 access_permission: str | None = None) -> MemoryRecord:
    if type_ not in TYPES:
        raise ValidationFailed(f"Memory type must be one of {', '.join(TYPES)}")
    p.require("memory.share" if type_ == "shared" else "memory.write")
    if type_ == "shared":
        restricted.refuse_sharing()
    content = content.strip()
    if not content or len(content) > 8000:
        raise ValidationFailed("Memory content must be 1-8000 characters")
    flags = injection.scan(content)
    if flags and type_ == "shared":
        raise ValidationFailed("Shared knowledge may not contain instruction-like text", {"flags": flags})
    ttl = timedelta(seconds=ttl_seconds) if ttl_seconds else DEFAULT_TTL[type_]
    vec = await _embed(p.org_id, content)
    async with tenant_session(p.org_id) as db:
        row = MemoryRecord(
            organization_id=p.org_id, type=type_, user_id=None if type_ == "shared" else p.user_id, agent_id=agent_id,
            conversation_id=conversation_id, content=content, vector=vec, importance=max(0.0, min(1.0, importance)),
            provenance={**(provenance or {"source": "user"}), "author": p.user_id, "flags": flags, "restricted": restricted.active()},
            expires_at=datetime.now(UTC) + ttl if ttl else None, access_permission=access_permission)
        db.add(row)
        await db.flush()
        row.root_id = row.id
        await audit(db, p, "memory.create", "memory", row.id, type=type_)
        return row


async def get(p: Principal, memory_id: str) -> MemoryRecord:
    async with tenant_session(p.org_id) as db:
        row = await db.scalar(select(MemoryRecord).where(_visible(p), MemoryRecord.id == memory_id))
        if not row:
            raise NotFound("Memory not found")
        return row


async def revise(p: Principal, memory_id: str, content: str) -> MemoryRecord:
    old = await get(p, memory_id)
    p.require("memory.share" if old.type == "shared" else "memory.write")
    vec = await _embed(p.org_id, content)
    async with tenant_session(p.org_id) as db:
        new = MemoryRecord(
            organization_id=p.org_id, type=old.type, user_id=old.user_id, agent_id=old.agent_id,
            conversation_id=old.conversation_id, content=content.strip(), vector=vec, importance=old.importance,
            provenance={**old.provenance, "revised_by": p.user_id}, expires_at=old.expires_at,
            access_permission=old.access_permission, version=old.version + 1, root_id=old.root_id or old.id)
        db.add(new)
        await db.flush()
        await db.execute(update(MemoryRecord).where(MemoryRecord.id == old.id).values(superseded_by=new.id))
        await audit(db, p, "memory.revise", "memory", new.id, version=new.version)
        return new


async def history(p: Principal, memory_id: str) -> list[MemoryRecord]:
    row = await get(p, memory_id)
    async with tenant_session(p.org_id) as db:
        return list((await db.scalars(select(MemoryRecord).where(
            MemoryRecord.organization_id == p.org_id, MemoryRecord.root_id == row.root_id)
            .order_by(MemoryRecord.version.desc()))).all())


async def remove(p: Principal, memory_id: str) -> None:
    """Hard delete of every version: deletion requests must leave nothing behind."""
    row = await get(p, memory_id)
    p.require("memory.share" if row.type == "shared" else "memory.write")
    async with tenant_session(p.org_id) as db:
        for r in (await db.scalars(select(MemoryRecord).where(MemoryRecord.root_id == row.root_id))).all():
            await db.delete(r)
        await audit(db, p, "memory.delete", "memory", memory_id, type=row.type)


def _filtered(p: Principal, types: list[str] | None, agent_id: str | None, conversation_id: str | None) -> Select[Any]:
    stmt = select(MemoryRecord).where(_visible(p))
    if types:
        stmt = stmt.where(MemoryRecord.type.in_(types))
    if agent_id:
        stmt = stmt.where(or_(MemoryRecord.agent_id.is_(None), MemoryRecord.agent_id == agent_id))
    # Working and conversation memory never leaves its own conversation.
    return stmt.where(or_(MemoryRecord.type.not_in(["working", "conversation"]),
                          MemoryRecord.conversation_id == conversation_id)) if conversation_id else stmt


async def list_records(p: Principal, type_: str | None, offset: int, limit: int) -> tuple[list[MemoryRecord], int]:
    p.require("memory.read")
    async with tenant_session(p.org_id) as db:
        base = _filtered(p, [type_] if type_ else None, None, None)
        total = await db.scalar(select(func.count()).select_from(base.subquery()))
        rows = await db.scalars(base.order_by(MemoryRecord.created_at.desc()).offset(offset).limit(limit))
        return list(rows.all()), total or 0


async def search(p: Principal, query: str, *, types: list[str] | None = None, agent_id: str | None = None,
                 conversation_id: str | None = None, limit: int = 5, min_score: float = 0.6) -> list[dict[str, Any]]:
    """Relevance = similarity, recency and importance, with access counts as a small prior."""
    from app.core.config import get_settings

    p.require("memory.read")
    async with span("memory recall", "memory", p.org_id, query=preview(query, 160)) as sp:
        try:
            vec: list[float] | None = await embed_query(p.org_id, query, get_settings().embedding_model)
        except AppError:
            vec = None
        async with tenant_session(p.org_id) as db:
            stmt = _filtered(p, types, agent_id, conversation_id)
            if vec is not None:
                dist = MemoryRecord.vector.cosine_distance(vec)
                rows = (await db.execute(stmt.add_columns(dist.label("d")).order_by(dist.nulls_last()).limit(50))).all()
            else:
                rows = [(m, None) for m in (await db.scalars(stmt.limit(200))).all()]
            q = {stem(w) for w in words(query)}
            now = datetime.now(UTC)
            out = []
            for m, d in rows:
                lex = len(q & {stem(w) for w in words(m.content)}) / (len(q) or 1)
                sim = max(lex, 1 - float(d)) if d is not None else lex
                if sim < (min_score if d is not None else 0.2) and lex < 0.3:
                    continue
                age_days = (now - m.created_at).total_seconds() / 86400
                recency = math.exp(-age_days / 45)
                score = 0.65 * sim + 0.15 * recency + 0.15 * m.importance + 0.05 * min(1, m.access_count / 20)
                out.append({"id": m.id, "type": m.type, "content": m.content, "score": round(score, 4),
                            "similarity": round(sim, 4), "recency": round(recency, 4), "importance": m.importance,
                            "provenance": m.provenance, "version": m.version, "created_at": m.created_at,
                            "expires_at": m.expires_at})
            out.sort(key=lambda r: -r["score"])
            out = out[:limit]
            if out:
                await db.execute(update(MemoryRecord).where(MemoryRecord.id.in_([r["id"] for r in out])).values(
                    access_count=MemoryRecord.access_count + 1, last_accessed_at=now))
        sp.set(recalled=len(out))
        return out

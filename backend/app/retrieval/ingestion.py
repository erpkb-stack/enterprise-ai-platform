from __future__ import annotations

import asyncio
from typing import Any

import httpx
from sqlalchemy import delete, select

from app.core.config import get_settings
from app.core.crypto import sha256
from app.core.egress import assert_egress_allowed
from app.core.errors import AppError, Conflict, NotFound, PolicyViolation, ProviderError
from app.core.storage import get_store
from app.database.models import AccessGrant, Document, DocumentChunk, Embedding, KnowledgeBase
from app.database.session import tenant_session
from app.models.gateway import gateway
from app.observability.tracing import span
from app.retrieval.chunking import chunk_sections
from app.retrieval.parsing import check_file, parse
from app.retrieval.service import validate_pipeline
from app.security import injection, restricted
from app.security.audit import audit
from app.security.principal import Principal


async def register_upload(principal: Principal, kb_id: str, filename: str, data: bytes, *, source_type: str = "upload",
                          source_uri: str = "", meta: dict[str, Any] | None = None, visibility: str = "inherit") -> Document:
    principal.require("knowledge.write")
    ext = check_file(filename, data, get_settings().max_upload_mb * 1_048_576)
    digest = sha256(data)
    async with tenant_session(principal.org_id, principal.user_id) as db:
        kb = await db.scalar(select(KnowledgeBase).where(KnowledgeBase.organization_id == principal.org_id,
                                                         KnowledgeBase.id == kb_id))
        if not kb:
            raise NotFound("Knowledge base not found")
        if await db.scalar(select(Document.id).where(Document.knowledge_base_id == kb_id, Document.content_hash == digest)):
            raise Conflict("This document is already in the knowledge base")
        key = f"{principal.org_id}/{kb_id}/{digest}{ext}"
        await get_store().put(key, data)
        doc = Document(organization_id=principal.org_id, knowledge_base_id=kb_id, title=filename, source_type=source_type,
                       source_uri=source_uri, object_key=key, content_hash=digest, size_bytes=len(data), meta=meta or {},
                       uploaded_by=principal.user_id, visibility=visibility)
        db.add(doc)
        await db.flush()
        await audit(db, principal, "document.upload", "document", doc.id, filename=filename, bytes=len(data))
        return doc


async def fetch_web(principal: Principal, kb_id: str, url: str, visibility: str = "inherit") -> Document:
    """Only hosts the organization has authorized may be fetched; redirects must stay inside that list."""
    from urllib.parse import urljoin, urlparse

    from app.database.models import Organization

    async with tenant_session(principal.org_id) as db:
        org = await db.get(Organization, principal.org_id)
        allowed = {h.lower() for h in (org.settings.get("web_connector_hosts") or [])}
    async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
        for _ in range(4):
            host = (urlparse(url).hostname or "").lower()
            if host not in allowed:
                raise PolicyViolation(f"{host} is not an authorized web source. Add it in Platform settings.")
            await assert_egress_allowed(url)
            resp = await client.get(url, headers={"User-Agent": "EIAOP-Connector/1.0"})
            if resp.is_redirect:
                url = urljoin(url, resp.headers["location"])
                continue
            break
        else:
            raise PolicyViolation("Too many redirects")
    if resp.status_code != 200:
        raise ProviderError(f"The page returned HTTP {resp.status_code}", retryable=False)
    name = (urlparse(url).path.rsplit("/", 1)[-1] or host).split(".")[0] or host
    return await register_upload(principal, kb_id, f"{name}.html", resp.content, source_type="web", source_uri=url, visibility=visibility)


async def ingest(org_id: str, document_id: str) -> None:
    async with tenant_session(org_id) as db:
        doc = await db.scalar(select(Document).where(Document.organization_id == org_id, Document.id == document_id))
        if not doc:
            raise NotFound("Document not found")
        kb = await db.get(KnowledgeBase, doc.knowledge_base_id)
        cfg = validate_pipeline(kb.pipeline)
        doc.status, doc.error = "processing", None
        key, title, owner = doc.object_key, doc.title, doc.uploaded_by
        private = "restricted" in (doc.visibility, kb.visibility)
    model = cfg["embedding_model"] or get_settings().embedding_model
    async with span("ingest document", "ingestion", org_id, document_id=document_id, title=title) as sp:
        if private:
            await restricted.mark(org_id, owner)
        try:
            data = await get_store().get(key)
            parsed = await asyncio.to_thread(parse, title, data)
            chunks = await asyncio.to_thread(chunk_sections, parsed.sections, cfg["chunk_strategy"], cfg["chunk_size"],
                                             cfg["chunk_overlap"])
            prefix = "search_document: " if "nomic" in model else ""
            vectors = await gateway.embed(org_id, [f"{prefix}{title} {c.heading}\n{c.content}" for c in chunks], model)
            async with tenant_session(org_id) as db:
                await db.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document_id))
                doc = await db.get(Document, document_id)
                flagged = 0
                for i, (c, v) in enumerate(zip(chunks, vectors, strict=True)):
                    flags = injection.scan(c.content)
                    flagged += bool(flags)
                    row = DocumentChunk(organization_id=org_id, document_id=document_id,
                                        knowledge_base_id=doc.knowledge_base_id, ordinal=i, heading=c.heading,
                                        content=c.content, token_count=c.tokens,
                                        meta={**c.meta, **({"injection": flags} if flags else {})})
                    db.add(row)
                    await db.flush()
                    db.add(Embedding(organization_id=org_id, chunk_id=row.id, model=model, vector=v))
                doc.status, doc.chunk_count = "ready", len(chunks)
                doc.meta = {**doc.meta, **parsed.meta, "flagged_chunks": flagged, "embedding_model": model}
            sp.set(chunks=len(chunks), flagged=flagged)
        except AppError as exc:
            async with tenant_session(org_id) as db:
                doc = await db.get(Document, document_id)
                doc.status, doc.error = "failed", exc.message
            raise


async def delete_document(principal: Principal, document_id: str) -> None:
    principal.require("knowledge.write")
    # Someone who administers access may remove a document without being able to read it.
    async with tenant_session(principal.org_id, None if principal.has("knowledge.admin") else principal.user_id) as db:
        doc = await db.scalar(select(Document).where(Document.organization_id == principal.org_id,
                                                     Document.id == document_id))
        if not doc:
            raise NotFound("Document not found")
        await db.execute(delete(AccessGrant).where(AccessGrant.resource_type == "document", AccessGrant.resource_id == document_id))
        key = doc.object_key
        await db.delete(doc)
        await audit(db, principal, "document.delete", "document", document_id, title=doc.title)
    if key:
        await get_store().delete(key)

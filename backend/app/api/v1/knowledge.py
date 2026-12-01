from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, UploadFile
from pydantic import BaseModel, Field, HttpUrl
from sqlalchemy import func, select

from app.api.deps import CurrentUser, Db, dump
from app.core.config import get_settings
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.core.responses import Page, ok, page_params, paged
from app.database.models import Document, DocumentChunk, KnowledgeBase
from app.database.session import tenant_session
from app.retrieval import ingestion, service
from app.security.audit import audit
from app.workers.queue import enqueue

router = APIRouter(tags=["Knowledge"])


class KbBody(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    description: str = Field("", max_length=500)
    pipeline: dict[str, Any] = {}


class WebBody(BaseModel):
    url: HttpUrl


class SearchBody(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    knowledge_bases: list[str] = []
    overrides: dict[str, Any] = {}
    filters: dict[str, Any] = {}


class AnswerBody(SearchBody):
    model: str | None = None


async def _kb(db: Any, p: Any, kid: str) -> KnowledgeBase:
    row = await db.scalar(select(KnowledgeBase).where(KnowledgeBase.organization_id == p.org_id, KnowledgeBase.id == kid))
    if not row:
        raise NotFound("Knowledge base not found")
    return row


@router.get("/knowledge-bases")
async def list_kbs(p: CurrentUser, db: Db) -> Any:
    p.require("knowledge.read")
    rows = (await db.scalars(select(KnowledgeBase).order_by(KnowledgeBase.name))).all()
    st = {r[0]: r for r in (await db.execute(select(
        Document.knowledge_base_id, func.count(), func.coalesce(func.sum(Document.chunk_count), 0),
        func.coalesce(func.sum(Document.size_bytes), 0), func.count().filter(Document.status == "failed")).group_by(Document.knowledge_base_id))).all()}
    return ok([dump(r, pipeline_effective={**service.DEFAULT_PIPELINE, **r.pipeline}, documents=st[r.id][1] if r.id in st else 0,
                    chunks=int(st[r.id][2]) if r.id in st else 0, bytes=int(st[r.id][3]) if r.id in st else 0,
                    failed=st[r.id][4] if r.id in st else 0) for r in rows])


@router.post("/knowledge-bases", status_code=201)
async def create_kb(body: KbBody, p: CurrentUser, db: Db) -> Any:
    p.require("knowledge.write")
    service.validate_pipeline(body.pipeline)
    if await db.scalar(select(KnowledgeBase.id).where(KnowledgeBase.organization_id == p.org_id, KnowledgeBase.name == body.name)):
        raise Conflict("A knowledge base with this name exists")
    row = KnowledgeBase(organization_id=p.org_id, **body.model_dump())
    db.add(row)
    await db.flush()
    await audit(db, p, "knowledge_base.create", "knowledge_base", row.id, name=body.name)
    return ok(dump(row))


@router.put("/knowledge-bases/{kid}")
async def update_kb(kid: str, body: KbBody, p: CurrentUser, db: Db) -> Any:
    """Saving new chunking or embedding settings re-ingests every document in the background."""
    p.require("knowledge.write")
    service.validate_pipeline(body.pipeline)
    row = await _kb(db, p, kid)
    before = {**service.DEFAULT_PIPELINE, **row.pipeline}
    after = {**service.DEFAULT_PIPELINE, **body.pipeline}
    row.name, row.description, row.pipeline = body.name, body.description, body.pipeline
    reindex = [k for k in ("chunk_strategy", "chunk_size", "chunk_overlap", "embedding_model") if before[k] != after[k]]
    if reindex:
        for d in (await db.scalars(select(Document).where(Document.knowledge_base_id == kid))).all():
            d.status = "queued"
            await enqueue(db, p.org_id, "document.ingest", {"document_id": d.id}, user_id=p.user_id)
    await audit(db, p, "knowledge_base.update", "knowledge_base", kid, reindex=reindex)
    return ok({**dump(row), "reindexing": bool(reindex)})


@router.delete("/knowledge-bases/{kid}")
async def delete_kb(kid: str, p: CurrentUser, db: Db) -> Any:
    p.require("knowledge.write")
    row = await _kb(db, p, kid)
    if await db.scalar(select(func.count()).select_from(Document).where(Document.knowledge_base_id == kid)):
        raise Conflict("Delete its documents first")
    await db.delete(row)
    await audit(db, p, "knowledge_base.delete", "knowledge_base", kid)
    return ok({"deleted": True})


@router.get("/knowledge-bases/{kid}/documents")
async def documents(kid: str, p: CurrentUser, db: Db, page: Page = Depends(page_params)) -> Any:
    p.require("knowledge.read")
    await _kb(db, p, kid)
    stmt = select(Document).where(Document.knowledge_base_id == kid)
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(stmt.order_by(Document.created_at.desc()).offset(page.offset).limit(page.page_size))).all()
    return paged([dump(r, "object_key") for r in rows], total or 0, page)


async def _queue(p: Any, doc: Document) -> None:
    async with tenant_session(p.org_id) as db:
        await enqueue(db, p.org_id, "document.ingest", {"document_id": doc.id}, user_id=p.user_id)


@router.post("/knowledge-bases/{kid}/documents", status_code=202)
async def upload(kid: str, p: CurrentUser, file: UploadFile = File()) -> Any:
    limit = get_settings().max_upload_mb * 1_048_576
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise ValidationFailed(f"The file exceeds {get_settings().max_upload_mb} MB")
    name = (file.filename or "document").replace("\\", "/").rsplit("/", 1)[-1][:180]
    doc = await ingestion.register_upload(p, kid, name, data)
    await _queue(p, doc)
    return ok(dump(doc, "object_key"))


@router.post("/knowledge-bases/{kid}/web", status_code=202)
async def web(kid: str, body: WebBody, p: CurrentUser) -> Any:
    doc = await ingestion.fetch_web(p, kid, str(body.url))
    await _queue(p, doc)
    return ok(dump(doc, "object_key"))


async def _doc(db: Any, p: Any, did: str) -> Document:
    row = await db.scalar(select(Document).where(Document.organization_id == p.org_id, Document.id == did))
    if not row:
        raise NotFound("Document not found")
    return row


@router.get("/documents/{did}/chunks")
async def chunks(did: str, p: CurrentUser, db: Db) -> Any:
    p.require("knowledge.read")
    doc = await _doc(db, p, did)
    rows = (await db.scalars(select(DocumentChunk).where(DocumentChunk.document_id == did).order_by(DocumentChunk.ordinal).limit(500))).all()
    return ok({"document": dump(doc, "object_key"), "chunks": [dump(c, "tsv") for c in rows]})


@router.post("/documents/{did}/reingest", status_code=202)
async def reingest(did: str, p: CurrentUser, db: Db) -> Any:
    p.require("knowledge.write")
    doc = await _doc(db, p, did)
    doc.status = "queued"
    await enqueue(db, p.org_id, "document.ingest", {"document_id": did}, user_id=p.user_id)
    return ok(dump(doc, "object_key"))


@router.delete("/documents/{did}")
async def delete_document(did: str, p: CurrentUser) -> Any:
    await ingestion.delete_document(p, did)
    return ok({"deleted": True})


@router.post("/retrieval/search", tags=["Retrieval"])
async def search(body: SearchBody, p: CurrentUser) -> Any:
    return ok((await service.retrieve(p, body.query, body.knowledge_bases or None, overrides=body.overrides, filters=body.filters)).to_dict())


@router.post("/retrieval/answer", tags=["Retrieval"])
async def answer(body: AnswerBody, p: CurrentUser) -> Any:
    return ok(await service.answer(p, body.query, body.knowledge_bases or None, model=body.model, overrides=body.overrides))


@router.get("/retrieval/options", tags=["Retrieval"])
async def options(p: CurrentUser) -> Any:
    import importlib.util

    from app.retrieval.rerank import _BUILTIN

    return ok({"defaults": service.DEFAULT_PIPELINE, "chunk_strategies": ["structure", "sentence", "fixed"],
               "modes": ["hybrid", "keyword", "semantic"],
               "rerankers": [{"name": n, "available": n != "cross_encoder" or importlib.util.find_spec("sentence_transformers") is not None}
                             for n in _BUILTIN]})

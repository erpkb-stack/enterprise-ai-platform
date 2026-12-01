from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.deps import CurrentUser, Db, dump
from app.core.responses import Page, ok, page_params, paged
from app.database.models import MemoryRecord
from app.memory import service

router = APIRouter(prefix="/memory", tags=["Memory"])


class MemoryBody(BaseModel):
    type: str
    content: str = Field(min_length=1, max_length=8000)
    agent_id: str | None = None
    conversation_id: str | None = None
    importance: float = Field(0.5, ge=0, le=1)
    ttl_seconds: int | None = Field(None, ge=60)
    access_permission: str | None = None


class Revise(BaseModel):
    content: str = Field(min_length=1, max_length=8000)


class SearchBody(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    types: list[str] | None = None
    agent_id: str | None = None
    conversation_id: str | None = None
    limit: int = Field(8, ge=1, le=50)


@router.get("")
async def list_memory(p: CurrentUser, page: Page = Depends(page_params), type: str = "") -> Any:
    rows, total = await service.list_records(p, type or None, page.offset, page.page_size)
    return paged([dump(r, "vector", has_vector=r.vector is not None) for r in rows], total, page)


@router.get("/counts")
async def counts(p: CurrentUser, db: Db) -> Any:
    p.require("memory.read")
    rows = (await db.execute(select(MemoryRecord.type, func.count()).where(service._visible(p)).group_by(MemoryRecord.type))).all()
    return ok({t: dict(rows).get(t, 0) for t in service.TYPES})


@router.post("", status_code=201)
async def create(body: MemoryBody, p: CurrentUser) -> Any:
    d = body.model_dump()
    return ok(dump(await service.create(p, d.pop("type"), d.pop("content"), **d), "vector"))


@router.post("/search")
async def search(body: SearchBody, p: CurrentUser) -> Any:
    d = body.model_dump()
    return ok(await service.search(p, d.pop("query"), **d))


@router.get("/{mid}")
async def get(mid: str, p: CurrentUser) -> Any:
    return ok(dump(await service.get(p, mid), "vector"))


@router.put("/{mid}")
async def revise(mid: str, body: Revise, p: CurrentUser) -> Any:
    return ok(dump(await service.revise(p, mid, body.content), "vector"))


@router.get("/{mid}/history")
async def history(mid: str, p: CurrentUser) -> Any:
    return ok([dump(r, "vector") for r in await service.history(p, mid)])


@router.delete("/{mid}")
async def delete(mid: str, p: CurrentUser) -> Any:
    await service.remove(p, mid)
    return ok({"deleted": True})

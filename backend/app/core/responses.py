from typing import Any

from fastapi import Query
from pydantic import BaseModel

from app.core.logging import request_id_var


def ok(data: Any, **meta: Any) -> dict[str, Any]:
    return {"data": data, "meta": {"request_id": request_id_var.get(), **meta}}


class Page(BaseModel):
    page: int
    page_size: int

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size


def page_params(page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=200)) -> Page:
    return Page(page=page, page_size=page_size)


def paged(items: list[Any], total: int, p: Page) -> dict[str, Any]:
    return ok(items, page=p.page, page_size=p.page_size, total=total)

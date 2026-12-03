"""Follows restricted documents beyond the search box.

Whatever a run derives from a restricted document (its answer, trace, tool results, conversation) is as sensitive as the
document. Retrieval calls `mark`; every enclosing run is flagged, and the API shows flagged work only to the person it ran for.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import PermissionDenied
from app.database.models import RestrictedTrace
from app.database.session import tenant_session
from app.observability.tracing import current_trace_id

_TABLES = {"agent_executions", "workflow_executions", "evaluation_runs", "conversations"}
NOTICE = "Withheld: this used a restricted document"


@dataclass
class _Scope:
    frames: tuple[tuple[str, str], ...]
    parent: _Scope | None
    tainted: bool = False


_scope: ContextVar[_Scope | None] = ContextVar("restricted_scope", default=None)


@contextmanager
def frame(*rows: tuple[str, str | None], tainted: bool = False) -> Iterator[None]:
    """Work recorded in these rows. It starts tainted if what it continues (or what started it) already was."""
    parent = _scope.get()
    token = _scope.set(_Scope(tuple((t, i) for t, i in rows if i and t in _TABLES), parent, tainted or bool(parent and parent.tainted)))
    try:
        yield
    finally:
        _scope.reset(token)


def active() -> bool:
    s = _scope.get()
    return bool(s and s.tainted)


async def mark(org_id: str, user_id: str | None) -> None:
    rows: list[tuple[str, str]] = []
    s = _scope.get()
    while s:
        s.tainted = True
        rows += s.frames
        s = s.parent
    trace = current_trace_id()
    async with tenant_session(org_id) as db:
        for table, row_id in rows:
            await db.execute(text(f"UPDATE {table} SET restricted = true WHERE id = CAST(:i AS uuid) AND NOT restricted"), {"i": row_id})
        if trace:
            await db.execute(insert(RestrictedTrace).values(organization_id=org_id, trace_id=trace, user_id=user_id)
                             .on_conflict_do_nothing(index_elements=["organization_id", "trace_id"]))


async def carry(org_id: str, user_id: str) -> None:
    """Flag work that was tainted from the start: a resumed run, or one working from a tainted predecessor."""
    if active():
        await mark(org_id, user_id)


async def inherit(org_id: str, user_id: str) -> None:
    """Something tainted was handed to the current work. Outside any run this is just a person looking at their own result."""
    if _scope.get():
        await mark(org_id, user_id)


def refuse_sharing() -> None:
    if active():
        raise PermissionDenied("This answer used a restricted document, so it cannot be published to everyone")


def hidden(row: Any, p: Any, owner: str = "user_id") -> bool:
    return bool(row.restricted) and getattr(row, owner) != p.user_id


async def hidden_traces(db: AsyncSession, p: Any, trace_ids: list[str | None]) -> set[str]:
    ids = [t for t in trace_ids if t]
    if not ids:
        return set()
    return {t for t, u in (await db.execute(select(RestrictedTrace.trace_id, RestrictedTrace.user_id)
                                            .where(RestrictedTrace.trace_id.in_(ids)))).all() if u != p.user_id}


def withhold(d: dict[str, Any], **blank: Any) -> dict[str, Any]:
    return {**d, **{k: v for k, v in blank.items() if k in d}, "withheld": True}


def execution(row: Any, d: dict[str, Any], p: Any) -> dict[str, Any]:
    """An agent execution as this person may see it."""
    if not hidden(row, p):
        return d
    return withhold(d, input=NOTICE, output=None, citations=[], artifacts=[], routing={}, error=None, tool_executions=[], approvals=[],
                    feedback=[])

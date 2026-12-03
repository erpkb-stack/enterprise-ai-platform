"""Two engines: `app` is subject to RLS, `system` is the owner role for cross-tenant platform paths."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session, with_loader_criteria

from app.core.config import get_settings
from app.core.errors import PermissionDenied
from app.database.models import OrgMixin

_engines: dict[str, AsyncEngine] = {}


def _engine(kind: str) -> AsyncEngine:
    if kind not in _engines:
        s = get_settings()
        url = s.database_url if kind == "app" else s.system_database_url
        _engines[kind] = create_async_engine(url, pool_size=15 if kind == "app" else 6, max_overflow=15,
                                             pool_pre_ping=True)
    return _engines[kind]


async def dispose_engines() -> None:
    for engine in list(_engines.values()):
        await engine.dispose()
    _engines.clear()


@event.listens_for(Session, "do_orm_execute")
def _scope_to_tenant(state: Any) -> None:
    """Application-layer isolation: every ORM statement in a tenant session gains an organization filter.

    RLS enforces the same rule below this, independently, so either layer alone is sufficient.
    """
    org = state.session.info.get("org_id")
    if org and (state.is_select or state.is_update or state.is_delete) and not state.is_column_load:
        state.statement = state.statement.options(
            with_loader_criteria(OrgMixin, lambda cls: cls.organization_id == org, include_aliases=True))


@event.listens_for(Session, "before_flush")
def _reject_foreign_rows(session: Any, *_: Any) -> None:
    org = session.info.get("org_id")
    if org and any(isinstance(o, OrgMixin) and o.organization_id != org for o in [*session.new, *session.dirty, *session.deleted]):
        raise PermissionDenied("Cross-tenant write refused")


@asynccontextmanager
async def tenant_session(org_id: str, user_id: str | None = None) -> AsyncIterator[AsyncSession]:
    """A transaction bound to one organization. RLS rejects every row of any other tenant.

    With a user, RLS also hides documents that user may not read. Without one, the caller is a platform path and must check
    permissions itself."""
    maker = async_sessionmaker(_engine("app"), expire_on_commit=False)
    async with maker() as session, session.begin():
        session.info["org_id"] = str(org_id)
        # One round trip for both, because it is paid by every transaction.
        await session.execute(text("SELECT set_config('app.org_id', :o, true), set_config('app.user_id', :u, true)"),
                              {"o": str(org_id), "u": str(user_id or "")})
        yield session


@asynccontextmanager
async def system_session() -> AsyncIterator[AsyncSession]:
    """Bypasses RLS. Only for sign-in, job claiming, seeding and platform metrics."""
    maker = async_sessionmaker(_engine("system"), expire_on_commit=False)
    async with maker() as session, session.begin():
        yield session

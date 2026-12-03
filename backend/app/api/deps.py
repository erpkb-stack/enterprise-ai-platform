from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import Depends, Header, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.context import agent_id_var, user_id_var
from app.core.errors import Unauthenticated
from app.core.logging import org_id_var
from app.database.session import tenant_session
from app.security import auth, ratelimit
from app.security.principal import Principal


async def get_principal(request: Request, authorization: Annotated[str | None, Header()] = None,
                        x_api_key: Annotated[str | None, Header()] = None) -> Principal:
    if x_api_key:
        p = await auth.authenticate_api_key(x_api_key)
    elif authorization and authorization.startswith("Bearer "):
        p, request.state.session_family = await auth.authenticate_bearer(authorization[7:])
    else:
        raise Unauthenticated("Sign in to continue")
    org_id_var.set(p.org_id)
    user_id_var.set(p.user_id)
    agent_id_var.set(None)
    await ratelimit.check(f"user:{p.user_id}", get_settings().rate_limit_per_minute)
    return p


CurrentUser = Annotated[Principal, Depends(get_principal)]


async def get_db(p: CurrentUser) -> AsyncIterator[AsyncSession]:
    async with tenant_session(p.org_id, p.user_id) as db:  # the user decides which documents exist
        yield db


# scope="function" commits before the response is sent, so a client never reads its own write too early.
Db = Annotated[AsyncSession, Depends(get_db, scope="function")]


def dump(row: Any, *exclude: str, **extra: Any) -> dict[str, Any]:
    return {c.name: getattr(row, c.name) for c in row.__table__.columns
            if c.name not in {"organization_id", *exclude}} | extra

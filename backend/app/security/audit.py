"""Append-only, hash-chained audit log. Each event commits to its predecessor, so edits and gaps are detectable."""

import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import sha256
from app.core.logging import request_id_var, scrub
from app.database.models import AuditEvent
from app.security.principal import Principal

GENESIS = "0" * 64


def _digest(prev: str, seq: int, at: datetime, actor: str, action: str, rtype: str, rid: str | None, outcome: str,
            details: dict[str, Any]) -> str:
    body = json.dumps([prev, seq, at.isoformat(), actor, action, rtype, rid, outcome, details], sort_keys=True, default=str)
    return sha256(body)


async def audit(db: AsyncSession, principal: Principal, action: str, resource_type: str = "", resource_id: str | None = None,
                outcome: str = "success", **details: Any) -> None:
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 7))"), {"k": principal.org_id})
    last = (await db.execute(
        select(AuditEvent.seq, AuditEvent.hash).where(AuditEvent.organization_id == principal.org_id)
        .order_by(AuditEvent.seq.desc()).limit(1))).first()
    seq, prev = (last.seq + 1, last.hash) if last else (1, GENESIS)
    now = datetime.now(UTC)
    clean = json.loads(scrub(json.dumps(details, default=str)))
    db.add(AuditEvent(
        organization_id=principal.org_id, seq=seq, actor_id=principal.user_id, actor_email=principal.email, action=action,
        resource_type=resource_type, resource_id=resource_id, outcome=outcome, details=clean, occurred_at=now,
        request_id=request_id_var.get() or None, prev_hash=prev,
        hash=_digest(prev, seq, now, principal.email, action, resource_type, resource_id, outcome, clean)))
    await db.flush()


async def verify_chain(db: AsyncSession, org_id: str) -> dict[str, Any]:
    prev, expected, count = GENESIS, 1, 0
    for e in (await db.scalars(select(AuditEvent).where(AuditEvent.organization_id == org_id).order_by(AuditEvent.seq))).all():
        good = _digest(prev, e.seq, e.occurred_at.astimezone(UTC), e.actor_email, e.action, e.resource_type, e.resource_id,
                       e.outcome, e.details)
        if e.seq != expected or e.prev_hash != prev or e.hash != good:
            return {"intact": False, "checked": count, "broken_at": e.seq}
        prev, expected, count = e.hash, expected + 1, count + 1
    return {"intact": True, "checked": count, "broken_at": None}

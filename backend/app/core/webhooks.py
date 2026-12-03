from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any

import httpx
from sqlalchemy import select

from app.core.crypto import decrypt_text
from app.core.egress import assert_egress_allowed
from app.core.errors import ProviderError
from app.core.logging import get_logger
from app.database.models import Webhook, WebhookDelivery
from app.database.session import tenant_session
from app.workers.queue import enqueue

log = get_logger(__name__)
EVENTS = ["agent.execution.completed", "agent.execution.failed", "workflow.completed", "workflow.failed", "approval.requested",
          "evaluation.completed", "document.ready", "budget.warning", "budget.exceeded"]


async def publish_event(org_id: str, event: str, payload: dict[str, Any]) -> None:
    """Outbox: the delivery row and its job commit together, so an accepted event is never lost."""
    try:
        async with tenant_session(org_id) as db:
            hooks = (await db.scalars(select(Webhook).where(Webhook.organization_id == org_id, Webhook.enabled))).all()
            for h in hooks:
                if event in h.events or "*" in h.events:
                    d = WebhookDelivery(organization_id=org_id, webhook_id=h.id, event=event, payload=payload)
                    db.add(d)
                    await db.flush()
                    await enqueue(db, org_id, "webhook.deliver", {"delivery_id": d.id}, max_attempts=6)
    except Exception:
        log.exception("webhook enqueue failed")


async def deliver(org_id: str, delivery_id: str) -> None:
    async with tenant_session(org_id) as db:
        d = await db.get(WebhookDelivery, delivery_id)
        hook = await db.get(Webhook, d.webhook_id)
        d.attempts += 1
        body = json.dumps({"id": d.id, "event": d.event, "data": d.payload}, default=str)
        url, secret = hook.url, decrypt_text(hook.secret_ciphertext)
    await assert_egress_allowed(url)
    ts = str(int(time.time()))
    sig = hmac.new(secret.encode(), f"{ts}.{body}".encode(), hashlib.sha256).hexdigest()
    code: int | None = None
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            code = (await client.post(url, content=body, headers={
                "Content-Type": "application/json", "X-EIAOP-Timestamp": ts, "X-EIAOP-Signature": f"v1={sig}"})).status_code
    except httpx.HTTPError:
        code = None
    ok = code is not None and code < 300
    async with tenant_session(org_id) as db:
        d = await db.get(WebhookDelivery, delivery_id)
        d.status, d.response_code = ("delivered" if ok else "failed"), code
    if not ok:
        raise ProviderError(f"Webhook returned {code}")

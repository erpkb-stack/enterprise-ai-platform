"""Email outbox. Messages are queued in the caller's transaction and sent by the worker; bodies carry links, so they are
encrypted at rest and erased once sent."""

from __future__ import annotations

import asyncio
import smtplib
import ssl
from datetime import UTC, datetime
from email.message import EmailMessage as Mime
from email.utils import formatdate, make_msgid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.crypto import decrypt_text, encrypt_text
from app.core.errors import NotFound, ProviderError, ProviderUnconfigured
from app.database.models import EmailMessage
from app.database.session import tenant_session
from app.workers.queue import enqueue


async def queue(db: AsyncSession, org_id: str, to: str, kind: str, subject: str, body: str) -> EmailMessage | None:
    """Returns None when email is not configured: nothing is pretended to be sent."""
    if not get_settings().mail_configured:
        return None
    subject = " ".join(subject.split())[:200]  # no line breaks, so no injected headers
    row = EmailMessage(organization_id=org_id, to_address=to, kind=kind, subject=subject, body_ciphertext=encrypt_text(body))
    db.add(row)
    await db.flush()
    await enqueue(db, org_id, "email.send", {"message_id": row.id}, max_attempts=5)
    return row


def _deliver(to: str, subject: str, body: str) -> None:
    s = get_settings()
    msg = Mime()
    msg["From"], msg["To"], msg["Subject"] = s.mail_from, to, subject
    msg["Date"], msg["Message-ID"] = formatdate(), make_msgid(domain=s.mail_from.rsplit("@", 1)[-1].rstrip(">"))
    msg.set_content(body)
    ctx = ssl.create_default_context()
    cls = smtplib.SMTP_SSL if s.smtp_tls == "tls" else smtplib.SMTP
    with cls(s.smtp_host, s.smtp_port, timeout=20, **({"context": ctx} if s.smtp_tls == "tls" else {})) as smtp:
        if s.smtp_tls == "starttls":
            smtp.starttls(context=ctx)
        if s.smtp_username:
            smtp.login(s.smtp_username, s.smtp_password)
        smtp.send_message(msg)


async def send(org_id: str, message_id: str, final: bool) -> None:
    async with tenant_session(org_id) as db:
        row = await db.get(EmailMessage, message_id)
        if not row:
            raise NotFound("Email not found")
        if row.status == "sent" or not row.body_ciphertext:
            return
        to, subject, body = row.to_address, row.subject, decrypt_text(row.body_ciphertext)
    if not get_settings().mail_configured:
        raise ProviderUnconfigured("Email is not configured")
    error: str | None = None
    permanent = False
    try:
        await asyncio.to_thread(_deliver, to, subject, body)
    except smtplib.SMTPRecipientsRefused:
        error, permanent = "The mail server refused this address", True
    except (smtplib.SMTPException, OSError) as exc:
        error = f"{type(exc).__name__} from the mail server"
    async with tenant_session(org_id) as db:
        row = await db.get(EmailMessage, message_id)
        if error is None:
            row.status, row.sent_at, row.error, row.body_ciphertext = "sent", datetime.now(UTC), None, None
        else:
            row.error = error
            if final or permanent:
                row.status, row.body_ciphertext = "failed", None
    if error:
        raise ProviderError(error, retryable=not permanent)

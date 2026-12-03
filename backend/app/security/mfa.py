"""Time-based one-time passwords (RFC 6238) with replay protection, lockout and single-use recovery codes."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import decrypt_text, encrypt_text, sha256
from app.core.errors import Conflict
from app.database.models import MfaRecoveryCode, Organization, Role, RolePermission, User, UserMfa, UserRole

STEP, DIGITS, ISSUER = 30, 6, "EIAOP"
MAX_FAILURES, LOCK = 5, timedelta(minutes=15)


def totp(secret: str, step: int) -> str:
    digest = hmac.new(base64.b32decode(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    at = digest[-1] & 15
    return str((struct.unpack(">I", digest[at:at + 4])[0] & 0x7FFFFFFF) % 10**DIGITS).zfill(DIGITS)


def match_step(secret: str, code: str, after: int, now: float | None = None) -> int | None:
    """The time step this code belongs to, allowing one step of clock drift, and only steps newer than the last one used."""
    current = int((now if now is not None else time.time()) // STEP)
    found = None
    for step in (current - 1, current, current + 1):
        if hmac.compare_digest(totp(secret, step), code) and step > after:
            found = step
    return found


def otpauth_uri(email: str, secret: str) -> str:
    return f"otpauth://totp/{ISSUER}:{quote(email)}?secret={secret}&issuer={ISSUER}&algorithm=SHA1&digits={DIGITS}&period={STEP}"


async def record(db: AsyncSession, user_id: str, lock: bool = False) -> UserMfa | None:
    stmt = select(UserMfa).where(UserMfa.user_id == user_id)
    return await db.scalar(stmt.with_for_update() if lock else stmt)


async def enabled(db: AsyncSession, user_id: str) -> bool:
    return bool(await db.scalar(select(UserMfa.id).where(UserMfa.user_id == user_id, UserMfa.enabled_at.is_not(None))))


async def required(db: AsyncSession, user: User) -> bool:
    """Organization policy: off, administrators (anyone who can manage users or the platform), or everyone."""
    policy = (await db.get(Organization, user.organization_id)).settings.get("require_mfa", "off")
    if policy == "everyone":
        return True
    if policy != "administrators":
        return False
    return bool(await db.scalar(select(func.count()).select_from(UserRole).join(Role, Role.id == UserRole.role_id)
                                .join(RolePermission, RolePermission.role_id == Role.id)
                                .where(UserRole.user_id == user.id,
                                       RolePermission.permission_code.in_(["users.manage", "platform.manage"]))))


async def begin(db: AsyncSession, user: User) -> dict[str, str]:
    """Issue a new secret. It does nothing until a code made from it is confirmed."""
    secret = base64.b32encode(secrets.token_bytes(20)).decode()
    row = await record(db, user.id, lock=True)
    if row and row.enabled_at:
        raise Conflict("Two-step sign-in is already on")
    if row is None:
        row = UserMfa(organization_id=user.organization_id, user_id=user.id, secret_ciphertext="")
        db.add(row)
    row.secret_ciphertext, row.last_step = encrypt_text(secret), 0
    await db.flush()
    return {"secret": secret, "uri": otpauth_uri(user.email, secret)}


async def check(db: AsyncSession, row: UserMfa, code: str, *, recovery: bool) -> bool | None:
    """True or False; None while locked. The caller must commit either way, so that failures count."""
    now = datetime.now(UTC)
    if row.locked_until and row.locked_until > now:
        return None
    code = code.strip().replace(" ", "").replace("-", "").lower()
    if code.isdigit() and len(code) == DIGITS:
        step = match_step(decrypt_text(row.secret_ciphertext), code, row.last_step)
        if step is not None:
            row.last_step, row.failures, row.locked_until = step, 0, None
            return True
    elif recovery:
        found = await db.scalar(select(MfaRecoveryCode).where(MfaRecoveryCode.user_id == row.user_id, MfaRecoveryCode.used_at.is_(None),
                                                              MfaRecoveryCode.code_hash == sha256(code)).with_for_update())
        if found:
            found.used_at, row.failures, row.locked_until = now, 0, None
            return True
    row.failures += 1
    if row.failures >= MAX_FAILURES:
        row.locked_until, row.failures = now + LOCK, 0
    return False


async def new_recovery_codes(db: AsyncSession, user: User) -> list[str]:
    await db.execute(delete(MfaRecoveryCode).where(MfaRecoveryCode.user_id == user.id))
    codes = [secrets.token_hex(8) for _ in range(10)]
    db.add_all(MfaRecoveryCode(organization_id=user.organization_id, user_id=user.id, code_hash=sha256(c)) for c in codes)
    await db.flush()
    return [f"{c[:4]}-{c[4:8]}-{c[8:12]}-{c[12:]}" for c in codes]


async def remove(db: AsyncSession, user_id: str) -> None:
    await db.execute(delete(MfaRecoveryCode).where(MfaRecoveryCode.user_id == user_id))
    await db.execute(delete(UserMfa).where(UserMfa.user_id == user_id))

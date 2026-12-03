"""Second factor at sign-in, invitations and password resets. All links and challenges are single use and stored hashed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import mail
from app.core.config import get_settings
from app.core.crypto import new_token, sha256
from app.core.errors import Conflict, NotFound, PermissionDenied, PolicyViolation, Unauthenticated, ValidationFailed
from app.database.models import AuthToken, Organization, RefreshToken, Role, RolePermission, User
from app.database.session import system_session
from app.security import auth, demo, mfa
from app.security.audit import audit
from app.security.principal import Principal

TTL = {"invite": timedelta(hours=72), "password_reset": timedelta(minutes=30), "mfa_challenge": timedelta(minutes=5),
       "mfa_enroll": timedelta(minutes=15)}
BAD_LINK = "This link is no longer valid. Ask for a new one."


async def issue_token(db: AsyncSession, org_id: str, purpose: str, *, user_id: str | None = None, email: str = "",
                      data: dict[str, Any] | None = None, created_by: str | None = None) -> tuple[str, AuthToken]:
    raw = new_token("", 32)
    row = AuthToken(organization_id=org_id, purpose=purpose, token_hash=sha256(raw), user_id=user_id, email=email, data=data or {},
                    created_by=created_by, expires_at=datetime.now(UTC) + TTL[purpose])
    db.add(row)
    await db.flush()
    return raw, row


async def open_token(db: AsyncSession, raw: str, *purposes: str) -> AuthToken | None:
    row = await db.scalar(select(AuthToken).where(AuthToken.token_hash == sha256(raw), AuthToken.purpose.in_(purposes)).with_for_update())
    return row if row and not row.used_at and row.expires_at > datetime.now(UTC) else None


async def void_tokens(db: AsyncSession, user_id: str, *purposes: str) -> None:
    await db.execute(update(AuthToken).where(AuthToken.user_id == user_id, AuthToken.purpose.in_(purposes), AuthToken.used_at.is_(None))
                     .values(used_at=datetime.now(UTC)))


async def actor(db: AsyncSession, user: User) -> Principal:
    return await auth.load_principal(db, user, "link")


# -- sign-in ---------------------------------------------------------------------------------------------------
async def finish_sign_in(db: AsyncSession, user: User) -> dict[str, Any]:
    """After the password: a session, or the challenge that still stands between the caller and one."""
    if await mfa.enabled(db, user.id):
        raw, _ = await issue_token(db, user.organization_id, "mfa_challenge", user_id=user.id)
        return {"mfa_required": True, "challenge": raw}
    if await mfa.required(db, user):
        raw, _ = await issue_token(db, user.organization_id, "mfa_enroll", user_id=user.id)
        return {"mfa_enrollment_required": True, "challenge": raw}
    user.last_login_at = datetime.now(UTC)
    return await auth.issue_session(db, user)


async def _active_user(db: AsyncSession, token: AuthToken | None) -> User:
    user = await db.get(User, token.user_id) if token and token.user_id else None
    if not user or not user.is_active:
        raise Unauthenticated("Sign in again")
    return user


async def verify_challenge(raw: str, code: str) -> dict[str, Any]:
    """Failures are recorded before the error is raised, so guessing is limited even though the request fails."""
    async with system_session() as db:
        token = await open_token(db, raw, "mfa_challenge")
        user = await _active_user(db, token)
        row = await mfa.record(db, user.id, lock=True)
        good = await mfa.check(db, row, code, recovery=True) if row and row.enabled_at else False
        if good:
            token.used_at = user.last_login_at = datetime.now(UTC)
            return await auth.issue_session(db, user, level="mfa")
        await audit(db, await actor(db, user), "mfa.failed", "user", user.id, "failure")
    raise Unauthenticated("Too many attempts. Try again in 15 minutes." if good is None else "That code is not right")


async def begin_enrollment(raw: str) -> dict[str, str]:
    async with system_session() as db:
        user = await _active_user(db, await open_token(db, raw, "mfa_enroll"))
        demo.refuse(user.email if user else None)
        return await mfa.begin(db, user)


async def confirm_enrollment(raw: str, code: str) -> dict[str, Any]:
    async with system_session() as db:
        token = await open_token(db, raw, "mfa_enroll")
        user = await _active_user(db, token)
        codes = await _enable(db, user, code)
        if codes:
            token.used_at = user.last_login_at = datetime.now(UTC)
            return {**await auth.issue_session(db, user, level="mfa"), "recovery_codes": codes}
    raise ValidationFailed("That code is not right. Check that your phone's clock is set automatically.")


async def _enable(db: AsyncSession, user: User, code: str) -> list[str] | None:
    row = await mfa.record(db, user.id, lock=True)
    if not row:
        raise Conflict("Start by scanning a new code")
    if row.enabled_at:
        raise Conflict("Two-step sign-in is already on")
    if not await mfa.check(db, row, code, recovery=False):
        return None
    row.enabled_at = datetime.now(UTC)
    await audit(db, await actor(db, user), "mfa.enabled", "user", user.id)
    return await mfa.new_recovery_codes(db, user)


async def enroll_begin_signed_in(p: Principal, password: str) -> dict[str, str]:
    async with system_session() as db:
        user = await db.get(User, p.user_id)
        if await mfa.enabled(db, user.id):
            raise Conflict("Two-step sign-in is already on")
    await _confirm_password(user, password)
    async with system_session() as db:
        return await mfa.begin(db, await db.get(User, p.user_id))


async def enroll_confirm_signed_in(p: Principal, family: str | None, code: str) -> list[str]:
    async with system_session() as db:
        user = await db.get(User, p.user_id)
        codes = await _enable(db, user, code)
        if codes:
            # This session has just proved the second factor; every other one has not.
            if family:
                await db.execute(update(RefreshToken).where(RefreshToken.family_id == family).values(auth_level="mfa"))
            await db.execute(update(RefreshToken).where(RefreshToken.user_id == user.id, RefreshToken.family_id != (family or ""),
                                                        RefreshToken.revoked_at.is_(None)).values(revoked_at=datetime.now(UTC)))
            return codes
    raise ValidationFailed("That code is not right. Check that your phone's clock is set automatically.")


async def _confirm_password(user: User, password: str) -> None:
    if not user.password_hash:
        raise Conflict("This account signs in through your identity provider, which manages two-step sign-in")
    if not await auth.verify_password(user.password_hash, password):
        raise PermissionDenied("Your password is not right")


async def prove(p: Principal, password: str, code: str) -> None:
    """Both factors again, before weakening sign-in or replacing recovery codes."""
    async with system_session() as db:
        user = await db.get(User, p.user_id)
    await _confirm_password(user, password)
    async with system_session() as db:
        row = await mfa.record(db, p.user_id, lock=True)
        if not row or not row.enabled_at:
            raise Conflict("Two-step sign-in is off")
        good = await mfa.check(db, row, code, recovery=True)
    if not good:
        raise PermissionDenied("Too many attempts. Try again in 15 minutes." if good is None else "That code is not right")


async def disable(p: Principal, password: str, code: str) -> None:
    async with system_session() as db:
        if await mfa.required(db, await db.get(User, p.user_id)):
            raise PolicyViolation("Your organization requires two-step sign-in")
    await prove(p, password, code)
    async with system_session() as db:
        await mfa.remove(db, p.user_id)
        await audit(db, p, "mfa.disabled", "user", p.user_id)


async def replace_recovery_codes(p: Principal, password: str, code: str) -> list[str]:
    await prove(p, password, code)
    async with system_session() as db:
        await audit(db, p, "mfa.recovery_codes_replaced", "user", p.user_id)
        return await mfa.new_recovery_codes(db, await db.get(User, p.user_id))


async def _outranked(db: AsyncSession, p: Principal, user_id: str) -> User:
    """Taking over a sign-in is a grant of everything it can do, so it follows the same rule as granting roles."""
    user = await db.scalar(select(User).where(User.organization_id == p.org_id, User.id == user_id))
    if not user:
        raise NotFound("User not found")
    if extra := (await actor(db, user)).permissions - p.permissions:
        raise PolicyViolation("This person holds permissions you do not", {"permissions": sorted(extra)})
    return user


async def admin_reset_mfa(p: Principal, user_id: str) -> None:
    p.require("users.manage")
    if user_id == p.user_id:
        raise Conflict("Turn off your own two-step sign-in from Security, with your password and a code")
    async with system_session() as db:
        user = await _outranked(db, p, user_id)
        await mfa.remove(db, user.id)
        await void_tokens(db, user.id, "mfa_challenge", "mfa_enroll")
        await end_sessions(db, user.id)
        await audit(db, p, "mfa.reset_by_admin", "user", user.id, email=user.email)


async def end_sessions(db: AsyncSession, user_id: str) -> None:
    await db.execute(update(RefreshToken).where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
                     .values(revoked_at=datetime.now(UTC)))


# -- password reset --------------------------------------------------------------------------------------------
def _link(path: str, raw: str) -> str:
    # A fragment is never sent to a server, so the token stays out of access logs and Referer headers.
    return f"{get_settings().public_web_url}/{path}#token={raw}"


async def _reset_link(db: AsyncSession, user: User, by: str | None) -> str:
    await void_tokens(db, user.id, "password_reset")
    raw, _ = await issue_token(db, user.organization_id, "password_reset", user_id=user.id, email=user.email, created_by=by)
    return _link("reset-password", raw)


async def _send_reset(db: AsyncSession, user: User, link: str) -> bool:
    return await mail.queue(db, user.organization_id, user.email, "password_reset", "Reset your password",
                            f"Hello {user.name},\n\nUse this link to choose a new password. It works once, for 30 minutes.\n\n{link}\n\n"
                            "If you did not ask for this, you can ignore it; your password has not changed.") is not None


async def forgot_password(email: str) -> None:
    """Says nothing about whether the address is known. Runs after the response, so its duration says nothing either."""
    if not get_settings().mail_configured:
        return
    async with system_session() as db:
        user = await db.scalar(select(User).where(User.email == email.strip().lower()))
        if user and user.is_active and user.password_hash and not demo.is_demo(user.email):
            await _send_reset(db, user, await _reset_link(db, user, None))
            await audit(db, await actor(db, user), "password_reset.requested", "user", user.id)


async def admin_reset_password(p: Principal, user_id: str) -> dict[str, Any]:
    p.require("users.manage")
    async with system_session() as db:
        user = await _outranked(db, p, user_id)
        if not user.password_hash:
            raise Conflict("This person signs in through your identity provider")
        link = await _reset_link(db, user, p.user_id)
        sent = await _send_reset(db, user, link)
        await audit(db, p, "password_reset.issued", "user", user.id, email=user.email, emailed=sent)
    # The link goes to the person, not the administrator, whenever there is a way to send it.
    return {"emailed": sent, "link": None if sent else link}


async def reset_password(raw: str, password: str) -> None:
    auth.check_password_strength(password)
    hashed = await auth.hash_password(password)
    async with system_session() as db:
        token = await open_token(db, raw, "password_reset")
        if not token:
            raise ValidationFailed(BAD_LINK)
        user = await _active_user(db, token)
        user.password_hash, user.failed_logins, user.locked_until = hashed, 0, None
        token.used_at = datetime.now(UTC)
        await void_tokens(db, user.id, "password_reset", "mfa_challenge", "mfa_enroll")
        await end_sessions(db, user.id)
        await audit(db, await actor(db, user), "password_reset.completed", "user", user.id)


# -- invitations -----------------------------------------------------------------------------------------------
async def invite(p: Principal, db: AsyncSession, email: str, name: str, role_ids: list[str]) -> dict[str, Any]:
    email = email.strip().lower()
    if await db.scalar(select(User.id).where(User.organization_id == p.org_id, User.email == email)):
        raise Conflict("This person is already a member")
    await db.execute(update(AuthToken).where(AuthToken.organization_id == p.org_id, AuthToken.purpose == "invite", AuthToken.email == email,
                                             AuthToken.used_at.is_(None)).values(used_at=datetime.now(UTC)))
    raw, row = await issue_token(db, p.org_id, "invite", email=email, data={"name": name, "role_ids": role_ids}, created_by=p.user_id)
    org = await db.get(Organization, p.org_id)
    link = _link("accept-invite", raw)
    sent = await mail.queue(db, p.org_id, email, "invite", f"{p.name or p.email} invited you to {org.name}",
                            f"Hello {name},\n\n{p.name or p.email} invited you to join {org.name} on EIAOP.\n\nAccept within 72 hours:\n{link}\n")
    await audit(db, p, "user.invite", "invitation", row.id, email=email, emailed=sent is not None)
    return {"id": row.id, "email": email, "expires_at": row.expires_at, "emailed": sent is not None, "link": None if sent else link}


async def inspect_invite(raw: str) -> dict[str, Any]:
    async with system_session() as db:
        row = await open_token(db, raw, "invite")
        if not row:
            raise ValidationFailed(BAD_LINK)
        org = await db.get(Organization, row.organization_id)
        return {"email": row.email, "name": row.data.get("name", ""), "organization": org.name}


async def accept_invite(raw: str, name: str, password: str) -> dict[str, Any]:
    auth.check_password_strength(password)
    async with system_session() as db:
        row = await open_token(db, raw, "invite")
        if not row:
            raise ValidationFailed(BAD_LINK)
        inviter = await db.get(User, row.created_by) if row.created_by else None
        if not inviter or not inviter.is_active:
            raise ValidationFailed(BAD_LINK)
        # The roles are granted now, so the person who offered them must still be allowed to.
        rights = await actor(db, inviter)
        role_ids = list((await db.scalars(select(Role.id).where(Role.organization_id == row.organization_id,
                                                                Role.id.in_(row.data["role_ids"])))).all())
        perms = set((await db.scalars(select(RolePermission.permission_code).where(RolePermission.role_id.in_(role_ids)))).all())
        if not role_ids or not rights.has("users.manage") or perms - rights.permissions:
            raise ValidationFailed(BAD_LINK)
        user = await auth.create_user(db, row.organization_id, row.email, name, password, role_ids)
        row.used_at, row.user_id = datetime.now(UTC), user.id
        await audit(db, await actor(db, user), "user.invite_accepted", "user", user.id, email=user.email)
        return await finish_sign_in(db, user)


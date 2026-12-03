import asyncio
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.crypto import new_token, sha256
from app.core.errors import Conflict, PermissionDenied, Unauthenticated, ValidationFailed
from app.database.models import (
    ApiKey,
    Organization,
    Permission,
    RefreshToken,
    Role,
    RolePermission,
    User,
    UserRole,
)
from app.database.session import system_session
from app.security.principal import PERMISSIONS, ROLE_TEMPLATES, Principal

_hasher = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)
_DUMMY = _hasher.hash("timing-equalizer")


async def hash_password(password: str) -> str:
    return await asyncio.to_thread(_hasher.hash, password)


async def verify_password(hashed: str, password: str) -> bool:
    try:
        return await asyncio.to_thread(_hasher.verify, hashed, password)
    except VerificationError:
        return False


def check_password_strength(password: str) -> None:
    classes = sum(bool(re.search(p, password)) for p in (r"[a-z]", r"[A-Z]", r"\d", r"[^\w\s]"))
    if len(password) < 12 or classes < 3:
        raise ValidationFailed("Use at least 12 characters with three of: lower case, upper case, digits, symbols")


def issue_access(user: User, family: str) -> str:
    now = datetime.now(UTC)
    return jwt.encode(
        {"sub": user.id, "org": user.organization_id, "fam": family, "iat": now, "typ": "access", "iss": "eiaop",
         "aud": "eiaop-api", "exp": now + timedelta(minutes=get_settings().access_token_minutes)},
        get_settings().jwt_secret, algorithm="HS256")


async def issue_session(db: AsyncSession, user: User, family: str | None = None, level: str = "password") -> dict[str, Any]:
    family = family or str(uuid.uuid4())
    raw = new_token("rt_", 40)
    db.add(RefreshToken(organization_id=user.organization_id, user_id=user.id, family_id=family, token_hash=sha256(raw), auth_level=level,
                        expires_at=datetime.now(UTC) + timedelta(days=get_settings().refresh_token_days)))
    return {"access_token": issue_access(user, family), "refresh_token": raw, "token_type": "bearer",
            "expires_in": get_settings().access_token_minutes * 60}


async def ensure_permissions(db: AsyncSession) -> None:
    have = set((await db.scalars(select(Permission.code))).all())
    db.add_all(Permission(code=c, description=d) for c, d in PERMISSIONS.items() if c not in have)
    await db.flush()


async def create_organization(db: AsyncSession, name: str) -> tuple[Organization, dict[str, Role]]:
    await ensure_permissions(db)
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "org"
    if await db.scalar(select(Organization.id).where(Organization.slug == slug)):
        raise Conflict("An organization with this name already exists. Ask its administrator for an invitation.")
    org = Organization(name=name, slug=slug, settings={
        "retention_days": {"trace_spans": 30, "tool_executions": 90, "sql_queries": 90, "audit_events": 2555},
        "pii_redaction": True, "require_approval_for_high_risk": True, "block_on_injection": False})
    db.add(org)
    await db.flush()
    roles: dict[str, Role] = {}
    for role_name, (desc, perms) in ROLE_TEMPLATES.items():
        role = Role(organization_id=org.id, name=role_name, description=desc, is_system=True)
        db.add(role)
        await db.flush()
        db.add_all(RolePermission(organization_id=org.id, role_id=role.id, permission_code=p) for p in sorted(perms))
        roles[role_name] = role
    return org, roles


async def create_user(db: AsyncSession, org_id: str, email: str, name: str, password: str | None, role_ids: list[str],
                      oidc_subject: str | None = None) -> User:
    email = email.strip().lower()
    if await db.scalar(select(User.id).where(User.email == email)):
        raise Conflict("This email is already registered")
    if password is not None:
        check_password_strength(password)
    user = User(organization_id=org_id, email=email, name=name, oidc_subject=oidc_subject,
                password_hash=await hash_password(password) if password else None)
    db.add(user)
    await db.flush()
    db.add_all(UserRole(organization_id=org_id, user_id=user.id, role_id=r) for r in role_ids)
    await db.flush()
    return user


async def login(email: str, password: str) -> dict[str, Any]:
    """Failures commit their counter before raising, so lockout survives the rollback."""
    error: str | None = None
    async with system_session() as db:
        user = await db.scalar(select(User).where(User.email == email.strip().lower()).with_for_update())
        now = datetime.now(UTC)
        valid = await verify_password(user.password_hash if user and user.password_hash else _DUMMY, password)
        if user and user.locked_until and user.locked_until > now:
            error = "Too many attempts. Try again in 15 minutes."
        elif not user or not valid or not user.is_active or not user.password_hash:
            error = "Email or password is incorrect"
            if user:
                user.failed_logins += 1
                if user.failed_logins >= 8:
                    user.locked_until, user.failed_logins = now + timedelta(minutes=15), 0
        else:
            from app.security.identity import finish_sign_in

            user.failed_logins, user.locked_until = 0, None
            return await finish_sign_in(db, user)
    raise Unauthenticated(error)


async def refresh(raw: str) -> dict[str, Any]:
    reuse = False
    async with system_session() as db:
        token = await db.scalar(select(RefreshToken).where(RefreshToken.token_hash == sha256(raw)).with_for_update())
        now = datetime.now(UTC)
        if not token or token.revoked_at or token.expires_at < now:
            raise Unauthenticated("Session expired. Sign in again.")
        if token.used_at:
            # Replay of a rotated token means it leaked: revoke the whole family.
            await db.execute(update(RefreshToken).where(RefreshToken.family_id == token.family_id).values(revoked_at=now))
            reuse = True
        else:
            token.used_at = now
            user = await db.get(User, token.user_id)
            if not user or not user.is_active:
                raise Unauthenticated("Account is disabled")
            from app.security import mfa

            # A policy switched on today ends sessions that never proved a second factor.
            if token.auth_level == "password" and (await mfa.enabled(db, user.id) or await mfa.required(db, user)):
                raise Unauthenticated("Your organization requires two-step sign-in. Sign in again.")
            return await issue_session(db, user, token.family_id, token.auth_level)
    assert reuse
    raise Unauthenticated("Session revoked. Sign in again.")


async def revoke_family(family: str) -> None:
    async with system_session() as db:
        await db.execute(update(RefreshToken).where(RefreshToken.family_id == family)
                         .values(revoked_at=datetime.now(UTC)))


async def load_principal(db: AsyncSession, user: User, method: str) -> Principal:
    perms = (await db.scalars(
        select(RolePermission.permission_code).join(UserRole, UserRole.role_id == RolePermission.role_id)
        .where(UserRole.user_id == user.id))).all()
    return Principal(user.id, user.organization_id, user.email, user.name, frozenset(perms), method)


async def principal_for_user(user_id: str) -> Principal:
    async with system_session() as db:
        user = await db.get(User, user_id)
        if not user or not user.is_active:
            raise PermissionDenied("The user who started this work is no longer active")
        return await load_principal(db, user, "job")


async def authenticate_bearer(raw: str) -> tuple[Principal, str]:
    try:
        claims = jwt.decode(raw, get_settings().jwt_secret, algorithms=["HS256"], audience="eiaop-api", issuer="eiaop",
                            options={"require": ["exp", "sub", "org", "typ"]})
        if claims["typ"] != "access":
            raise jwt.InvalidTokenError("wrong type")
    except jwt.PyJWTError as exc:
        raise Unauthenticated("Invalid or expired token") from exc
    async with system_session() as db:
        user = await db.get(User, claims["sub"])
        if not user or not user.is_active or user.organization_id != claims["org"]:
            raise Unauthenticated("Account is disabled")
        revoked = await db.scalar(select(func.count()).select_from(RefreshToken).where(
            RefreshToken.family_id == claims["fam"], RefreshToken.revoked_at.is_not(None)))
        if revoked:
            raise Unauthenticated("Session revoked")
        return await load_principal(db, user, "jwt"), claims["fam"]


async def authenticate_api_key(raw: str) -> Principal:
    async with system_session() as db:
        key = await db.scalar(select(ApiKey).where(ApiKey.key_hash == sha256(raw)))
        now = datetime.now(UTC)
        if not key or key.revoked_at or (key.expires_at and key.expires_at < now):
            raise Unauthenticated("Invalid API key")
        user = await db.get(User, key.user_id)
        if not user or not user.is_active:
            raise Unauthenticated("Account is disabled")
        await db.execute(text("UPDATE api_keys SET last_used_at = now() WHERE id = :i"), {"i": key.id})
        p = await load_principal(db, user, "api_key")
        # A key can only narrow its owner's rights.
        perms = p.permissions & frozenset(key.scopes) if key.scopes else p.permissions
        return Principal(p.user_id, p.org_id, p.email, p.name, perms, "api_key")

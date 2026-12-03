from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select

from app.api.deps import CurrentUser, Db, dump
from app.core.config import get_settings
from app.core.crypto import new_token, sha256
from app.core.errors import NotFound, PermissionDenied, ValidationFailed
from app.core.responses import ok
from app.database.models import ApiKey, MfaRecoveryCode, Organization, Role, User, UserRole
from app.database.session import system_session
from app.security import auth, demo, identity, mfa, oidc, ratelimit
from app.security.audit import audit
from app.security.principal import PERMISSIONS

router = APIRouter(prefix="/auth", tags=["Authentication"])


class Register(BaseModel):
    organization: str = Field(min_length=2, max_length=80)
    name: str = Field(min_length=1, max_length=80)
    email: EmailStr
    password: str = Field(max_length=200)


class Login(BaseModel):
    email: EmailStr
    password: str = Field(max_length=200)


class Refresh(BaseModel):
    refresh_token: str


class KeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    scopes: list[str] = []
    expires_days: int | None = Field(90, ge=1, le=730)


def _ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@router.post("/register", status_code=201)
async def register(body: Register, request: Request) -> Any:
    """Create a new organization with its first administrator. Joining an existing one is by invitation."""
    if not get_settings().allow_registration:
        raise PermissionDenied("Registration is closed")
    await ratelimit.check(f"register:{_ip(request)}", 20, fail_open=False)
    from app.database.provisioning import provision_organization

    async with system_session() as db:
        org, roles = await auth.create_organization(db, body.organization)
        user = await auth.create_user(db, org.id, body.email, body.name, body.password, [roles["Administrator"].id])
        await provision_organization(db, org.id)
        tokens = await auth.issue_session(db, user)
    return ok({**tokens, "organization": org.name})


@router.post("/login")
async def login(body: Login, request: Request) -> Any:
    """A session, or `mfa_required` / `mfa_enrollment_required` with a challenge to complete first."""
    await ratelimit.check(f"login:{_ip(request)}:{body.email.lower()}", 20, fail_open=False)
    return ok(await auth.login(body.email, body.password))


class Challenge(BaseModel):
    challenge: str = Field(min_length=20, max_length=200)


class ChallengeCode(Challenge):
    code: str = Field(min_length=6, max_length=40)


class Password(BaseModel):
    password: str = Field(max_length=200)


class Code(BaseModel):
    code: str = Field(min_length=6, max_length=40)


class PasswordCode(Password, Code):
    pass


class LinkToken(BaseModel):
    token: str = Field(min_length=20, max_length=200)


class ResetBody(LinkToken):
    password: str = Field(max_length=200)


class AcceptBody(ResetBody):
    name: str = Field(min_length=1, max_length=80)


class Email(BaseModel):
    email: EmailStr


@router.post("/mfa/verify")
async def mfa_verify(body: ChallengeCode, request: Request) -> Any:
    await ratelimit.check(f"mfa:{_ip(request)}", 20, fail_open=False)
    return ok(await identity.verify_challenge(body.challenge, body.code))


@router.post("/mfa/enroll/begin")
async def mfa_enroll_begin(body: Challenge, request: Request) -> Any:
    await ratelimit.check(f"mfa:{_ip(request)}", 20, fail_open=False)
    return ok(await identity.begin_enrollment(body.challenge))


@router.post("/mfa/enroll/confirm")
async def mfa_enroll_confirm(body: ChallengeCode, request: Request) -> Any:
    await ratelimit.check(f"mfa:{_ip(request)}", 20, fail_open=False)
    return ok(await identity.confirm_enrollment(body.challenge, body.code))


def _interactive(p: CurrentUser) -> None:
    demo.refuse(p.email)
    if p.auth_method != "jwt":
        raise PermissionDenied("Sign in to change security settings; an API key cannot")


@router.get("/mfa")
async def mfa_status(p: CurrentUser) -> Any:
    async with system_session() as db:
        user = await db.get(User, p.user_id)
        left = await db.scalar(select(func.count()).select_from(MfaRecoveryCode).where(
            MfaRecoveryCode.user_id == p.user_id, MfaRecoveryCode.used_at.is_(None)))
        return ok({"enabled": await mfa.enabled(db, p.user_id), "required": await mfa.required(db, user),
                   "password_account": bool(user.password_hash), "recovery_codes_left": left})


@router.post("/mfa/begin")
async def mfa_begin(body: Password, p: CurrentUser) -> Any:
    _interactive(p)
    return ok(await identity.enroll_begin_signed_in(p, body.password))


@router.post("/mfa/confirm")
async def mfa_confirm(body: Code, p: CurrentUser, request: Request) -> Any:
    _interactive(p)
    return ok({"recovery_codes": await identity.enroll_confirm_signed_in(p, getattr(request.state, "session_family", None), body.code)})


@router.post("/mfa/disable")
async def mfa_disable(body: PasswordCode, p: CurrentUser) -> Any:
    _interactive(p)
    await identity.disable(p, body.password, body.code)
    return ok({"enabled": False})


@router.post("/mfa/recovery-codes")
async def mfa_recovery(body: PasswordCode, p: CurrentUser) -> Any:
    _interactive(p)
    return ok({"recovery_codes": await identity.replace_recovery_codes(p, body.password, body.code)})


@router.post("/password/forgot", status_code=202)
async def forgot(body: Email, request: Request, later: BackgroundTasks) -> Any:
    await ratelimit.check(f"forgot:{_ip(request)}", 10, fail_open=False)
    await ratelimit.check(f"forgot:{body.email.lower()}", 3, fail_open=False)
    later.add_task(identity.forgot_password, body.email)
    return ok({"message": "If that address has an account, a reset link is on its way."})


@router.post("/password/reset")
async def reset(body: ResetBody, request: Request) -> Any:
    await ratelimit.check(f"reset:{_ip(request)}", 20, fail_open=False)
    await identity.reset_password(body.token, body.password)
    return ok({"reset": True})


@router.post("/invitations/inspect")
async def invite_inspect(body: LinkToken, request: Request) -> Any:
    await ratelimit.check(f"invite:{_ip(request)}", 30, fail_open=False)
    return ok(await identity.inspect_invite(body.token))


@router.post("/invitations/accept", status_code=201)
async def invite_accept(body: AcceptBody, request: Request) -> Any:
    await ratelimit.check(f"invite:{_ip(request)}", 30, fail_open=False)
    return ok(await identity.accept_invite(body.token, body.name, body.password))


@router.post("/refresh")
async def refresh(body: Refresh) -> Any:
    return ok(await auth.refresh(body.refresh_token))


@router.post("/logout")
async def logout(p: CurrentUser, request: Request) -> Any:
    if family := getattr(request.state, "session_family", None):
        await auth.revoke_family(family)
    return ok({"signed_out": True})


@router.get("/me")
async def me(p: CurrentUser, db: Db) -> Any:
    org = await db.get(Organization, p.org_id)
    roles = (await db.scalars(select(Role.name).join(UserRole, UserRole.role_id == Role.id).where(UserRole.user_id == p.user_id))).all()
    return ok({"id": p.user_id, "email": p.email, "name": p.name, "organization": {"id": org.id, "name": org.name}, "roles": roles,
               "permissions": sorted(p.permissions)})


@router.get("/config")
async def config() -> Any:
    s = get_settings()
    return ok({"oidc": s.oidc_configured, "registration": s.allow_registration, "email": s.mail_configured,
               "demo": {"email": s.demo_email, "password": s.demo_password} if demo.enabled() else None})


@router.get("/oidc/login")
async def oidc_login() -> Any:
    return RedirectResponse(await oidc.login_url())


@router.get("/oidc/callback")
async def oidc_callback(code: str, state: str) -> Any:
    tokens = await oidc.complete(code, state)
    # A fragment never reaches a server log or a Referer header.
    return RedirectResponse(f"{get_settings().public_web_url}/sign-in#refresh={tokens['refresh_token']}")


@router.get("/api-keys")
async def list_keys(p: CurrentUser, db: Db) -> Any:
    rows = (await db.scalars(select(ApiKey).where(ApiKey.user_id == p.user_id).order_by(ApiKey.created_at.desc()))).all()
    return ok([dump(r, "key_hash") for r in rows])


@router.post("/api-keys", status_code=201)
async def create_key(body: KeyCreate, p: CurrentUser, db: Db) -> Any:
    demo.refuse(p.email)
    if unknown := set(body.scopes) - set(PERMISSIONS):
        raise ValidationFailed("Unknown scopes", {"scopes": sorted(unknown)})
    raw = new_token("eiaop_", 32)
    row = ApiKey(organization_id=p.org_id, user_id=p.user_id, name=body.name, prefix=raw[:12], key_hash=sha256(raw),
                 scopes=body.scopes, expires_at=datetime.now(UTC) + timedelta(days=body.expires_days) if body.expires_days else None)
    db.add(row)
    await db.flush()
    await audit(db, p, "api_key.create", "api_key", row.id, name=body.name)
    return ok({**dump(row, "key_hash"), "key": raw})


@router.delete("/api-keys/{key_id}")
async def revoke_key(key_id: str, p: CurrentUser, db: Db) -> Any:
    row = await db.scalar(select(ApiKey).where(ApiKey.id == key_id, ApiKey.user_id == p.user_id))
    if not row:
        raise NotFound("API key not found")
    row.revoked_at = datetime.now(UTC)
    await audit(db, p, "api_key.revoke", "api_key", row.id)
    return ok({"revoked": True})


_ = User

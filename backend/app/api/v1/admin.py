from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, EmailStr, Field, HttpUrl
from sqlalchemy import delete, func, select

from app.api.deps import CurrentUser, Db, dump
from app.core.config import get_settings
from app.core.crypto import encrypt_text, new_token
from app.core.egress import assert_egress_allowed
from app.core.errors import Conflict, NotFound, PolicyViolation, ValidationFailed
from app.core.responses import Page, ok, page_params, paged
from app.core.webhooks import EVENTS
from app.database.models import (
    AuditEvent,
    AuthToken,
    EmailMessage,
    Job,
    Organization,
    RefreshToken,
    Role,
    RolePermission,
    Secret,
    Team,
    TeamMember,
    User,
    UserMfa,
    UserRole,
    Webhook,
    WebhookDelivery,
)
from app.database.session import system_session
from app.security import auth, identity, mfa
from app.security.audit import audit, verify_chain
from app.security.principal import PERMISSIONS
from app.security.secrets import put_secret

router = APIRouter()


class UserCreate(BaseModel):
    email: EmailStr
    name: str = Field(min_length=1, max_length=80)
    password: str = Field(max_length=200)
    role_ids: list[str] = Field(min_length=1)


class InviteBody(BaseModel):
    email: EmailStr
    name: str = Field("", max_length=80)
    role_ids: list[str] = Field(min_length=1)


class UserUpdate(BaseModel):
    name: str | None = None
    is_active: bool | None = None
    role_ids: list[str] | None = None


class RoleBody(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    description: str = ""
    permissions: list[str]


class TeamBody(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    description: str = ""
    member_ids: list[str] = []


class SettingsBody(BaseModel):
    pii_redaction: bool | None = None
    block_on_injection: bool | None = None
    require_approval_for_high_risk: bool | None = None
    require_mfa: Literal["off", "administrators", "everyone"] | None = None
    web_connector_hosts: list[str] | None = None
    retention_days: dict[str, int] | None = None


class SecretBody(BaseModel):
    name: str = Field(pattern=r"^[A-Za-z0-9_.\-]{2,60}$")
    value: str = Field(min_length=1, max_length=8000)


class WebhookBody(BaseModel):
    url: HttpUrl
    events: list[str] = Field(min_length=1)


async def _admins_left(db: Any, org: str, excluding: str) -> int:
    """Number of other active users who can still manage users."""
    return await db.scalar(
        select(func.count(func.distinct(User.id))).join(UserRole, UserRole.user_id == User.id)
        .join(RolePermission, RolePermission.role_id == UserRole.role_id)
        .where(User.organization_id == org, User.is_active, User.id != excluding, RolePermission.permission_code == "users.manage"))


async def _check_roles(p: Any, db: Any, role_ids: list[str]) -> None:
    perms = set((await db.scalars(select(RolePermission.permission_code).where(
        RolePermission.organization_id == p.org_id, RolePermission.role_id.in_(role_ids)))).all())
    found = await db.scalar(select(func.count()).select_from(Role).where(Role.organization_id == p.org_id, Role.id.in_(role_ids)))
    if found != len(set(role_ids)):
        raise NotFound("Role not found")
    if extra := perms - p.permissions:
        raise PolicyViolation("You cannot grant permissions you do not hold", {"permissions": sorted(extra)})


@router.get("/users", tags=["Users"])
async def users(p: CurrentUser, db: Db, page: Page = Depends(page_params)) -> Any:
    p.require("users.manage")
    total = await db.scalar(select(func.count()).select_from(User))
    rows = (await db.scalars(select(User).order_by(User.created_at).offset(page.offset).limit(page.page_size))).all()
    roles: dict[str, list[dict[str, str]]] = {}
    for uid, rid, name in (await db.execute(select(UserRole.user_id, Role.id, Role.name).join(Role, Role.id == UserRole.role_id))).all():
        roles.setdefault(uid, []).append({"id": rid, "name": name})
    secured = set((await db.scalars(select(UserMfa.user_id).where(UserMfa.enabled_at.is_not(None)))).all())
    return paged([dump(u, "password_hash", "oidc_subject", roles=roles.get(u.id, []), sso=bool(u.oidc_subject), mfa=u.id in secured) for u in rows],
                 total or 0, page)


@router.post("/users", tags=["Users"], status_code=201)
async def create_user(body: UserCreate, p: CurrentUser, db: Db) -> Any:
    p.require("users.manage")
    await _check_roles(p, db, body.role_ids)
    # Email uniqueness spans tenants, which RLS hides, so creation runs on the system session.
    async with system_session() as sdb:
        user = await auth.create_user(sdb, p.org_id, body.email, body.name, body.password, body.role_ids)
    await audit(db, p, "user.create", "user", user.id, email=user.email)
    return ok(dump(user, "password_hash", "oidc_subject"))


@router.patch("/users/{user_id}", tags=["Users"])
async def update_user(user_id: str, body: UserUpdate, p: CurrentUser, db: Db) -> Any:
    p.require("users.manage")
    user = await db.scalar(select(User).where(User.organization_id == p.org_id, User.id == user_id))
    if not user:
        raise NotFound("User not found")
    if body.name:
        user.name = body.name
    if body.role_ids is not None:
        await _check_roles(p, db, body.role_ids)
        grants = await db.scalar(select(func.count()).select_from(RolePermission).where(
            RolePermission.role_id.in_(body.role_ids), RolePermission.permission_code == "users.manage"))
        if not grants and not await _admins_left(db, p.org_id, user_id):
            raise Conflict("At least one administrator must remain")
        await db.execute(delete(UserRole).where(UserRole.user_id == user_id))
        db.add_all(UserRole(organization_id=p.org_id, user_id=user_id, role_id=r) for r in set(body.role_ids))
    if body.is_active is not None:
        if not body.is_active:
            if user_id == p.user_id:
                raise Conflict("You cannot deactivate yourself")
            if not await _admins_left(db, p.org_id, user_id):
                raise Conflict("At least one administrator must remain")
            await db.execute(delete(RefreshToken).where(RefreshToken.user_id == user_id))
        user.is_active = body.is_active
    await audit(db, p, "user.update", "user", user_id, **body.model_dump(exclude_none=True))
    return ok(dump(user, "password_hash", "oidc_subject"))


@router.post("/users/{user_id}/reset-mfa", tags=["Users"])
async def reset_mfa(user_id: str, p: CurrentUser) -> Any:
    await identity.admin_reset_mfa(p, user_id)
    return ok({"reset": True})


@router.post("/users/{user_id}/reset-password", tags=["Users"])
async def reset_password(user_id: str, p: CurrentUser) -> Any:
    """Emails a reset link, or returns it once when email is not configured."""
    return ok(await identity.admin_reset_password(p, user_id))


@router.get("/invitations", tags=["Users"])
async def invitations(p: CurrentUser, db: Db) -> Any:
    p.require("users.manage")
    rows = (await db.scalars(select(AuthToken).where(AuthToken.purpose == "invite", AuthToken.used_at.is_(None))
                             .order_by(AuthToken.created_at.desc()).limit(200))).all()
    names = dict((await db.execute(select(Role.id, Role.name))).all())
    sent = {m.to_address: m for m in (await db.scalars(select(EmailMessage).where(EmailMessage.kind == "invite").order_by(EmailMessage.created_at))).all()}
    now = datetime.now(UTC)
    return ok([{"id": r.id, "email": r.email, "name": r.data.get("name", ""), "roles": [names[i] for i in r.data["role_ids"] if i in names],
                "created_at": r.created_at, "expires_at": r.expires_at, "expired": r.expires_at < now,
                "delivery": ({"status": m.status, "error": m.error} if (m := sent.get(r.email)) and m.created_at >= r.created_at else None)}
               for r in rows])


@router.post("/invitations", tags=["Users"], status_code=201)
async def invite(body: InviteBody, p: CurrentUser, db: Db) -> Any:
    """Emails the invitation, or returns its link once when email is not configured. Inviting again replaces the earlier link."""
    p.require("users.manage")
    await _check_roles(p, db, body.role_ids)
    return ok(await identity.invite(p, db, body.email, body.name, body.role_ids))


@router.delete("/invitations/{invite_id}", tags=["Users"])
async def revoke_invite(invite_id: str, p: CurrentUser, db: Db) -> Any:
    p.require("users.manage")
    row = await db.scalar(select(AuthToken).where(AuthToken.organization_id == p.org_id, AuthToken.id == invite_id,
                                                  AuthToken.purpose == "invite", AuthToken.used_at.is_(None)))
    if not row:
        raise NotFound("Invitation not found")
    row.used_at = datetime.now(UTC)
    await audit(db, p, "user.invite_revoked", "invitation", invite_id, email=row.email)
    return ok({"revoked": True})


@router.get("/permissions", tags=["Users"])
async def permissions(p: CurrentUser) -> Any:
    return ok([{"code": c, "description": d} for c, d in PERMISSIONS.items()])


@router.get("/roles", tags=["Users"])
async def roles(p: CurrentUser, db: Db) -> Any:
    p.require("users.manage")
    rows = (await db.scalars(select(Role).order_by(Role.created_at))).all()
    perms: dict[str, list[str]] = {}
    for rid, code in (await db.execute(select(RolePermission.role_id, RolePermission.permission_code))).all():
        perms.setdefault(rid, []).append(code)
    counts = dict((await db.execute(select(UserRole.role_id, func.count()).group_by(UserRole.role_id))).all())
    return ok([dump(r, permissions=sorted(perms.get(r.id, [])), users=counts.get(r.id, 0)) for r in rows])


@router.post("/roles", tags=["Users"], status_code=201)
async def create_role(body: RoleBody, p: CurrentUser, db: Db) -> Any:
    p.require("users.manage")
    if unknown := set(body.permissions) - set(PERMISSIONS):
        raise ValidationFailed("Unknown permissions", {"permissions": sorted(unknown)})
    if extra := set(body.permissions) - p.permissions:
        raise PolicyViolation("You cannot grant permissions you do not hold", {"permissions": sorted(extra)})
    if await db.scalar(select(Role.id).where(Role.organization_id == p.org_id, Role.name == body.name)):
        raise Conflict("A role with this name exists")
    role = Role(organization_id=p.org_id, name=body.name, description=body.description)
    db.add(role)
    await db.flush()
    db.add_all(RolePermission(organization_id=p.org_id, role_id=role.id, permission_code=c) for c in set(body.permissions))
    await audit(db, p, "role.create", "role", role.id, name=body.name, permissions=body.permissions)
    return ok(dump(role, permissions=sorted(set(body.permissions))))


@router.delete("/roles/{role_id}", tags=["Users"])
async def delete_role(role_id: str, p: CurrentUser, db: Db) -> Any:
    p.require("users.manage")
    role = await db.scalar(select(Role).where(Role.organization_id == p.org_id, Role.id == role_id))
    if not role:
        raise NotFound("Role not found")
    if role.is_system:
        raise Conflict("Built-in roles cannot be deleted")
    if await db.scalar(select(func.count()).select_from(UserRole).where(UserRole.role_id == role_id)):
        raise Conflict("Reassign the users holding this role first")
    await db.delete(role)
    await audit(db, p, "role.delete", "role", role_id, name=role.name)
    return ok({"deleted": True})


@router.get("/teams", tags=["Users"])
async def teams(p: CurrentUser, db: Db) -> Any:
    rows = (await db.scalars(select(Team).order_by(Team.name))).all()
    members: dict[str, list[dict[str, str]]] = {}
    for tid, uid, name in (await db.execute(select(TeamMember.team_id, User.id, User.name).join(User, User.id == TeamMember.user_id))).all():
        members.setdefault(tid, []).append({"id": uid, "name": name})
    return ok([dump(t, members=members.get(t.id, [])) for t in rows])


@router.post("/teams", tags=["Users"], status_code=201)
async def create_team(body: TeamBody, p: CurrentUser, db: Db) -> Any:
    p.require("users.manage")
    if await db.scalar(select(Team.id).where(Team.organization_id == p.org_id, Team.name == body.name)):
        raise Conflict("A team with this name exists")
    visible = set((await db.scalars(select(User.id).where(User.organization_id == p.org_id, User.id.in_(body.member_ids)))).all())
    if set(body.member_ids) - visible:
        raise NotFound("User not found")
    team = Team(organization_id=p.org_id, name=body.name, description=body.description)
    db.add(team)
    await db.flush()
    db.add_all(TeamMember(organization_id=p.org_id, team_id=team.id, user_id=u) for u in visible)
    await audit(db, p, "team.create", "team", team.id, name=body.name)
    return ok(dump(team))


@router.delete("/teams/{team_id}", tags=["Users"])
async def delete_team(team_id: str, p: CurrentUser, db: Db) -> Any:
    p.require("users.manage")
    team = await db.scalar(select(Team).where(Team.organization_id == p.org_id, Team.id == team_id))
    if not team:
        raise NotFound("Team not found")
    await db.delete(team)
    await audit(db, p, "team.delete", "team", team_id)
    return ok({"deleted": True})


@router.get("/settings", tags=["Platform"])
async def get_platform_settings(p: CurrentUser, db: Db) -> Any:
    org = await db.get(Organization, p.org_id)
    s = get_settings()
    return ok({"organization": {"id": org.id, "name": org.name, "slug": org.slug}, "settings": org.settings,
               "integrations": {
                   "oidc": {"configured": s.oidc_configured, "how": "Set OIDC_ISSUER, OIDC_CLIENT_ID, OIDC_REDIRECT_URI"},
                   "object_storage": {"configured": s.s3_configured, "active": "S3" if s.s3_configured else "Encrypted local disk",
                                      "how": "Set S3_BUCKET, S3_ACCESS_KEY, S3_SECRET_KEY"},
                   "email": {"configured": s.mail_configured, "active": s.smtp_host if s.mail_configured else None,
                             "how": "Set SMTP_HOST and MAIL_FROM. Until then invitations and resets give you a link to pass on."},
                   "otlp": {"configured": bool(s.otel_exporter_otlp_endpoint), "how": "Set OTEL_EXPORTER_OTLP_ENDPOINT"}},
               "webhook_events": EVENTS})


@router.patch("/settings", tags=["Platform"])
async def update_settings(body: SettingsBody, p: CurrentUser, db: Db) -> Any:
    p.require("platform.manage")
    org = await db.get(Organization, p.org_id)
    change = body.model_dump(exclude_none=True)
    if "retention_days" in change:
        bad = {k: v for k, v in change["retention_days"].items()
               if k not in ("trace_spans", "tool_executions", "sql_queries", "audit_events") or not 1 <= v <= 3650}
        if bad:
            raise ValidationFailed("Retention must be 1-3650 days for a known record type", bad)
    if change.get("require_mfa", "off") != "off":
        # Whoever switches this on must be able to sign in again afterwards.
        me = await db.get(User, p.user_id)
        if me.password_hash and not await mfa.enabled(db, p.user_id):
            raise Conflict("Turn on two-step sign-in for your own account first")
    org.settings = {**org.settings, **change}
    await audit(db, p, "settings.update", "organization", org.id, **change)
    return ok(org.settings)


@router.get("/secrets", tags=["Platform"])
async def secrets(p: CurrentUser, db: Db) -> Any:
    p.require("platform.manage")
    return ok([{"id": s.id, "name": s.name, "created_at": s.created_at}
               for s in (await db.scalars(select(Secret).order_by(Secret.name))).all()])


@router.put("/secrets", tags=["Platform"])
async def set_secret(body: SecretBody, p: CurrentUser, db: Db) -> Any:
    """Write-only: values can be replaced but never read back through the API."""
    p.require("platform.manage")
    await put_secret(db, p.org_id, body.name, body.value)
    await audit(db, p, "secret.set", "secret", None, name=body.name)
    return ok({"name": body.name})


@router.delete("/secrets/{name}", tags=["Platform"])
async def remove_secret(name: str, p: CurrentUser, db: Db) -> Any:
    p.require("platform.manage")
    await db.execute(delete(Secret).where(Secret.organization_id == p.org_id, Secret.name == name))
    await audit(db, p, "secret.delete", "secret", None, name=name)
    return ok({"deleted": True})


@router.get("/webhooks", tags=["Platform"])
async def webhooks(p: CurrentUser, db: Db) -> Any:
    p.require("platform.manage")
    out = []
    for w in (await db.scalars(select(Webhook).order_by(Webhook.created_at))).all():
        last = (await db.scalars(select(WebhookDelivery).where(WebhookDelivery.webhook_id == w.id)
                                 .order_by(WebhookDelivery.created_at.desc()).limit(5))).all()
        out.append(dump(w, "secret_ciphertext", deliveries=[dump(d, "payload") for d in last]))
    return ok(out)


@router.post("/webhooks", tags=["Platform"], status_code=201)
async def create_webhook(body: WebhookBody, p: CurrentUser, db: Db) -> Any:
    p.require("platform.manage")
    if unknown := set(body.events) - set(EVENTS) - {"*"}:
        raise ValidationFailed("Unknown events", {"events": sorted(unknown)})
    await assert_egress_allowed(str(body.url))
    secret = new_token("whsec_", 24)
    row = Webhook(organization_id=p.org_id, url=str(body.url), events=body.events, secret_ciphertext=encrypt_text(secret))
    db.add(row)
    await db.flush()
    await audit(db, p, "webhook.create", "webhook", row.id, url=str(body.url))
    return ok({**dump(row, "secret_ciphertext"), "signing_secret": secret})


@router.delete("/webhooks/{webhook_id}", tags=["Platform"])
async def delete_webhook(webhook_id: str, p: CurrentUser, db: Db) -> Any:
    p.require("platform.manage")
    await db.execute(delete(Webhook).where(Webhook.organization_id == p.org_id, Webhook.id == webhook_id))
    await audit(db, p, "webhook.delete", "webhook", webhook_id)
    return ok({"deleted": True})


@router.get("/audit", tags=["Observability"])
async def audit_log(p: CurrentUser, db: Db, page: Page = Depends(page_params), action: str = "") -> Any:
    p.require("audit.read")
    base = select(AuditEvent).where(AuditEvent.action.like(f"{action}%")) if action else select(AuditEvent)
    total = await db.scalar(select(func.count()).select_from(base.subquery()))
    rows = (await db.scalars(base.order_by(AuditEvent.seq.desc()).offset(page.offset).limit(page.page_size))).all()
    return paged([dump(r) for r in rows], total or 0, page)


@router.get("/audit/verify", tags=["Observability"])
async def audit_verify(p: CurrentUser, db: Db) -> Any:
    p.require("audit.read")
    return ok(await verify_chain(db, p.org_id))


@router.get("/jobs/{job_id}", tags=["Platform"])
async def job(job_id: str, p: CurrentUser, db: Db) -> Any:
    row = await db.scalar(select(Job).where(Job.organization_id == p.org_id, Job.id == job_id))
    if not row:
        raise NotFound("Job not found")
    return ok(dump(row, "payload"))

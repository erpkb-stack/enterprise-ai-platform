"""OpenID Connect authorization-code flow with PKCE, for any discovery-compliant identity provider."""

import base64
import hashlib
import json
import secrets
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt
from sqlalchemy import select

from app.core.config import get_settings
from app.core.errors import PermissionDenied, ProviderUnconfigured, Unauthenticated
from app.core.redis import get_redis
from app.database.models import Organization, Role, User
from app.database.session import system_session
from app.security.auth import create_user, issue_session


async def _discover(client: httpx.AsyncClient) -> dict[str, Any]:
    s = get_settings()
    if not s.oidc_configured:
        raise ProviderUnconfigured("Single sign-on is not configured. Set OIDC_ISSUER, OIDC_CLIENT_ID and OIDC_REDIRECT_URI.")
    resp = await client.get(s.oidc_issuer.rstrip("/") + "/.well-known/openid-configuration")
    resp.raise_for_status()
    return resp.json()


async def login_url() -> str:
    s = get_settings()
    async with httpx.AsyncClient(timeout=10) as client:
        meta = await _discover(client)
    state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    await get_redis().setex(f"oidc:{state}", 600, json.dumps({"nonce": nonce, "verifier": verifier}))
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return meta["authorization_endpoint"] + "?" + urlencode({
        "client_id": s.oidc_client_id, "redirect_uri": s.oidc_redirect_uri, "response_type": "code",
        "scope": "openid email profile", "state": state, "nonce": nonce, "code_challenge": challenge,
        "code_challenge_method": "S256"})


async def complete(code: str, state: str) -> dict[str, Any]:
    s = get_settings()
    raw = await get_redis().getdel(f"oidc:{state}")
    if not raw:
        raise Unauthenticated("Sign-in attempt expired")
    saved = json.loads(raw)
    async with httpx.AsyncClient(timeout=10) as client:
        meta = await _discover(client)
        data = {"grant_type": "authorization_code", "code": code, "redirect_uri": s.oidc_redirect_uri,
                "client_id": s.oidc_client_id, "code_verifier": saved["verifier"]}
        if s.oidc_client_secret:
            data["client_secret"] = s.oidc_client_secret
        tokens = await client.post(meta["token_endpoint"], data=data)
        if tokens.status_code != 200:
            raise Unauthenticated("The identity provider rejected the sign-in")
        jwks = (await client.get(meta["jwks_uri"])).json()
    id_token = tokens.json()["id_token"]
    header = jwt.get_unverified_header(id_token)
    jwk = next((k for k in jwks["keys"] if k.get("kid") == header.get("kid")), None)
    if jwk is None:
        raise Unauthenticated("Unknown signing key")
    try:
        claims = jwt.decode(id_token, jwt.PyJWK(jwk).key, algorithms=["RS256", "ES256"], audience=s.oidc_client_id,
                            issuer=meta["issuer"])
    except jwt.PyJWTError as exc:
        raise Unauthenticated("Invalid identity token") from exc
    if not secrets.compare_digest(claims.get("nonce", ""), saved["nonce"]):
        raise Unauthenticated("Nonce mismatch")
    if not claims.get("email") or claims.get("email_verified") is False:
        raise Unauthenticated("A verified email is required")
    async with system_session() as db:
        subject = f"{meta['issuer']}|{claims['sub']}"
        user = await db.scalar(select(User).where(User.oidc_subject == subject))
        if user is None:
            org = await db.scalar(select(Organization).where(Organization.slug == s.oidc_default_org))
            if org is None:
                raise PermissionDenied("No organization is mapped for single sign-on. Set OIDC_DEFAULT_ORG.")
            existing = await db.scalar(select(User).where(User.email == claims["email"].lower()))
            if existing and existing.organization_id == org.id:
                existing.oidc_subject, user = subject, existing
            else:
                viewer = await db.scalar(select(Role.id).where(Role.organization_id == org.id, Role.name == "Viewer"))
                user = await create_user(db, org.id, claims["email"], claims.get("name") or claims["email"], None,
                                         [viewer], subject)
        if not user.is_active:
            raise Unauthenticated("Account is disabled")
        return await issue_session(db, user, level="sso")

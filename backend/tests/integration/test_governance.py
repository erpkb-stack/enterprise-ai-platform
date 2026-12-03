"""Spend budgets, sign-in security and document permissions, including the ways around them."""

from __future__ import annotations

import asyncio
import json
import re
import socket
import threading
import time
import uuid

import pytest
from sqlalchemy import select, text

from app.core.config import get_settings
from app.core.context import agent_id_var, user_id_var
from app.core.errors import BudgetExceeded
from app.database.models import BudgetReservation, EmailMessage, ModelRequest
from app.database.session import system_session, tenant_session
from app.models.base import ChatMessage, ChatRequest
from app.models.gateway import CallContext, gateway
from app.security import mfa
from tests.conftest import PASSWORD, Tenant, agent_body, drain, make_tenant, member

NEW = "Another-Passw0rd-456"


# -- budgets ---------------------------------------------------------------------------------------------------
async def priced(client) -> Tenant:
    t = await make_tenant(client)
    m = next(m for m in await t.data("GET", "/models") if m["name"] == "test-engine")
    await t.data("PATCH", f"/models/{m['id']}", json={"cost_input_per_m": 1000, "cost_output_per_m": 1000})
    return t


def chat(t: Tenant, words: str = "hello there", max_tokens: int = 100):
    return gateway.chat(CallContext(t.p.org_id, "direct"), ChatRequest([ChatMessage("user", words)], max_tokens=max_tokens), model="test-engine")


async def budget(t: Tenant, **kw):
    return await t.data("POST", "/budgets", json={"name": f"B {uuid.uuid4().hex[:6]}", "limit_usd": 1, **kw})


async def usage(t: Tenant, bid: str) -> dict:
    return next(b for b in await t.data("GET", "/budgets") if b["id"] == bid)["usage"]


async def test_simultaneous_calls_cannot_overshoot_a_limit(client) -> None:
    t = await priced(client)
    # Each call reserves about 0.13 and really costs about 0.01, so an unreserved check would let all 40 through at once.
    b = await budget(t, limit_usd=0.4)
    out = await asyncio.gather(*(chat(t) for _ in range(40)), return_exceptions=True)
    ok, refused = [r for r in out if not isinstance(r, Exception)], [r for r in out if isinstance(r, BudgetExceeded)]
    assert len(ok) + len(refused) == 40 and ok and refused
    u = await usage(t, b["id"])
    assert u["cost_usd"] <= 0.4 and u["cost_usd"] == pytest.approx(sum(r.cost_usd for r in ok))
    assert u["blocked_requests"] == len(refused) and u["requests"] == len(ok) and u["reserved_usd"] == 0


async def test_exhausted_budget_refuses_and_never_exceeds(client) -> None:
    t = await priced(client)
    b = await budget(t, limit_usd=0.3)
    done = 0
    with pytest.raises(BudgetExceeded) as err:
        for _ in range(200):
            await chat(t)
            done += 1
    assert done and (await usage(t, b["id"]))["cost_usd"] <= 0.3
    assert err.value.details["budget"] == b["name"] and "resets on" in err.value.message
    r = await t.call("POST", "/models/chat", 402, json={"model": "test-engine", "messages": [{"role": "user", "content": "hi"}]})
    assert r.json()["error"]["code"] == "budget_exceeded"


async def test_token_budget_covers_free_models_and_embeddings(client) -> None:
    t = await make_tenant(client)
    b = await budget(t, limit_usd=None, limit_tokens=3000)
    await chat(t)
    await gateway.embed(t.p.org_id, ["some words to embed"] * 3)
    used = (await usage(t, b["id"]))["tokens"]
    assert used > 0
    with pytest.raises(BudgetExceeded):
        await gateway.embed(t.p.org_id, ["x" * 12_000])
    u = await usage(t, b["id"])
    assert u["tokens"] == used and u["reserved_tokens"] == 0


async def test_unpriced_models_can_be_refused_or_allowed(client) -> None:
    t = await make_tenant(client)
    m = next(m for m in await t.data("GET", "/models") if m["name"] == "test-engine")
    await t.data("PATCH", f"/models/{m['id']}", json={"cost_input_per_m": None, "cost_output_per_m": None})
    async with tenant_session(t.p.org_id) as db:
        await db.execute(text("UPDATE models SET cost_input_per_m = NULL, cost_output_per_m = NULL WHERE name = 'test-engine'"))
    b = await budget(t, unpriced="block")
    with pytest.raises(BudgetExceeded, match="without a price"):
        await chat(t)
    await t.data("PUT", f"/budgets/{b['id']}", json={"name": b["name"], "limit_usd": 1, "unpriced": "allow"})
    await chat(t)
    assert (await usage(t, b["id"]))["unpriced_requests"] == 1


async def test_budgets_follow_the_user_team_and_agent(client) -> None:
    t = await priced(client)
    eng = await member(t, "Engineer")
    team = await t.data("POST", "/teams", json={"name": "Spenders", "member_ids": [eng.p.user_id]})
    a = await t.data("POST", "/agents", json=agent_body(f"Spend {uuid.uuid4().hex[:5]}"))
    made = {s: await budget(t, scope=s, scope_id=i, limit_usd=50) for s, i in (("user", eng.p.user_id), ("team", team["id"]), ("agent", a["id"]))}
    await eng.data("POST", "/models/chat", json={"model": "test-engine", "messages": [{"role": "user", "content": "hi"}]})
    spent = {s: (await usage(t, b["id"]))["cost_usd"] for s, b in made.items()}
    assert spent["user"] == spent["team"] > 0 and spent["agent"] == 0
    await t.data("POST", f"/agents/{a['slug']}/execute", json={"input": "go"})
    await drain()
    after = {s: (await usage(t, b["id"]))["cost_usd"] for s, b in made.items()}
    assert after["agent"] > 0 and after["user"] == spent["user"]  # the administrator ran it, not the engineer
    late = await budget(t, scope="agent", scope_id=a["id"], limit_usd=5)  # a new budget knows what was already spent
    assert (await usage(t, late["id"]))["cost_usd"] == pytest.approx(after["agent"])


async def test_spent_agent_budget_refuses_work_before_queueing_it(client) -> None:
    t = await make_tenant(client)
    a = await t.data("POST", "/agents", json=agent_body(f"Tight {uuid.uuid4().hex[:5]}"))
    b = await budget(t, scope="agent", scope_id=a["id"], limit_usd=None, limit_tokens=100_000)
    await t.data("POST", f"/agents/{a['slug']}/execute", json={"input": "go"})
    await drain()
    used = (await usage(t, b["id"]))["tokens"]
    await t.data("PUT", f"/budgets/{b['id']}", json={"name": b["name"], "scope": "agent", "scope_id": a["id"], "limit_tokens": used})
    await t.call("POST", f"/agents/{a['slug']}/execute", 402, json={"input": "go"})
    other = await t.data("POST", "/agents", json=agent_body(f"Free {uuid.uuid4().hex[:5]}"))
    await t.call("POST", f"/agents/{other['slug']}/execute", 202, json={"input": "go"})
    await drain()


async def test_warn_only_budget_alerts_once_and_never_blocks(client) -> None:
    t = await priced(client)
    await budget(t, limit_usd=0.02, mode="warn", warn_percent=50)
    for _ in range(8):
        await chat(t)
    await drain()
    names = [e["action"] for e in await t.data("GET", "/audit?action=budget.&page_size=100")]
    assert names.count("budget.exceeded") == 1 and names.count("budget.warning") <= 1
    assert (await t.data("GET", "/audit/verify"))["intact"]


async def test_a_cancelled_call_is_charged_and_holds_nothing(client, monkeypatch) -> None:
    from app.models.test_engine import TestEngineProvider

    async def slow(self, req):
        from app.models.base import Delta

        yield Delta(text="Some text that was already generated. ")
        await asyncio.sleep(30)

    t = await priced(client)
    b = await budget(t, limit_usd=5)
    monkeypatch.setattr(TestEngineProvider, "stream", slow)
    task = asyncio.create_task(chat(t))
    await asyncio.sleep(1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    u = await usage(t, b["id"])
    assert u["cost_usd"] > 0 and u["reserved_usd"] == 0
    async with tenant_session(t.p.org_id) as db:
        assert (await db.scalar(select(ModelRequest))).estimated
        assert not await db.scalar(select(BudgetReservation))


async def test_many_overlapping_budgets_never_deadlock(client) -> None:
    t = await priced(client)
    made = [await budget(t, limit_usd=1000, period=p) for p in ("day", "month", "day", "month", "day")]
    out = await asyncio.gather(*(chat(t) for _ in range(30)), *(gateway.embed(t.p.org_id, ["a b c"]) for _ in range(10)),
                               *(t.data("GET", "/budgets") for _ in range(10)), return_exceptions=True)
    assert not [o for o in out if isinstance(o, Exception)]
    assert {(await usage(t, b["id"]))["requests"] for b in made} == {40}


async def test_deleting_or_editing_a_budget_mid_call_is_safe(client, monkeypatch) -> None:
    from app.models.base import Delta
    from app.models.test_engine import TestEngineProvider

    gate = asyncio.Event()

    async def held(self, req):
        await gate.wait()
        yield Delta(text="done", input_tokens=10, output_tokens=5)

    t = await priced(client)
    a, b = await budget(t, limit_usd=5), await budget(t, limit_usd=5)
    monkeypatch.setattr(TestEngineProvider, "stream", held)
    task = asyncio.create_task(chat(t))
    await asyncio.sleep(0.5)
    await t.data("DELETE", f"/budgets/{a['id']}")
    await t.data("PUT", f"/budgets/{b['id']}", json={"name": b["name"], "limit_usd": 5, "period": "day"})
    gate.set()
    r = await task
    assert (await usage(t, b["id"]))["cost_usd"] == pytest.approx(r.cost_usd)


async def test_a_call_settles_into_the_period_current_when_it_ends(client, monkeypatch) -> None:
    """Reserved before midnight (or before an edit from monthly to daily), settled after: the cost must not vanish."""
    from datetime import timedelta

    from app.budgets import service as budgets

    t = await priced(client)
    b = await budget(t, limit_usd=5, period="day")
    real = budgets.period_start
    monkeypatch.setattr(budgets, "period_start", lambda period, now=None: real(period, now) - timedelta(days=1))
    hold = await budgets.reserve(t.p.org_id, None, None, 0.5, 100, 30)
    monkeypatch.setattr(budgets, "period_start", real)
    assert hold.items[0][2] == real("day") - timedelta(days=1)
    await usage(t, b["id"])  # today's counter exists before the call ends
    async with tenant_session(t.p.org_id) as db:
        await budgets.settle(db, hold, 0.25, 50)
    u = await usage(t, b["id"])
    assert u["cost_usd"] == pytest.approx(0.25) and u["reserved_usd"] == 0


async def test_budget_rules_and_permissions(client, other: Tenant) -> None:
    t = await make_tenant(client)
    eng = await member(t, "Engineer")
    await eng.call("POST", "/budgets", 403, json={"name": "mine", "limit_usd": 1})
    for bad in ({"name": "x1"}, {"name": "x2", "limit_usd": -1}, {"name": "x3", "limit_usd": 1, "scope": "user"},
                {"name": "x4", "limit_usd": 1, "scope_id": str(uuid.uuid4())}):
        await t.call("POST", "/budgets", 422, json=bad)
    await t.call("POST", "/budgets", 404, json={"name": "xx", "limit_usd": 1, "scope": "user", "scope_id": other.p.user_id})
    b = await budget(t)
    await other.call("PUT", f"/budgets/{b['id']}", 404, json={"name": "stolen", "limit_usd": 9})
    await other.call("DELETE", f"/budgets/{b['id']}", 404)
    await t.data("DELETE", f"/budgets/{b['id']}")
    user_id_var.set(None)
    agent_id_var.set(None)


# -- a real SMTP conversation -----------------------------------------------------------------------------------
class Mailbox:
    def __init__(self) -> None:
        self.messages: list[str] = []
        self.refuse = False
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            f = conn.makefile("rwb")

            def say(line: str, f=f) -> None:
                f.write(line.encode() + b"\r\n")
                f.flush()

            say("220 test")
            while line := f.readline():
                cmd = line.decode().strip().upper()
                if cmd.startswith("RCPT") and self.refuse:
                    say("550 no such user")
                elif cmd == "DATA":
                    say("354 go")
                    body = b""
                    while (part := f.readline()) != b".\r\n":
                        body += part
                    self.messages.append(body.decode())
                    say("250 ok")
                elif cmd == "QUIT":
                    say("221 bye")
                    break
                else:
                    say("250 ok")
            conn.close()

    def link(self, path: str) -> str:
        from email import message_from_string
        from email.policy import default

        found = re.search(rf"/{path}#token=(\S+)", message_from_string(self.messages[-1], policy=default).get_content())
        assert found, self.messages[-1]
        return found.group(1)


@pytest.fixture
def mailbox(monkeypatch):
    box = Mailbox()
    s = get_settings()
    for k, v in {"smtp_host": "127.0.0.1", "smtp_port": box.port, "smtp_tls": "none", "mail_from": "EIAOP <no-reply@example.com>"}.items():
        monkeypatch.setattr(s, k, v)
    yield box
    box.sock.close()


async def roles(t: Tenant) -> dict[str, str]:
    return {r["name"]: r["id"] for r in await t.data("GET", "/roles")}


async def post(t: Tenant, path: str, body: dict, expect: int | None = None):
    r = await t.c.post(f"/api/v1/auth{path}", json=body)
    if expect:
        assert r.status_code == expect, r.text
    return r.json().get("data") or r.json()


# -- invitations ------------------------------------------------------------------------------------------------
async def test_invitation_by_email(client, mailbox: Mailbox) -> None:
    t = await make_tenant(client)
    email = f"new-{uuid.uuid4().hex[:6]}@example.com"
    made = await t.data("POST", "/invitations", json={"email": email, "name": "New", "role_ids": [(await roles(t))["Viewer"]]})
    assert made["emailed"] and made["link"] is None  # the link goes to the person, not to the administrator
    async with system_session() as db:
        assert "token=" not in (await db.scalar(select(EmailMessage.body_ciphertext).where(EmailMessage.to_address == email)))
    await drain()
    token = mailbox.link("accept-invite")
    assert (await t.data("GET", "/invitations"))[0]["delivery"]["status"] == "sent"
    async with system_session() as db:
        assert await db.scalar(select(EmailMessage.body_ciphertext).where(EmailMessage.to_address == email)) is None
        assert not await db.scalar(text("SELECT count(*) FROM auth_tokens WHERE token_hash = :t"), {"t": token})
        assert not await db.scalar(text("SELECT count(*) FROM jobs WHERE payload::text LIKE :t"), {"t": f"%{token}%"})
    assert (await post(t, "/invitations/inspect", {"token": token}))["email"] == email
    await post(t, "/invitations/accept", {"token": token, "name": "New", "password": "short"}, 422)
    s = await post(t, "/invitations/accept", {"token": token, "name": "New", "password": NEW}, 201)
    me = (await t.c.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {s['access_token']}"})).json()["data"]
    assert me["roles"] == ["Viewer"] and me["organization"]["id"] == t.p.org_id
    await post(t, "/invitations/accept", {"token": token, "name": "Again", "password": NEW}, 422)
    assert not await t.data("GET", "/invitations")


async def test_without_email_the_link_is_shown_once_and_nothing_claims_to_be_sent(client) -> None:
    t = await make_tenant(client)
    made = await t.data("POST", "/invitations", json={"email": f"x-{uuid.uuid4().hex[:6]}@example.com", "role_ids": [(await roles(t))["Viewer"]]})
    assert not made["emailed"] and "/accept-invite#token=" in made["link"]
    listed = (await t.data("GET", "/invitations"))[0]
    assert listed["delivery"] is None and "token" not in json.dumps(listed)
    assert (await t.c.get("/api/v1/auth/config")).json()["data"]["email"] is False


async def test_undeliverable_invitation_is_reported(client, mailbox: Mailbox) -> None:
    t = await make_tenant(client)
    mailbox.refuse = True
    await t.data("POST", "/invitations", json={"email": f"no-{uuid.uuid4().hex[:6]}@example.com", "role_ids": [(await roles(t))["Viewer"]]})
    await drain()
    d = (await t.data("GET", "/invitations"))[0]["delivery"]
    assert d["status"] == "failed" and "refused" in d["error"]


async def test_invitation_limits(client) -> None:
    t = await make_tenant(client)
    r = await roles(t)
    limited = await t.data("POST", "/roles", json={"name": "People", "permissions": ["users.manage"]})
    email = f"hr-{uuid.uuid4().hex[:6]}@example.com"
    await t.data("POST", "/users", json={"email": email, "name": "HR", "password": PASSWORD, "role_ids": [limited["id"]]})
    hr = Tenant(t.c, (await post(t, "/login", {"email": email, "password": PASSWORD}))["access_token"], None)
    await hr.call("POST", "/invitations", 400, json={"email": "boss@example.com", "role_ids": [r["Administrator"]]})
    # An offer dies with the authority behind it.
    made = await hr.data("POST", "/invitations", json={"email": f"p-{uuid.uuid4().hex[:6]}@example.com", "role_ids": [limited["id"]]})
    uid = next(u["id"] for u in await t.data("GET", "/users?page_size=100") if u["email"] == email)
    await t.data("PATCH", f"/users/{uid}", json={"role_ids": [r["Viewer"]]})
    await post(t, "/invitations/accept", {"token": made["link"].split("token=")[1], "name": "P", "password": NEW}, 422)
    again = await t.data("POST", "/invitations", json={"email": "q@example.com", "role_ids": [r["Viewer"]]})
    await t.data("DELETE", f"/invitations/{again['id']}")
    await post(t, "/invitations/accept", {"token": again["link"].split("token=")[1], "name": "Q", "password": NEW}, 422)
    await t.call("POST", "/invitations", 409, json={"email": email, "role_ids": [r["Viewer"]]})


async def test_offer_fails_if_the_inviter_lost_any_permission_it_grants(client) -> None:
    t = await make_tenant(client)
    r = await roles(t)
    boss = await member(t, "Administrator")
    made = await boss.data("POST", "/invitations", json={"email": f"p-{uuid.uuid4().hex[:6]}@example.com", "role_ids": [r["Administrator"]]})
    people = await t.data("POST", "/roles", json={"name": "People only", "permissions": ["users.manage"]})
    await t.data("PATCH", f"/users/{boss.p.user_id}", json={"role_ids": [people["id"]]})
    await post(t, "/invitations/accept", {"token": made["link"].split("token=")[1], "name": "P", "password": NEW}, 422)


# -- password reset ---------------------------------------------------------------------------------------------
async def test_forgotten_password(client, mailbox: Mailbox) -> None:
    t = await make_tenant(client)
    before = await t.c.post("/api/v1/auth/login", json={"email": t.p.email, "password": PASSWORD})
    known = await t.c.post("/api/v1/auth/password/forgot", json={"email": t.p.email})
    unknown = await t.c.post("/api/v1/auth/password/forgot", json={"email": f"nobody-{uuid.uuid4().hex}@example.com"})
    assert known.status_code == unknown.status_code == 202 and known.json()["data"] == unknown.json()["data"]
    await drain()
    assert len(mailbox.messages) == 1
    token = mailbox.link("reset-password")
    await post(t, "/password/reset", {"token": token, "password": "weak"}, 422)
    await post(t, "/password/reset", {"token": token, "password": NEW}, 200)
    await post(t, "/password/reset", {"token": token, "password": NEW}, 422)
    await t.call("GET", "/auth/me", 401)  # every earlier session is over
    await post(t, "/refresh", {"refresh_token": before.json()["data"]["refresh_token"]}, 401)
    await post(t, "/login", {"email": t.p.email, "password": PASSWORD}, 401)
    await post(t, "/login", {"email": t.p.email, "password": NEW}, 200)


async def test_administrator_reset_cannot_take_over_someone_senior(client) -> None:
    t = await make_tenant(client)
    limited = await t.data("POST", "/roles", json={"name": "Helpdesk", "permissions": ["users.manage"]})
    email = f"hd-{uuid.uuid4().hex[:6]}@example.com"
    await t.data("POST", "/users", json={"email": email, "name": "HD", "password": PASSWORD, "role_ids": [limited["id"]]})
    hd = Tenant(t.c, (await post(t, "/login", {"email": email, "password": PASSWORD}))["access_token"], None)
    for what in ("reset-password", "reset-mfa"):
        await hd.call("POST", f"/users/{t.p.user_id}/{what}", 400)
    viewer = await member(t, "Viewer")
    await hd.call("POST", f"/users/{viewer.p.user_id}/reset-password", 400)  # a viewer reads things helpdesk cannot
    link = (await t.data("POST", f"/users/{viewer.p.user_id}/reset-password"))["link"]
    await post(t, "/password/reset", {"token": link.split("token=")[1], "password": NEW}, 200)


# -- two-step sign-in -------------------------------------------------------------------------------------------
def code(secret: str, offset: int = 0) -> str:
    return mfa.totp(secret, int(time.time() // 30) + offset)


def test_totp_matches_the_published_vectors() -> None:
    import base64

    secret = base64.b32encode(b"12345678901234567890").decode()  # RFC 6238 appendix B, last six digits
    for at, want in ((59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (20000000000, "353130")):
        assert mfa.totp(secret, at // 30) == want
    assert mfa.match_step(secret, "287082", 0, now=59) == 1 and mfa.match_step(secret, "287082", 1, now=59) is None
    assert mfa.match_step(secret, "287082", 0, now=59 + 90) is None


async def enroll(t: Tenant) -> tuple[str, list[str]]:
    await t.call("POST", "/auth/mfa/begin", 403, json={"password": "wrong"})
    secret = (await t.data("POST", "/auth/mfa/begin", json={"password": PASSWORD}))["secret"]
    await t.call("POST", "/auth/mfa/confirm", 422, json={"code": "000000" if code(secret) != "000000" else "111111"})
    return secret, (await t.data("POST", "/auth/mfa/confirm", json={"code": code(secret)}))["recovery_codes"]


async def test_second_factor_at_sign_in(client) -> None:
    t = await make_tenant(client)
    old = await post(t, "/login", {"email": t.p.email, "password": PASSWORD})
    secret, recovery = await enroll(t)
    assert len(recovery) == 10 and (await t.data("GET", "/auth/mfa"))["enabled"]
    await t.call("GET", "/auth/me", 200)
    await post(t, "/refresh", {"refresh_token": old["refresh_token"]}, 401)  # it never proved the second factor
    step = await post(t, "/login", {"email": t.p.email, "password": PASSWORD}, 200)
    assert step["mfa_required"] and "access_token" not in step
    r = await t.c.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {step['challenge']}"})
    assert r.status_code == 401
    await post(t, "/mfa/verify", {"challenge": step["challenge"], "code": code(secret)}, 401)  # used to enrol: no replay
    s = await post(t, "/mfa/verify", {"challenge": step["challenge"], "code": code(secret, 1)}, 200)
    await post(t, "/refresh", {"refresh_token": s["refresh_token"]}, 200)
    await post(t, "/mfa/verify", {"challenge": step["challenge"], "code": recovery[0]}, 401)  # a challenge works once
    step = await post(t, "/login", {"email": t.p.email, "password": PASSWORD})
    await post(t, "/mfa/verify", {"challenge": step["challenge"], "code": recovery[0]}, 200)
    step = await post(t, "/login", {"email": t.p.email, "password": PASSWORD})
    await post(t, "/mfa/verify", {"challenge": step["challenge"], "code": recovery[0]}, 401)
    blob = (await t.call("GET", "/users?page_size=100")).text + (await t.call("GET", "/audit?page_size=100")).text
    assert secret not in blob and "secret_ciphertext" not in blob and recovery[1].replace("-", "") not in blob


async def test_guessing_codes_locks_the_account_across_challenges(client) -> None:
    t = await make_tenant(client)
    secret, recovery = await enroll(t)
    wrong = "123456" if code(secret) != "123456" else "654321"
    for _ in range(5):
        step = await post(t, "/login", {"email": t.p.email, "password": PASSWORD})
        await post(t, "/mfa/verify", {"challenge": step["challenge"], "code": wrong}, 401)
    step = await post(t, "/login", {"email": t.p.email, "password": PASSWORD})
    r = await t.c.post("/api/v1/auth/mfa/verify", json={"challenge": step["challenge"], "code": recovery[0]})
    assert r.status_code == 401 and "15 minutes" in r.text


async def test_policy_requires_enrollment_and_ends_weaker_sessions(client) -> None:
    t = await make_tenant(client)
    viewer = await member(t, "Viewer")
    weak = await post(t, "/login", {"email": viewer.p.email, "password": PASSWORD})
    await t.call("PATCH", "/settings", 409, json={"require_mfa": "everyone"})  # nobody locks themselves out
    secret, _ = await enroll(t)
    await t.data("PATCH", "/settings", json={"require_mfa": "administrators"})
    assert "access_token" in await post(t, "/login", {"email": viewer.p.email, "password": PASSWORD})
    await t.data("PATCH", "/settings", json={"require_mfa": "everyone"})
    await post(t, "/refresh", {"refresh_token": weak["refresh_token"]}, 401)
    step = await post(t, "/login", {"email": viewer.p.email, "password": PASSWORD})
    spare = await post(t, "/login", {"email": viewer.p.email, "password": PASSWORD})
    assert step["mfa_enrollment_required"] and "access_token" not in step
    got = await post(t, "/mfa/enroll/begin", {"challenge": step["challenge"]})
    s = await post(t, "/mfa/enroll/confirm", {"challenge": step["challenge"], "code": code(got["secret"])}, 200)
    assert s["access_token"] and len(s["recovery_codes"]) == 10
    # A leftover challenge must not be able to replace the factor just set up.
    await post(t, "/mfa/enroll/begin", {"challenge": spare["challenge"]}, 409)
    v = Tenant(t.c, s["access_token"], None)
    await v.call("POST", "/auth/mfa/disable", 400, json={"password": PASSWORD, "code": code(got["secret"], 1)})
    await t.data("POST", f"/users/{viewer.p.user_id}/reset-mfa")
    await v.call("GET", "/auth/me", 401)
    assert (await post(t, "/login", {"email": viewer.p.email, "password": PASSWORD}))["mfa_enrollment_required"]


async def test_disable_needs_both_factors_and_api_keys_cannot(client) -> None:
    t = await make_tenant(client)
    secret, recovery = await enroll(t)
    key = (await t.data("POST", "/auth/api-keys", json={"name": "k"}))["key"]
    r = await t.c.post("/api/v1/auth/mfa/disable", headers={"X-API-Key": key}, json={"password": PASSWORD, "code": recovery[0]})
    assert r.status_code == 403
    await t.call("POST", "/auth/mfa/disable", 403, json={"password": "wrong", "code": recovery[0]})
    await t.call("POST", "/auth/mfa/disable", 403, json={"password": PASSWORD, "code": "999999999999"})
    fresh = (await t.data("POST", "/auth/mfa/recovery-codes", json={"password": PASSWORD, "code": recovery[1]}))["recovery_codes"]
    await t.call("POST", "/auth/mfa/disable", 403, json={"password": PASSWORD, "code": recovery[2]})  # replaced
    await t.data("POST", "/auth/mfa/disable", json={"password": PASSWORD, "code": fresh[0]})
    assert "access_token" in await post(t, "/login", {"email": t.p.email, "password": PASSWORD})


# -- document permissions ---------------------------------------------------------------------------------------
SECRET = "The acquisition codename is Bluefin and the purchase price is 41 million dollars."


class Library:
    def __init__(self, t: Tenant):
        self.t = t

    async def open(self, **kw) -> Library:
        self.name = f"KB {uuid.uuid4().hex[:6]}"
        self.kb = (await self.t.data("POST", "/knowledge-bases", json={"name": self.name, **kw}))["id"]
        return self

    async def add(self, who: Tenant, body: str, name: str, visibility: str = "inherit") -> str:
        d = await who.data("POST", f"/knowledge-bases/{self.kb}/documents", files={"file": (name, body.encode())}, data={"visibility": visibility})
        await drain()
        return d["id"]


async def library(client):
    t = await make_tenant(client)
    owner, stranger = await member(t, "Engineer"), await member(t, "Engineer")
    lib = await Library(t).open()
    await lib.add(t, "The office opens at nine and the canteen serves lunch at noon.", "office.md")
    doc = await lib.add(owner, SECRET, "deal.md", "restricted")
    return t, owner, stranger, lib, doc


Q = {"query": "What is the acquisition codename and purchase price?"}


async def found(who: Tenant, lib: Library) -> bool:
    return "Bluefin" in (await who.call("POST", "/retrieval/search", 200, json={**Q, "knowledge_bases": [lib.kb]})).text


async def test_restricted_document_is_invisible_everywhere(client) -> None:
    t, owner, stranger, lib, doc = await library(client)
    assert await found(owner, lib) and not await found(stranger, lib)
    for mode in ("keyword", "semantic", "hybrid"):
        for body in ({**Q, "overrides": {"mode": mode, "top_k": 20}}, {"query": "Bluefin", "overrides": {"mode": mode}}, {**Q, "filters": {}}):
            hits = (await stranger.data("POST", "/retrieval/search", json=body))["hits"]
            assert not [h for h in hits if "Bluefin" in json.dumps(h) or h["document_id"] == doc]
    listing = (await stranger.call("GET", f"/knowledge-bases/{lib.kb}/documents")).text
    assert "deal.md" not in listing and "office.md" in listing
    await stranger.call("GET", f"/documents/{doc}/chunks", 404)
    await stranger.call("DELETE", f"/documents/{doc}", 404)
    await stranger.call("POST", f"/documents/{doc}/reingest", 404)
    await stranger.call("GET", f"/documents/{doc}/access", 404)
    await stranger.call("PUT", f"/documents/{doc}/access", 404, json={"restricted": False})
    tool = next(x for x in await stranger.data("GET", "/tools") if x["name"] == "knowledge_search")
    assert "Bluefin" not in (await stranger.call("POST", f"/tools/{tool['id']}/execute", 200, json={"arguments": {"query": Q["query"]}})).text


async def test_sharing_with_people_teams_and_roles(client) -> None:
    t, owner, stranger, lib, doc = await library(client)
    team = await t.data("POST", "/teams", json={"name": "Deal team", "member_ids": [stranger.p.user_id]})
    viewer = await member(t, "Viewer")
    for sub, sid, gets_viewer in (("user", stranger.p.user_id, False), ("team", team["id"], False), ("role", (await roles(t))["Viewer"], True)):
        await owner.data("PUT", f"/documents/{doc}/access", json={"restricted": True, "grants": [{"subject_type": sub, "subject_id": sid}]})
        assert await found(stranger, lib) is (sub != "role") and await found(viewer, lib) is gets_viewer
    await owner.data("PUT", f"/documents/{doc}/access", json={"restricted": True, "grants": []})
    assert not await found(stranger, lib) and not await found(viewer, lib)
    await owner.data("PUT", f"/documents/{doc}/access", json={"restricted": False})
    assert await found(stranger, lib)
    await owner.call("PUT", f"/documents/{doc}/access", 404, json={"restricted": True, "grants": [{"subject_type": "user", "subject_id": str(uuid.uuid4())}]})


async def test_being_able_to_read_is_not_being_able_to_share(client) -> None:
    t, owner, stranger, lib, doc = await library(client)
    await owner.data("PUT", f"/documents/{doc}/access", json={"restricted": True, "grants": [{"subject_type": "user", "subject_id": stranger.p.user_id}]})
    await stranger.call("PUT", f"/documents/{doc}/access", 403, json={"restricted": False})


async def test_access_administrators_manage_without_reading(client) -> None:
    t, owner, stranger, lib, doc = await library(client)
    assert not await found(t, lib)  # an administrator is not silently a reader
    row = next(d for d in await t.data("GET", f"/knowledge-bases/{lib.kb}/documents") if d["id"] == doc)
    assert not row["readable"] and row["can_share"]
    await t.call("GET", f"/documents/{doc}/chunks", 404)
    await t.data("PUT", f"/documents/{doc}/access", json={"restricted": True, "grants": [{"subject_type": "user", "subject_id": t.p.user_id}]})
    assert await found(t, lib)  # granting yourself access works, and is on the record
    ev = (await t.data("GET", "/audit?action=document.access"))[0]
    assert ev["actor_email"] == t.p.email and ev["details"]["after"]["grants"][0]["subject_id"] == t.p.user_id


async def test_restricted_base_hides_every_document_in_it(client) -> None:
    t = await make_tenant(client)
    owner, stranger = await member(t, "Engineer"), await member(t, "Engineer")
    lib = await Library(owner).open(visibility="restricted")
    doc = await lib.add(owner, SECRET, "deal.md")
    assert await found(owner, lib)
    await stranger.call("POST", "/retrieval/search", 404, json={**Q, "knowledge_bases": [lib.kb]})
    assert lib.kb not in (await stranger.call("GET", "/knowledge-bases")).text
    await stranger.call("POST", f"/knowledge-bases/{lib.kb}/documents", 404, files={"file": ("x.md", b"hello there world")})
    await stranger.call("GET", f"/documents/{doc}/chunks", 404)
    # A grant on the document alone does not open a base the person cannot enter.
    await owner.data("PUT", f"/documents/{doc}/access", json={"restricted": True, "grants": [{"subject_type": "user", "subject_id": stranger.p.user_id}]})
    await stranger.call("GET", f"/documents/{doc}/chunks", 404)
    await owner.data("PUT", f"/knowledge-bases/{lib.kb}/access", json={"restricted": True, "grants": [{"subject_type": "user", "subject_id": stranger.p.user_id}]})
    assert await found(stranger, lib)


async def test_both_layers_enforce_access_independently(client, monkeypatch) -> None:
    t, owner, stranger, lib, doc = await library(client)
    async with tenant_session(t.p.org_id, stranger.p.user_id) as db:  # the database alone, raw SQL
        for sql in ("SELECT count(*) FROM documents WHERE id = :d", "SELECT count(*) FROM document_chunks WHERE document_id = :d",
                    "SELECT count(*) FROM embeddings e JOIN document_chunks c ON c.id = e.chunk_id WHERE c.document_id = :d"):
            assert await db.scalar(text(sql), {"d": doc}) == 0
        assert (await db.execute(text("UPDATE documents SET visibility = 'inherit' WHERE id = :d"), {"d": doc})).rowcount == 0
        assert (await db.execute(text("DELETE FROM documents WHERE id = :d"), {"d": doc})).rowcount == 0
    from app.retrieval import service

    plain = service.tenant_session
    monkeypatch.setattr(service, "tenant_session", lambda org, user=None: plain(org))  # the query alone, with RLS access rules off
    assert not await found(stranger, lib) and await found(owner, lib)
    monkeypatch.setattr(service, "tenant_session", plain)
    monkeypatch.setattr(service, "READABLE", "true")  # the database alone, with the query's own rule removed
    assert not await found(stranger, lib) and await found(owner, lib)


async def ask(who: Tenant, lib: Library, **cfg) -> tuple[dict, dict]:
    a = await who.data("POST", "/agents", json=agent_body(f"Deal {uuid.uuid4().hex[:5]}", **{"context_config": {"retrieval": "always", "knowledge_bases": [lib.name]}, **cfg}))
    ex = await who.data("POST", f"/agents/{a['slug']}/execute", json={"input": Q["query"]}, headers={"Idempotency-Key": "deal-key"})
    await drain()
    return a, ex


async def test_what_a_run_learned_is_as_private_as_the_document(client) -> None:
    t, owner, stranger, lib, doc = await library(client)
    a, ex = await ask(owner, lib)
    mine = await owner.data("GET", f"/executions/{ex['id']}")
    assert "Bluefin" in mine["output"] and mine["restricted"]
    for who in (stranger, t):  # colleague and administrator alike
        for path in (f"/executions/{ex['id']}", "/executions", f"/observability/traces/{mine['trace_id']}", "/observability/traces?page_size=100",
                     "/tool-executions", "/approvals", "/model-requests"):
            r = await who.call("GET", path, 200)
            assert "Bluefin" not in r.text and "41 million" not in r.text and "deal.md" not in r.text, path
        assert (await who.data("GET", f"/executions/{ex['id']}"))["withheld"]
        await who.call("GET", f"/executions/{ex['id']}/events", 403)
        assert "Bluefin" not in (await who.call("POST", f"/executions/{ex['id']}/cancel", 200)).text
    # Guessing a colleague's idempotency key must not return their answer.
    r = await stranger.call("POST", f"/agents/{a['slug']}/execute", 409, json={"input": "x"}, headers={"Idempotency-Key": "deal-key"})
    assert "Bluefin" not in r.text
    # An unrestricted run stays visible, as before.
    b = await t.data("POST", "/agents", json=agent_body(f"Open {uuid.uuid4().hex[:5]}", context_config={"retrieval": "always", "knowledge_bases": [lib.name]}))
    ex2 = await t.data("POST", f"/agents/{b['slug']}/execute", json={"input": "When does the office open?"})
    await drain()
    d = await stranger.data("GET", f"/executions/{ex2['id']}")
    assert "nine" in d["output"] and "withheld" not in d


async def test_only_the_owner_may_watch_a_run_over_websocket(client) -> None:
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from app.core.redis import close_redis
    from app.database.session import dispose_engines
    from app.main import app

    t, owner, stranger, lib, doc = await library(client)
    _, ex = await ask(owner, lib)

    def watch(who: Tenant) -> int:
        with TestClient(app).websocket_connect("/api/v1/ws/events") as ws:
            ws.send_json({"token": who.token, "topic": f"exec:{ex['id']}"})
            try:
                return 1 if ws.receive_json() else 0
            except WebSocketDisconnect as e:
                return e.code

    await dispose_engines()  # the test client runs its own event loop
    await close_redis()
    try:
        assert await asyncio.to_thread(watch, stranger) == 4404
    finally:
        await dispose_engines()
        await close_redis()


async def test_restriction_survives_conversation_memory_and_tools(client) -> None:
    t, owner, stranger, lib, doc = await library(client)
    a = await owner.data("POST", "/agents", json=agent_body(f"Chat {uuid.uuid4().hex[:5]}", context_config={"retrieval": "auto", "knowledge_bases": [lib.name]},
                                                          tools=["knowledge_search"], memory_config={"enabled": True, "store_episodes": True, "history_turns": 4}))
    conv = await owner.data("POST", "/conversations", json={"agent": a["slug"]})
    first = await owner.data("POST", f"/agents/{a['slug']}/execute", json={"input": "Search the documents for the acquisition codename", "conversation_id": conv["id"]})
    await drain()
    assert (await owner.data("GET", f"/executions/{first['id']}"))["restricted"]
    assert "Bluefin" not in (await stranger.call("GET", "/tool-executions?page_size=100")).text
    again = await owner.data("POST", f"/agents/{a['slug']}/execute", json={"input": "thanks", "conversation_id": conv["id"]})
    await drain()
    assert (await owner.data("GET", f"/executions/{again['id']}"))["restricted"]  # it read the earlier answer


async def test_restriction_flows_through_a_workflow(client) -> None:
    t, owner, stranger, lib, doc = await library(client)
    a = await owner.data("POST", "/agents", json=agent_body(f"Writer {uuid.uuid4().hex[:5]}"))
    n = lambda key, type_, **cfg: {"key": key, "type": type_, "label": key, "config": cfg, "x": 0, "y": 0}  # noqa: E731
    wf = await owner.data("POST", "/workflows", json={"name": f"W {uuid.uuid4().hex[:5]}", "definition": {
        "nodes": [n("in", "input"), n("find", "retrieval", knowledge_bases=[lib.kb]), n("write", "agent", agent=a["slug"]), n("out", "output")],
        "edges": [{"source": "in", "target": "find"}, {"source": "find", "target": "write"}, {"source": "write", "target": "out"}]}})
    ex = await owner.data("POST", f"/workflows/{wf['id']}/execute", json={"input": {"question": Q["query"]}})
    await drain()
    mine = await owner.data("GET", f"/workflow-executions/{ex['id']}")
    assert mine["status"] == "completed" and mine["restricted"] and "Bluefin" in json.dumps(mine["output"]) + json.dumps(mine["node_states"])
    child = mine["agent_executions"][0]
    assert child["restricted"]  # the writer never searched; it was handed the text
    for path in (f"/workflow-executions/{ex['id']}", "/workflow-executions", f"/executions/{child['id']}", f"/observability/traces/{mine['trace_id']}"):
        assert "Bluefin" not in (await stranger.call("GET", path, 200)).text, path
    await stranger.call("GET", f"/workflow-executions/{ex['id']}/events", 403)


async def test_shared_memory_cannot_launder_a_restricted_document(client) -> None:
    from app.core.errors import PermissionDenied
    from app.memory import service as memory
    from app.retrieval.service import retrieve
    from app.security import restricted

    t, owner, stranger, lib, doc = await library(client)
    with restricted.frame():
        await memory.create(owner.p, "semantic", "Likes short answers.")
        await retrieve(owner.p, Q["query"], [lib.kb])
        with pytest.raises(PermissionDenied):
            await memory.create(owner.p if owner.p.has("memory.share") else t.p, "shared", "The codename is Bluefin.")
    assert not restricted.active()


async def test_losing_access_stops_a_paused_run(client) -> None:
    t, owner, stranger, lib, doc = await library(client)
    await owner.data("PUT", f"/documents/{doc}/access", json={"restricted": True, "grants": [{"subject_type": "user", "subject_id": stranger.p.user_id}]})
    from app.retrieval.service import retrieve, still_readable

    hits = (await retrieve(stranger.p, Q["query"], [lib.kb])).hits
    assert any(h.restricted for h in hits) and await still_readable(stranger.p, hits)
    await owner.data("PUT", f"/documents/{doc}/access", json={"restricted": True, "grants": []})
    assert not await still_readable(stranger.p, hits)


async def test_evaluation_outputs_are_withheld(client) -> None:
    t, owner, stranger, lib, doc = await library(client)
    ds = await owner.data("POST", "/evaluation/datasets", json={"name": f"D {uuid.uuid4().hex[:5]}", "kind": "retrieval",
                                                                "cases": [{"input": Q["query"], "expected": {"relevant_documents": ["deal.md"]}}]})
    run = await owner.data("POST", "/evaluation/runs", json={"dataset_id": ds["id"], "name": "r", "target": {"knowledge_bases": [lib.kb]}})
    await drain()
    assert (await owner.data("GET", f"/evaluation/runs/{run['id']}"))["results"][0]["output"].startswith("1. deal.md")
    res = (await stranger.data("GET", f"/evaluation/runs/{run['id']}"))["results"][0]
    assert res["withheld"] and "deal.md" not in res["output"]
    # A comparison quotes both runs' answers, whether stored or computed on request.
    worse = await owner.data("POST", "/evaluation/runs", json={"dataset_id": ds["id"], "name": "w", "baseline_run_id": run["id"],
                                                               "target": {"knowledge_bases": [lib.kb], "pipeline": {"min_relative_score": 1, "mode": "keyword"}, "k": 1}})
    async with tenant_session(t.p.org_id) as db:
        await drain()
        await db.execute(text("UPDATE evaluation_results SET passed = false WHERE run_id = :r"), {"r": worse["id"]})
    pair = {"baseline_run_id": run["id"], "candidate_run_id": worse["id"]}
    assert "deal.md" in (await owner.data("POST", "/evaluation/compare", json=pair))["newly_failing"][0]["baseline_output"]
    for r in (await stranger.call("POST", "/evaluation/compare", 200, json=pair), await stranger.call("GET", "/evaluation/runs", 200),
              await stranger.call("GET", f"/evaluation/runs/{worse['id']}", 200)):
        body = r.json()["data"]
        assert "1. deal.md" not in json.dumps(body)


async def test_ingestion_of_a_restricted_document_leaves_no_title_in_shared_traces(client) -> None:
    t, owner, stranger, lib, doc = await library(client)
    assert "deal.md" not in (await stranger.call("GET", "/observability/traces?kind=ingestion&page_size=100")).text
    assert "deal.md" in (await owner.call("GET", "/observability/traces?kind=ingestion&page_size=100")).text


async def test_demo_account_is_offered_read_only_and_cannot_be_locked(client, monkeypatch) -> None:
    from app.core.config import get_settings
    from app.database.seed import ensure_demo

    s = get_settings()
    monkeypatch.setattr(s, "demo_password", "")
    assert (await client.get("/api/v1/auth/config")).json()["data"]["demo"] is None  # off unless configured
    t = await make_tenant(client)
    email, pw = f"demo-{uuid.uuid4().hex[:6]}@example.com", "Demo-visitor-2026"
    monkeypatch.setattr(s, "demo_email", email)
    monkeypatch.setattr(s, "demo_password", pw)
    monkeypatch.setattr(s, "seed_admin_password", "Something-else-99")
    await ensure_demo(t.p.org_id)
    await ensure_demo(t.p.org_id)  # idempotent
    assert (await client.get("/api/v1/auth/config")).json()["data"]["demo"] == {"email": email, "password": pw}
    r = await client.post("/api/v1/auth/login", json={"email": email, "password": pw})
    assert r.status_code == 200, r.text
    d = Tenant(client, r.json()["data"]["access_token"], None)
    assert (await d.data("GET", "/auth/me"))["roles"] == ["Viewer"]
    await d.call("POST", "/budgets", expect=403, json={"name": "Nope", "limit_usd": 1})
    for path, body in (("/auth/mfa/begin", {"password": pw}), ("/auth/api-keys", {"name": "k", "scopes": []}),
                       ("/auth/mfa/disable", {"password": pw, "code": "000000"})):
        r = await d.call("POST", path, json=body)
        assert r.status_code == 403 and "demo account" in r.text, (path, r.text)
    # A changed DEMO_PASSWORD takes over the existing account; the admin password may never be reused for it.
    monkeypatch.setattr(s, "demo_password", "Demo-visitor-2027")
    await ensure_demo(t.p.org_id)
    assert (await client.post("/api/v1/auth/login", json={"email": email, "password": "Demo-visitor-2027"})).status_code == 200
    monkeypatch.setattr(s, "seed_admin_password", "Demo-visitor-2027")
    with pytest.raises(SystemExit):
        await ensure_demo(t.p.org_id)

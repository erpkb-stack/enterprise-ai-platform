"""Spend budgets.

A call reserves its worst-case cost before it starts and settles the real cost when it ends, both under a lock on the budget
row. Reservations count against the limit, so any number of simultaneous calls cannot overshoot it together.
"""

from __future__ import annotations

import calendar
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import func, insert, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BudgetExceeded
from app.core.logging import get_logger
from app.database.models import Budget, BudgetReservation, BudgetUsage, TeamMember
from app.database.session import tenant_session
from app.workers.queue import enqueue

log = get_logger(__name__)
SCOPES = ("organization", "team", "user", "agent")


def period_start(period: str, now: datetime | None = None) -> date:
    d = (now or datetime.now(UTC)).date()
    return d if period == "day" else d.replace(day=1)


def period_end(period: str, start: date) -> date:
    return start + timedelta(days=1 if period == "day" else calendar.monthrange(start.year, start.month)[1])


@dataclass
class Hold:
    """One call's reservations, one per budget that applies to it."""

    org_id: str
    items: list[tuple[str, str, date]] = field(default_factory=list)  # reservation, budget, period start


async def _applicable(db: AsyncSession, org: str, user_id: str | None, agent_id: str | None, lock: bool) -> list[Budget]:
    teams = select(TeamMember.team_id).where(TeamMember.user_id == user_id)
    stmt = select(Budget).where(Budget.organization_id == org, Budget.enabled, or_(
        Budget.scope == "organization",
        (Budget.scope == "user") & (Budget.scope_id == user_id),
        (Budget.scope == "agent") & (Budget.scope_id == agent_id),
        (Budget.scope == "team") & Budget.scope_id.in_(teams))).order_by(Budget.id)
    return list((await db.scalars(stmt.with_for_update() if lock else stmt)).all())


async def usage_row(db: AsyncSession, b: Budget, start: date) -> BudgetUsage:
    """This period's counter. On its first use it is filled from recorded requests, so a new budget knows past spend."""
    row = await db.scalar(select(BudgetUsage).where(BudgetUsage.budget_id == b.id, BudgetUsage.period_start == start))
    if row:
        return row
    # Filled under the budget's lock: a call settling at this moment is counted once, here or there.
    await db.execute(select(Budget.id).where(Budget.id == b.id).with_for_update())
    if row := await db.scalar(select(BudgetUsage).where(BudgetUsage.budget_id == b.id, BudgetUsage.period_start == start)):
        return row
    where = {"organization": "true", "user": "user_id = CAST(:s AS uuid)", "agent": "agent_id = CAST(:s AS uuid)",
             "team": "user_id IN (SELECT user_id FROM team_members WHERE team_id = CAST(:s AS uuid))"}[b.scope]
    params = {"o": b.organization_id, "d": start, **({"s": b.scope_id} if b.scope != "organization" else {})}
    spent = (await db.execute(text(f"""SELECT coalesce(sum(cost_usd), 0) c, coalesce(sum(input_tokens + output_tokens), 0) used, count(*) n,
        count(*) FILTER (WHERE cost_usd IS NULL) u FROM model_requests WHERE organization_id = CAST(:o AS uuid)
        AND created_at >= (CAST(:d AS date)::timestamp AT TIME ZONE 'UTC') AND {where}"""), params)).one()
    row = BudgetUsage(organization_id=b.organization_id, budget_id=b.id, period_start=start, cost_usd=float(spent.c), tokens=int(spent.used),
                      requests=spent.n, unpriced_requests=spent.u)
    db.add(row)
    await db.flush()
    return row


async def _reserved(db: AsyncSession, b: Budget, start: date) -> tuple[float, int]:
    r = (await db.execute(select(func.coalesce(func.sum(BudgetReservation.cost_usd), 0.0), func.coalesce(func.sum(BudgetReservation.tokens), 0))
                          .where(BudgetReservation.budget_id == b.id, BudgetReservation.period_start == start,
                                 BudgetReservation.expires_at > datetime.now(UTC)))).one()
    return float(r[0]), int(r[1])


async def _counters(db: AsyncSession, budgets: list[Budget]) -> dict[str, tuple[BudgetUsage, float, int]]:
    """This period's usage and what is in flight, for every budget at once."""
    held = (select(BudgetReservation.budget_id, BudgetReservation.period_start, func.sum(BudgetReservation.cost_usd).label("usd"),
                   func.sum(BudgetReservation.tokens).label("tok"))
            .where(BudgetReservation.budget_id.in_([b.id for b in budgets]), BudgetReservation.expires_at > datetime.now(UTC))
            .group_by(BudgetReservation.budget_id, BudgetReservation.period_start).subquery())
    stmt = (select(BudgetUsage, func.coalesce(held.c.usd, 0.0), func.coalesce(held.c.tok, 0))
            .outerjoin(held, (held.c.budget_id == BudgetUsage.budget_id) & (held.c.period_start == BudgetUsage.period_start))
            .where(or_(*((BudgetUsage.budget_id == b.id) & (BudgetUsage.period_start == period_start(b.period)) for b in budgets))))
    out = {u.budget_id: (u, float(usd), int(tok)) for u, usd, tok in (await db.execute(stmt)).all()}
    for b in budgets:
        if b.id not in out:  # first call of the period
            out[b.id] = (await usage_row(db, b, period_start(b.period)), *await _reserved(db, b, period_start(b.period)))
    return out


def _refusal(b: Budget, start: date, reason: str) -> BudgetExceeded:
    end = period_end(b.period, start)
    return BudgetExceeded(f"{reason} It resets on {end.day} {end:%B} (UTC).",
                          {"budget": b.name, "scope": b.scope, "period": b.period, "resets_on": end.isoformat()})


async def reserve(org: str, user_id: str | None, agent_id: str | None, cost: float | None, tokens: int, ttl_s: float) -> Hold:
    """Hold the worst case for one call, or refuse it. A refusal is counted even though the call never happens."""
    hold, refusal = Hold(org), None
    async with tenant_session(org) as db:
        budgets = await _applicable(db, org, user_id, agent_id, lock=True)
        if not budgets:
            return hold
        # The lock is held from here to commit and every call under these budgets waits for it, so this stays at two statements.
        counters = await _counters(db, budgets)
        for b in budgets:
            start = period_start(b.period)
            use, held_usd, held_tokens = counters[b.id]
            if b.mode == "block" and not refusal:
                usd, tok = use.cost_usd + held_usd, use.tokens + held_tokens
                if b.limit_usd is not None and cost is None and b.unpriced == "block":
                    refusal = _refusal(b, start, f"Budget “{b.name}” does not allow models without a price.")
                elif b.limit_usd is not None and cost and usd + cost > b.limit_usd + 1e-9:
                    refusal = _refusal(b, start, f"Budget “{b.name}” is used up." if use.cost_usd >= b.limit_usd
                                       else f"Budget “{b.name}” has too little left for this request.")
                elif b.limit_tokens is not None and tok + tokens > b.limit_tokens:
                    refusal = _refusal(b, start, f"Budget “{b.name}” is used up." if use.tokens >= b.limit_tokens
                                       else f"Budget “{b.name}” has too little left for this request.")
                if refusal:
                    use.blocked_requests += 1
        if not refusal:
            expires = datetime.now(UTC) + timedelta(seconds=ttl_s + 60)
            rows = [{"id": str(uuid.uuid4()), "organization_id": org, "budget_id": b.id, "period_start": period_start(b.period),
                     "cost_usd": cost or 0.0, "tokens": tokens, "expires_at": expires} for b in budgets]
            await db.execute(insert(BudgetReservation).values(rows))
            hold.items = [(r["id"], r["budget_id"], r["period_start"]) for r in rows]
    if refusal:
        raise refusal
    return hold


async def settle(db: AsyncSession, hold: Hold, cost: float | None, tokens: int, requests: int = 1) -> None:
    """Replace the reservation with what the call really used, in the same transaction that records the call."""
    if not hold.items:
        return
    ids = [b for _, b, _ in hold.items]
    budgets = {b.id: b for b in (await db.scalars(select(Budget).where(Budget.id.in_(ids)).order_by(Budget.id).with_for_update())).all()}
    # A budget deleted while the call ran has no counter left; one whose scope changed refills from the recorded requests.
    rows = (await db.execute(text("""
        WITH gone AS (DELETE FROM budget_reservations WHERE id = ANY(CAST(:r AS uuid[])) RETURNING budget_id, period_start)
        UPDATE budget_usage u SET cost_usd = cost_usd + :c, tokens = tokens + :t, requests = requests + :n,
            unpriced_requests = unpriced_requests + :u
        FROM unnest(CAST(:b AS uuid[]), CAST(:p AS date[])) AS h(budget_id, period_start)
        WHERE u.budget_id = h.budget_id AND u.period_start = h.period_start
        RETURNING u.id, u.budget_id, u.period_start, u.cost_usd, u.tokens, u.alerted_percent"""),
        # Charged to each budget's period as it is now, not as it was at reservation: an edit from monthly to daily, or a call
        # that crosses midnight, would otherwise add to a counter that no longer exists. Recorded requests use the same clock.
        {"r": [r for r, _, _ in hold.items], "b": list(budgets), "p": [period_start(b.period) for b in budgets.values()],
         "c": cost or 0.0, "t": tokens, "n": requests,
         "u": int(bool(requests) and cost is None)})).all()
    for row in rows:
        b = budgets[str(row.budget_id)]
        used = percent(b, row)
        level = 100 if used >= 100 else b.warn_percent if used >= b.warn_percent else 0
        if level > row.alerted_percent:
            await db.execute(text("UPDATE budget_usage SET alerted_percent = :l WHERE id = :i"), {"l": level, "i": row.id})
            await enqueue(db, hold.org_id, "budget.alert", {"budget_id": b.id, "percent": level, "period_start": row.period_start.isoformat()})
    hold.items.clear()


async def release(hold: Hold) -> None:
    async with tenant_session(hold.org_id) as db:
        await settle(db, hold, 0.0, 0, 0)


def percent(b: Budget, use: Any) -> float:
    parts = [use.cost_usd / b.limit_usd if b.limit_usd else None, use.tokens / b.limit_tokens if b.limit_tokens else None]
    return round(100 * max((p for p in parts if p is not None), default=0.0), 1)


async def assert_open(org: str, user_id: str | None, agent_id: str | None) -> None:
    """Refuse new work up front when a blocking budget is already spent, instead of queueing something that must fail."""
    async with tenant_session(org) as db:
        for b in await _applicable(db, org, user_id, agent_id, lock=False):
            if b.mode != "block":
                continue
            start = period_start(b.period)
            use = await db.scalar(select(BudgetUsage).where(BudgetUsage.budget_id == b.id, BudgetUsage.period_start == start))
            if not use:
                continue
            # A spent dollar limit leaves unpriced (local) models usable when the budget allows them; the gateway decides per call.
            spent_tokens = b.limit_tokens is not None and use.tokens >= b.limit_tokens
            spent_usd = b.limit_usd is not None and use.cost_usd >= b.limit_usd and b.unpriced == "block"
            if spent_tokens or spent_usd:
                use.blocked_requests += 1
                refusal = _refusal(b, start, f"Budget “{b.name}” is used up.")
                break
        else:
            return
    raise refusal


async def alert(org: str, budget_id: str, level: int, start: str) -> None:
    from app.core import mail
    from app.core.webhooks import publish_event
    from app.database.models import RolePermission, User, UserRole
    from app.security.audit import audit
    from app.security.principal import Principal

    async with tenant_session(org) as db:
        b = await db.get(Budget, budget_id)
        if not b:
            return
        use = await db.scalar(select(BudgetUsage).where(BudgetUsage.budget_id == budget_id, BudgetUsage.period_start == date.fromisoformat(start)))
        system = Principal("00000000-0000-0000-0000-000000000000", org, "platform")
        await audit(db, system, "budget.exceeded" if level >= 100 else "budget.warning", "budget", b.id, name=b.name,
                    percent=level, cost_usd=round(use.cost_usd, 6), used=use.tokens)
        emails = (await db.scalars(select(User.email).distinct().join(UserRole, UserRole.user_id == User.id)
                                   .join(RolePermission, RolePermission.role_id == UserRole.role_id)
                                   .where(User.is_active, RolePermission.permission_code == "budgets.manage"))).all()
        spent = f"${use.cost_usd:,.2f}" if b.limit_usd else f"{use.tokens:,} tokens"
        limit = f"${b.limit_usd:,.2f}" if b.limit_usd else f"{b.limit_tokens:,} tokens"
        stop = " New requests are refused until it resets or the limit is raised." if level >= 100 and b.mode == "block" else ""
        for e in emails:
            await mail.queue(db, org, e, "budget", f"Budget “{b.name}” has reached {level}%", f"{b.name} has used {spent} of {limit}.{stop}")
    await publish_event(org, "budget.exceeded" if level >= 100 else "budget.warning",
                        {"budget_id": budget_id, "name": b.name, "percent": level})


async def describe(db: AsyncSession, b: Budget) -> dict[str, Any]:
    start = period_start(b.period)
    use = await usage_row(db, b, start)
    held = await _reserved(db, b, start)
    return {"period_start": start, "resets_on": period_end(b.period, start), "cost_usd": use.cost_usd, "tokens": use.tokens,
            "requests": use.requests, "unpriced_requests": use.unpriced_requests, "blocked_requests": use.blocked_requests,
            "reserved_usd": held[0], "reserved_tokens": held[1], "percent": percent(b, use)}

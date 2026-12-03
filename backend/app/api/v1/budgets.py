from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import delete, select

from app.api.deps import CurrentUser, Db, dump
from app.budgets import service
from app.core.errors import Conflict, NotFound
from app.core.responses import ok
from app.database.models import Agent, Budget, BudgetUsage, Organization, Team, User
from app.security.audit import audit

router = APIRouter(tags=["Budgets"])


class BudgetBody(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    scope: Literal["organization", "team", "user", "agent"] = "organization"
    scope_id: str | None = None
    period: Literal["day", "month"] = "month"
    limit_usd: float | None = Field(None, gt=0, le=10_000_000)
    limit_tokens: int | None = Field(None, gt=0, le=10**13)
    mode: Literal["block", "warn"] = "block"
    warn_percent: int = Field(80, ge=1, le=99)
    unpriced: Literal["allow", "block"] = "allow"
    enabled: bool = True

    @model_validator(mode="after")
    def _limits(self) -> BudgetBody:
        if self.limit_usd is None and self.limit_tokens is None:
            raise ValueError("Set a dollar limit, a token limit, or both")
        if (self.scope == "organization") != (self.scope_id is None):
            raise ValueError("Choose who the budget is for")
        return self


SUBJECT = {"team": Team, "user": User, "agent": Agent}


async def _names(db: Any, org_id: str) -> dict[str, str]:
    out = {r.id: r.name for m in SUBJECT.values() for r in (await db.execute(select(m.id, m.name))).all()}
    return out | {"": (await db.get(Organization, org_id)).name}


async def _get(db: Any, p: Any, bid: str, lock: bool = False) -> Budget:
    stmt = select(Budget).where(Budget.organization_id == p.org_id, Budget.id == bid)
    row = await db.scalar(stmt.with_for_update() if lock else stmt)
    if not row:
        raise NotFound("Budget not found")
    return row


async def _check(db: Any, p: Any, body: BudgetBody, exclude: str | None = None) -> None:
    if body.scope_id and not await db.scalar(select(SUBJECT[body.scope].id).where(
            SUBJECT[body.scope].organization_id == p.org_id, SUBJECT[body.scope].id == body.scope_id)):
        raise NotFound(f"That {body.scope} does not exist")
    clash = await db.scalar(select(Budget.id).where(Budget.organization_id == p.org_id, Budget.name == body.name))
    if clash and clash != exclude:
        raise Conflict("A budget with this name exists")


@router.get("/budgets")
async def budgets(p: CurrentUser, db: Db) -> Any:
    p.require("observability.read")
    names = await _names(db, p.org_id)
    rows = (await db.scalars(select(Budget).order_by(Budget.created_at))).all()
    return ok([dump(b, subject=names.get(b.scope_id or "", "Deleted"), usage=await service.describe(db, b)) for b in rows])


@router.get("/budgets/{bid}/history")
async def history(bid: str, p: CurrentUser, db: Db) -> Any:
    p.require("observability.read")
    b = await _get(db, p, bid)
    rows = (await db.scalars(select(BudgetUsage).where(BudgetUsage.budget_id == b.id).order_by(BudgetUsage.period_start.desc()).limit(60))).all()
    return ok([dump(r) for r in rows])


@router.post("/budgets", status_code=201)
async def create(body: BudgetBody, p: CurrentUser, db: Db) -> Any:
    p.require("budgets.manage")
    await _check(db, p, body)
    row = Budget(organization_id=p.org_id, created_by=p.user_id, **body.model_dump())
    db.add(row)
    await db.flush()
    await audit(db, p, "budget.create", "budget", row.id, **body.model_dump())
    return ok(dump(row, usage=await service.describe(db, row)))


@router.put("/budgets/{bid}")
async def update(bid: str, body: BudgetBody, p: CurrentUser, db: Db) -> Any:
    p.require("budgets.manage")
    row = await _get(db, p, bid, lock=True)
    await _check(db, p, body, bid)
    recount = (row.scope, row.scope_id, row.period) != (body.scope, body.scope_id, body.period)
    before = {k: getattr(row, k) for k in ("limit_usd", "limit_tokens", "mode", "enabled")}
    for k, v in body.model_dump().items():
        setattr(row, k, v)
    if recount:  # the old counter measured something else
        await db.execute(delete(BudgetUsage).where(BudgetUsage.budget_id == bid))
    else:
        use = await service.usage_row(db, row, service.period_start(row.period))
        use.alerted_percent = min(use.alerted_percent, int(service.percent(row, use)))  # a raised limit can warn again
    await db.flush()
    await audit(db, p, "budget.update", "budget", bid, before=before, after=body.model_dump())
    return ok(dump(row, usage=await service.describe(db, row)))


@router.delete("/budgets/{bid}")
async def remove(bid: str, p: CurrentUser, db: Db) -> Any:
    p.require("budgets.manage")
    row = await _get(db, p, bid, lock=True)
    await db.delete(row)
    await audit(db, p, "budget.delete", "budget", bid, name=row.name)
    return ok({"deleted": True})

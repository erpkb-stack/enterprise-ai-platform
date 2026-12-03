from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select

from app.api.deps import CurrentUser, Db, dump
from app.core.errors import Conflict, NotFound
from app.core.responses import Page, ok, page_params, paged
from app.database.models import (
    EvaluationCase,
    EvaluationDataset,
    EvaluationResult,
    EvaluationRun,
    HumanFeedback,
    JudgeCalibration,
)
from app.database.session import tenant_session
from app.evaluations import judge, service
from app.security import restricted
from app.security.audit import audit
from app.workers.queue import enqueue

router = APIRouter(prefix="/evaluation", tags=["Evaluation"])


class CaseBody(BaseModel):
    input: str = Field(min_length=1, max_length=8000)
    expected: dict[str, Any] = {}
    tags: list[str] = []


class DatasetBody(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    kind: Literal["generation", "retrieval", "agent", "sql"]
    description: str = ""
    config: dict[str, Any] = {}
    cases: list[CaseBody] = []


class RunBody(BaseModel):
    dataset_id: str
    name: str = Field(min_length=1, max_length=120)
    target: dict[str, Any] = {}
    baseline_run_id: str | None = None


class CompareBody(BaseModel):
    baseline_run_id: str
    candidate_run_id: str


class VersionCompare(BaseModel):
    dataset_id: str
    agent: str
    baseline_version: int
    candidate_version: int
    model: str | None = None


class Rating(BaseModel):
    result_id: str
    rating: int = Field(ge=1, le=5)
    comment: str = ""


class CalibrateBody(BaseModel):
    rubric_id: str = "answer-quality-v1"
    model: str


@router.get("/datasets")
async def datasets(p: CurrentUser, db: Db) -> Any:
    p.require("evaluation.read")
    rows = (await db.scalars(select(EvaluationDataset).order_by(EvaluationDataset.name))).all()
    n = dict((await db.execute(select(EvaluationCase.dataset_id, func.count()).group_by(EvaluationCase.dataset_id))).all())
    runs = dict((await db.execute(select(EvaluationRun.dataset_id, func.count()).group_by(EvaluationRun.dataset_id))).all())
    return ok([dump(r, cases=n.get(r.id, 0), runs=runs.get(r.id, 0)) for r in rows])


@router.post("/datasets", status_code=201)
async def create_dataset(body: DatasetBody, p: CurrentUser, db: Db) -> Any:
    p.require("evaluation.run")
    if await db.scalar(select(EvaluationDataset.id).where(EvaluationDataset.organization_id == p.org_id, EvaluationDataset.name == body.name)):
        raise Conflict("A dataset with this name exists")
    row = EvaluationDataset(organization_id=p.org_id, name=body.name, kind=body.kind, description=body.description, config=body.config)
    db.add(row)
    await db.flush()
    db.add_all(EvaluationCase(organization_id=p.org_id, dataset_id=row.id, ordinal=i, **c.model_dump()) for i, c in enumerate(body.cases))
    await audit(db, p, "evaluation.dataset.create", "evaluation_dataset", row.id, cases=len(body.cases))
    return ok(dump(row))


async def _ds(db: Any, p: Any, did: str) -> EvaluationDataset:
    row = await db.scalar(select(EvaluationDataset).where(EvaluationDataset.organization_id == p.org_id, EvaluationDataset.id == did))
    if not row:
        raise NotFound("Dataset not found")
    return row


@router.get("/datasets/{did}/cases")
async def cases(did: str, p: CurrentUser, db: Db) -> Any:
    p.require("evaluation.read")
    await _ds(db, p, did)
    return ok([dump(c) for c in (await db.scalars(select(EvaluationCase).where(EvaluationCase.dataset_id == did)
                                                  .order_by(EvaluationCase.ordinal))).all()])


@router.post("/datasets/{did}/cases", status_code=201)
async def add_case(did: str, body: CaseBody, p: CurrentUser, db: Db) -> Any:
    p.require("evaluation.run")
    await _ds(db, p, did)
    top = await db.scalar(select(func.max(EvaluationCase.ordinal)).where(EvaluationCase.dataset_id == did))
    row = EvaluationCase(organization_id=p.org_id, dataset_id=did, ordinal=(top or 0) + 1, **body.model_dump())
    db.add(row)
    await db.flush()
    return ok(dump(row))


@router.delete("/cases/{cid}")
async def delete_case(cid: str, p: CurrentUser, db: Db) -> Any:
    p.require("evaluation.run")
    await db.execute(delete(EvaluationCase).where(EvaluationCase.organization_id == p.org_id, EvaluationCase.id == cid))
    return ok({"deleted": True})


async def _launch(p: Any, run: EvaluationRun) -> None:
    async with tenant_session(p.org_id) as db:
        await enqueue(db, p.org_id, "eval.run", {"run_id": run.id}, user_id=p.user_id)
        await audit(db, p, "evaluation.run", "evaluation_run", run.id, name=run.name)


@router.post("/runs", status_code=202)
async def start_run(body: RunBody, p: CurrentUser) -> Any:
    run = await service.create_run(p, body.dataset_id, body.name, body.target, body.baseline_run_id)
    await _launch(p, run)
    return ok(dump(run))


@router.post("/compare-versions", status_code=202)
async def compare_versions(body: VersionCompare, p: CurrentUser) -> Any:
    """Golden dataset → baseline run → candidate run → paired comparison. The candidate run carries the report."""
    extra = {"model": body.model} if body.model else {}
    base = await service.create_run(p, body.dataset_id, f"{body.agent} v{body.baseline_version} (baseline)",
                                    {"agent": body.agent, "version": body.baseline_version, **extra})
    cand = await service.create_run(p, body.dataset_id, f"{body.agent} v{body.candidate_version} (candidate)",
                                    {"agent": body.agent, "version": body.candidate_version, **extra}, base.id)
    async with tenant_session(p.org_id) as db:
        # One job runs both in order: the comparison needs the baseline finished.
        await enqueue(db, p.org_id, "eval.run_pair", {"baseline": base.id, "run_id": cand.id}, user_id=p.user_id)
        await audit(db, p, "evaluation.compare", "evaluation_run", cand.id, agent=body.agent)
    return ok({"baseline_run_id": base.id, "candidate_run_id": cand.id})


def _shown(row: EvaluationRun, p: Any, **extra: Any) -> dict[str, Any]:
    d = dump(row, **extra)
    if not restricted.hidden(row, p, "created_by"):
        return d
    quoted = {**d["comparison"], "newly_failing": [{**f, "reasons": [], "baseline_output": restricted.NOTICE, "candidate_output": restricted.NOTICE}
                                                   for f in d["comparison"].get("newly_failing", [])]} if d["comparison"] else {}
    return restricted.withhold(d, comparison=quoted)


@router.get("/runs")
async def runs(p: CurrentUser, db: Db, page: Page = Depends(page_params), dataset_id: str = "") -> Any:
    p.require("evaluation.read")
    stmt = select(EvaluationRun, EvaluationDataset.name, EvaluationDataset.kind).join(EvaluationDataset, EvaluationDataset.id == EvaluationRun.dataset_id)
    if dataset_id:
        stmt = stmt.where(EvaluationRun.dataset_id == dataset_id)
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.execute(stmt.order_by(EvaluationRun.created_at.desc()).offset(page.offset).limit(page.page_size))).all()
    done = dict((await db.execute(select(EvaluationResult.run_id, func.count()).where(
        EvaluationResult.run_id.in_([r.id for r, _, _ in rows])).group_by(EvaluationResult.run_id))).all()) if rows else {}
    return paged([_shown(r, p, dataset=n, kind=k, completed_cases=done.get(r.id, 0)) for r, n, k in rows], total or 0, page)


@router.get("/runs/{rid}")
async def run(rid: str, p: CurrentUser, db: Db) -> Any:
    p.require("evaluation.read")
    row = await db.scalar(select(EvaluationRun).where(EvaluationRun.organization_id == p.org_id, EvaluationRun.id == rid))
    if not row:
        raise NotFound("Run not found")
    ds = await db.get(EvaluationDataset, row.dataset_id)
    res = (await db.execute(select(EvaluationResult, EvaluationCase.input, EvaluationCase.expected)
                            .join(EvaluationCase, EvaluationCase.id == EvaluationResult.case_id)
                            .where(EvaluationResult.run_id == rid).order_by(EvaluationCase.ordinal))).all()
    ratings = {f.result_id: f.rating for f in (await db.scalars(select(HumanFeedback).where(
        HumanFeedback.result_id.in_([r.id for r, _, _ in res])))).all()} if res else {}
    results = [dump(r, input=i, expected=e, human_rating=ratings.get(r.id)) for r, i, e in res]
    if restricted.hidden(row, p, "created_by"):  # scores stay visible; what was said does not
        results = [restricted.withhold(r, output=restricted.NOTICE, failure_reasons=[]) for r in results]
    return ok(_shown(row, p, dataset=ds.name, kind=ds.kind, results=results))


@router.post("/compare")
async def compare(body: CompareBody, p: CurrentUser) -> Any:
    return ok(await service.compare(p, body.baseline_run_id, body.candidate_run_id))


@router.post("/feedback", status_code=201)
async def rate(body: Rating, p: CurrentUser, db: Db) -> Any:
    p.require("evaluation.read")
    res = await db.scalar(select(EvaluationResult.id).where(EvaluationResult.organization_id == p.org_id, EvaluationResult.id == body.result_id))
    if not res:
        raise NotFound("Result not found")
    await db.execute(delete(HumanFeedback).where(HumanFeedback.result_id == body.result_id, HumanFeedback.user_id == p.user_id))
    row = HumanFeedback(organization_id=p.org_id, user_id=p.user_id, **body.model_dump())
    db.add(row)
    await db.flush()
    return ok(dump(row))


@router.post("/calibrate")
async def calibrate(body: CalibrateBody, p: CurrentUser) -> Any:
    return ok(dump(await judge.calibrate(p, body.rubric_id, body.model)))


@router.get("/judge")
async def judge_info(p: CurrentUser, db: Db) -> Any:
    p.require("evaluation.read")
    rated = await db.scalar(select(func.count()).select_from(HumanFeedback).where(HumanFeedback.result_id.is_not(None)))
    cal = (await db.scalars(select(JudgeCalibration).order_by(JudgeCalibration.created_at.desc()).limit(10))).all()
    return ok({"rubrics": judge.RUBRICS, "minimum_samples": judge.MIN_SAMPLES, "minimum_kappa": judge.MIN_KAPPA, "human_rated": rated,
               "calibrations": [dump(c) for c in cal]})


@router.get("/online")
async def online(p: CurrentUser, agent: str = "", days: int = 7) -> Any:
    p.require("evaluation.read")
    return ok(await service.online_summary(p, agent or None, max(1, min(days, 90))))


@router.get("/trends")
async def trends(p: CurrentUser, db: Db, dataset_id: str) -> Any:
    p.require("evaluation.read")
    rows = (await db.scalars(select(EvaluationRun).where(EvaluationRun.dataset_id == dataset_id, EvaluationRun.status == "completed")
                             .order_by(EvaluationRun.created_at).limit(100))).all()
    return ok([{"id": r.id, "name": r.name, "at": r.finished_at, "pass_rate": r.summary.get("pass_rate"),
                **{m: v["mean"] for m, v in (r.summary.get("metrics") or {}).items()}} for r in rows])

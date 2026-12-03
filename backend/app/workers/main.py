"""Worker process: python -m app.workers.main"""

from __future__ import annotations

import asyncio
import signal
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import delete, select, text

from app.core.config import get_settings
from app.core.context import agent_id_var, user_id_var
from app.core.errors import AppError
from app.core.logging import configure_logging, get_logger, org_id_var
from app.core.plugins import load_plugins
from app.database.models import (
    Approval,
    AuditEvent,
    AuthToken,
    BudgetReservation,
    EmailMessage,
    Job,
    MemoryRecord,
    Organization,
    SqlQuery,
    ToolExecution,
    TraceSpan,
    WorkflowExecution,
)
from app.database.session import dispose_engines, system_session, tenant_session
from app.observability import metrics
from app.observability.tracing import setup_otel
from app.security.auth import principal_for_user
from app.workers import queue

log = get_logger("worker")


async def agent_run(job: Job) -> None:
    from app.agents import runtime

    p = await principal_for_user(job.user_id)
    row = await runtime.run(p, job.payload["execution_id"])
    if wf := job.payload.get("then_workflow"):
        node = job.payload["node"]
        async with tenant_session(job.organization_id) as db:
            if row.status == "waiting_approval":  # the agent asked again: keep the workflow parked on the new request
                a = await db.get(Approval, row.state["approval_id"])
                a.workflow_execution_id, a.node_key = wf, node
            else:
                ex = await db.get(WorkflowExecution, wf)
                if ex and ex.status == "waiting_approval":
                    await queue.enqueue(db, job.organization_id, "workflow.resume", {
                        "execution_id": wf, "decisions": {node: {"approved": True, "comment": "", "decided_by": "reviewer"}}},
                        user_id=ex.user_id)


async def workflow_run(job: Job) -> None:
    from app.orchestration.engine import get_engine

    await get_engine().run(job.organization_id, job.user_id, job.payload["execution_id"])


async def workflow_resume(job: Job) -> None:
    from app.orchestration.engine import get_engine

    await get_engine().resume(job.organization_id, job.user_id, job.payload["execution_id"], job.payload["decisions"])


async def document_ingest(job: Job) -> None:
    from app.core.webhooks import publish_event
    from app.retrieval.ingestion import ingest

    await ingest(job.organization_id, job.payload["document_id"])
    await publish_event(job.organization_id, "document.ready", {"document_id": job.payload["document_id"]})


async def analytics_run(job: Job) -> None:
    from app.analytics.service import run_query

    p = await principal_for_user(job.user_id)
    await run_query(p, job.payload["query_id"], sql_override=job.payload.get("sql"), model=job.payload.get("model"),
                    interpret=job.payload.get("interpret", True))


async def eval_run(job: Job) -> None:
    from app.evaluations.service import execute_run

    await execute_run(await principal_for_user(job.user_id), job.payload["run_id"])


async def eval_pair(job: Job) -> None:
    from app.evaluations.service import execute_run

    p = await principal_for_user(job.user_id)
    await execute_run(p, job.payload["baseline"])
    await execute_run(p, job.payload["run_id"])


async def webhook_deliver(job: Job) -> None:
    from app.core.webhooks import deliver

    await deliver(job.organization_id, job.payload["delivery_id"])


async def budget_alert(job: Job) -> None:
    from app.budgets.service import alert

    await alert(job.organization_id, job.payload["budget_id"], job.payload["percent"], job.payload["period_start"])


async def email_send(job: Job) -> None:
    from app.core.mail import send

    await send(job.organization_id, job.payload["message_id"], final=job.attempts >= job.max_attempts)


HANDLERS: dict[str, Callable[[Job], Awaitable[None]]] = {
    "agent.run": agent_run, "workflow.run": workflow_run, "workflow.resume": workflow_resume, "document.ingest": document_ingest,
    "analytics.run": analytics_run, "eval.run": eval_run, "eval.run_pair": eval_pair, "webhook.deliver": webhook_deliver,
    "budget.alert": budget_alert, "email.send": email_send}


async def _mark_failed(job: Job, message: str) -> None:
    """Keep the domain object honest when its job cannot succeed."""
    async with tenant_session(job.organization_id) as db:
        if job.kind in ("workflow.run", "workflow.resume"):
            row = await db.get(WorkflowExecution, job.payload["execution_id"])
            if row and row.status not in ("completed", "cancelled"):
                row.status, row.error = "failed", message
        elif job.kind in ("eval.run", "eval.run_pair"):
            from app.database.models import EvaluationRun

            run = await db.get(EvaluationRun, job.payload["run_id"])
            run.status, run.error = "failed", message
            if base := job.payload.get("baseline"):
                b = await db.get(EvaluationRun, base)
                if b.status != "completed":
                    b.status, b.error = "failed", message
        elif job.kind == "analytics.run":
            q = await db.get(SqlQuery, job.payload["query_id"])
            if q and q.status not in ("completed", "failed"):
                q.status, q.error = "failed", message


async def process(job: Job) -> None:
    org_id_var.set(job.organization_id)
    user_id_var.set(job.user_id)
    agent_id_var.set(None)

    async def beat() -> None:
        while True:
            await asyncio.sleep(25)
            await queue.heartbeat(job.id)

    hb = asyncio.create_task(beat())
    try:
        await HANDLERS[job.kind](job)
        await queue.finish(job.id)
        metrics.JOBS.labels(kind=job.kind, status="done").inc()
    except AppError as exc:
        retry = exc.retryable and job.attempts < job.max_attempts
        await queue.finish(job.id, f"{exc.code}: {exc.message}", exc.retryable)
        if not retry:
            await _mark_failed(job, exc.message)
        metrics.JOBS.labels(kind=job.kind, status="error").inc()
        log.warning("job failed", extra={"ctx": {"kind": job.kind, "code": exc.code, "retry": retry}})
    except Exception as exc:
        log.exception("job crashed")
        await queue.finish(job.id, f"{type(exc).__name__}", False)
        await _mark_failed(job, f"Unexpected {type(exc).__name__}")
        metrics.JOBS.labels(kind=job.kind, status="crash").inc()
    finally:
        hb.cancel()


async def retention_sweep() -> None:
    """Apply each organization's retention policy, and drop expired memory."""
    async with system_session() as db:
        orgs = (await db.execute(select(Organization.id, Organization.settings))).all()
        for org_id, settings in orgs:
            days = settings.get("retention_days") or {}
            for name, model in (("trace_spans", TraceSpan), ("tool_executions", ToolExecution), ("sql_queries", SqlQuery),
                                ("audit_events", AuditEvent)):
                # The audit chain is truncated only from its tail end by policy, never edited.
                if name != "audit_events" and (d := days.get(name)):
                    await db.execute(delete(model).where(model.organization_id == org_id,
                                                         model.created_at < text(f"now() - interval '{int(d)} days'")))
            await db.execute(delete(MemoryRecord).where(MemoryRecord.organization_id == org_id,
                                                        MemoryRecord.expires_at < text("now()")))
        await db.execute(delete(AuthToken).where(AuthToken.expires_at < text("now() - interval '30 days'")))
        await db.execute(delete(BudgetReservation).where(BudgetReservation.expires_at < text("now()")))
        await db.execute(delete(EmailMessage).where(EmailMessage.created_at < text("now() - interval '90 days'")))
        await db.execute(delete(Job).where(Job.status == "done", Job.finished_at < text("now() - interval '7 days'")))


async def serve(concurrency: int = 6, stop: asyncio.Event | None = None) -> None:
    stop = stop or asyncio.Event()

    async def lane() -> None:
        while not stop.is_set():
            try:
                job = await queue.claim()
            except Exception:
                log.exception("claim failed")
                await asyncio.sleep(3)
                continue
            if job:
                await process(job)
            else:
                try:
                    await asyncio.wait_for(stop.wait(), 0.6)
                except TimeoutError:
                    pass

    async def housekeeping() -> None:
        tick = 0
        while not stop.is_set():
            try:
                metrics.QUEUE_DEPTH.set(await queue.depth())
                if tick % 240 == 0:
                    await retention_sweep()
            except Exception:
                log.exception("housekeeping failed")
            tick += 1
            try:
                await asyncio.wait_for(stop.wait(), 15)
            except TimeoutError:
                pass

    await asyncio.gather(*(lane() for _ in range(concurrency)), housekeeping())


async def main() -> None:
    import app.tools.builtin  # noqa: F401

    configure_logging(get_settings().log_level)
    setup_otel("eiaop-worker")
    load_plugins()
    from prometheus_client import start_http_server

    try:
        start_http_server(9464)
    except OSError:
        log.warning("metrics port in use")
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    log.info("worker started")
    await serve(stop=stop)
    await dispose_engines()


_: Any = None
if __name__ == "__main__":
    asyncio.run(main())

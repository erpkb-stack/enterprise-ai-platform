"""Durable job queue on PostgreSQL. `SKIP LOCKED` gives contention-free claims; a lease makes crashes recoverable."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import Job
from app.database.session import system_session

LEASE = timedelta(seconds=90)


async def enqueue(db: AsyncSession, org_id: str, kind: str, payload: dict[str, Any], *, user_id: str | None = None,
                  max_attempts: int = 3, delay_s: float = 0) -> Job:
    job = Job(organization_id=org_id, kind=kind, payload=payload, user_id=user_id, max_attempts=max_attempts,
              run_at=datetime.now(UTC) + timedelta(seconds=delay_s))
    db.add(job)
    await db.flush()
    # Delivered on commit, so a worker never wakes before the row is visible.
    await db.execute(text("SELECT pg_notify('eiaop_jobs', :k)"), {"k": kind})
    return job


async def claim() -> Job | None:
    async with system_session() as db:
        now = datetime.now(UTC)
        job = await db.scalar(
            select(Job).where(((Job.status == "queued") & (Job.run_at <= now))
                              | ((Job.status == "running") & (Job.locked_until < now)))
            .order_by(Job.run_at).limit(1).with_for_update(skip_locked=True))
        if job:
            if job.attempts >= job.max_attempts:
                job.status, job.error, job.finished_at = "failed", "Worker lost repeatedly", now
                return None
            job.status, job.attempts, job.locked_until = "running", job.attempts + 1, now + LEASE
        return job


async def heartbeat(job_id: str) -> None:
    async with system_session() as db:
        await db.execute(update(Job).where(Job.id == job_id).values(locked_until=datetime.now(UTC) + LEASE))


async def finish(job_id: str, error: str | None = None, retryable: bool = False) -> None:
    async with system_session() as db:
        job = await db.get(Job, job_id)
        if job is None:
            return
        now = datetime.now(UTC)
        if error and retryable and job.attempts < job.max_attempts:
            job.status, job.error, job.run_at = "queued", error[:500], now + timedelta(seconds=2**job.attempts)
        else:
            job.status, job.error, job.finished_at = ("failed" if error else "done"), error and error[:500], now
        job.locked_until = None


async def depth() -> int:
    async with system_session() as db:
        return await db.scalar(select(func.count()).select_from(Job).where(Job.status == "queued")) or 0

"""Persistent async job queue with retries, rate limiting and live events.

Jobs live in the ``jobs`` table, so a restart never loses work. A small pool of
asyncio workers drains the queue; each job handler is registered by kind.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import session_scope
from ..models import Job, JobKind, JobStatus

log = logging.getLogger("mediahouse.queue")

Handler = Callable[[Job, dict], Awaitable[dict]]

_handlers: dict[str, Handler] = {}
_events: asyncio.Queue[dict] = asyncio.Queue(maxsize=500)


def register_handler(kind: str | JobKind, handler: Handler) -> None:
    key = kind.value if isinstance(kind, JobKind) else kind
    _handlers[key] = handler


def get_events_queue() -> asyncio.Queue[dict]:
    return _events


def publish(event: dict) -> None:
    """Non-blocking push for the SSE stream; drops events when nobody listens."""
    event = {**event, "at": datetime.now(timezone.utc).isoformat()}
    try:
        _events.put_nowait(event)
    except asyncio.QueueFull:
        try:
            _events.get_nowait()
            _events.put_nowait(event)
        except asyncio.QueueEmpty:  # pragma: no cover - race, harmless
            pass


def enqueue(
    db: Session,
    kind: str | JobKind,
    payload: dict | None = None,
    *,
    priority: int = 100,
    run_after: datetime | None = None,
    parent_id: int | None = None,
    max_attempts: int | None = None,
) -> Job:
    settings = get_settings()
    job = Job(
        kind=kind.value if isinstance(kind, JobKind) else kind,
        payload=json.dumps(payload or {}, default=str),
        priority=priority,
        run_after=run_after or datetime.now(timezone.utc),
        parent_id=parent_id,
        max_attempts=max_attempts or settings.job_max_attempts,
    )
    db.add(job)
    db.flush()
    publish({"type": "job.created", "job": job_summary(job)})
    return job


def job_summary(job: Job) -> dict:
    return {
        "id": job.id,
        "kind": job.kind,
        "status": job.status,
        "attempts": job.attempts,
        "payload": _safe_json(job.payload),
        "result": _safe_json(job.result),
        "error": job.error,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
    }


def _safe_json(value: str | None) -> dict | str | None:
    if not value:
        return None
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return value


def claim_next_job(db: Session) -> Job | None:
    """Atomically take the next due job (single-writer SQLite friendly)."""
    now = datetime.now(timezone.utc)
    job = (
        db.execute(
            select(Job)
            .where(Job.status == JobStatus.PENDING.value, Job.run_after <= now)
            .order_by(Job.priority.asc(), Job.id.asc())
            .limit(1)
        )
        .scalars()
        .first()
    )
    if job is None:
        return None
    job.status = JobStatus.RUNNING.value
    job.attempts += 1
    job.started_at = now
    db.flush()
    return job


def finish_job(db: Session, job: Job, result: dict | None = None) -> Job:
    job.status = JobStatus.SUCCEEDED.value
    job.result = json.dumps(result or {}, default=str)[:20000]
    job.finished_at = datetime.now(timezone.utc)
    db.flush()
    publish({"type": "job.finished", "job": job_summary(job)})
    return job


def fail_job(db: Session, job: Job, error: str) -> Job:
    settings = get_settings()
    job.error = error[:2000]
    if job.attempts >= job.max_attempts:
        job.status = JobStatus.FAILED.value
        job.finished_at = datetime.now(timezone.utc)
    else:
        job.status = JobStatus.PENDING.value
        job.run_after = datetime.now(timezone.utc) + timedelta(
            seconds=settings.job_retry_delay_seconds * job.attempts
        )
    db.flush()
    publish({"type": "job.retry" if job.status == "pending" else "job.failed", "job": job_summary(job)})
    return job


async def run_job(job_id: int) -> None:
    """Execute one job by id, recording success or scheduling a retry."""
    with session_scope() as db:
        job = db.get(Job, job_id)
        if job is None or job.status != JobStatus.RUNNING.value:
            return
        handler = _handlers.get(job.kind)
        if handler is None:
            # Retrying cannot register a handler, so fail terminally instead of
            # burning attempts on backoff delays.
            job.attempts = max(job.attempts, job.max_attempts)
            fail_job(db, job, f"No handler registered for {job.kind}")
            return
        payload = _safe_json(job.payload) or {}
        if not isinstance(payload, dict):
            payload = {}
        try:
            result = await handler(job, payload)
        except Exception as exc:  # noqa: BLE001 - the queue must survive handler bugs
            log.exception("job %s (%s) failed", job.id, job.kind)
            fail_job(db, job, str(exc))
            return
        finish_job(db, job, result)


class WorkerPool:
    """N asyncio loops polling the jobs table."""

    def __init__(self, concurrency: int | None = None, poll_seconds: float = 1.0):
        settings = get_settings()
        self.concurrency = concurrency or settings.worker_concurrency
        self.poll_seconds = poll_seconds
        self._tasks: list[asyncio.Task] = []
        self._running = False
        self._current: set[int] = set()

    async def _loop(self) -> None:
        while self._running:
            job_id = None
            with session_scope() as db:
                job = claim_next_job(db)
                if job is not None:
                    job_id = job.id
                    publish({"type": "job.started", "job": job_summary(job)})
            if job_id is None:
                await asyncio.sleep(self.poll_seconds)
                continue
            self._current.add(job_id)
            try:
                await run_job(job_id)
            finally:
                self._current.discard(job_id)

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._tasks = [asyncio.create_task(self._loop()) for _ in range(self.concurrency)]
        log.info("worker pool started (%s workers)", self.concurrency)

    async def stop(self) -> None:
        self._running = False
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    async def drain(self) -> None:
        """Run until no pending jobs remain (tests and the CLI use this)."""
        while True:
            with session_scope() as db:
                job = claim_next_job(db)
                if job is None:
                    return
                job_id = job.id
            await run_job(job_id)


worker_pool = WorkerPool()

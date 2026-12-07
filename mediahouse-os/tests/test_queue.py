"""Persistent job queue: claiming, retries with backoff and the API surface."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Job, JobStatus
from app.services import queue


@pytest.fixture()
def isolated_handlers():
    """Swap the registry so tests never touch the real pipeline handlers."""
    saved = dict(queue._handlers)
    queue._handlers.clear()
    yield queue._handlers
    queue._handlers.clear()
    queue._handlers.update(saved)


def test_enqueue_creates_a_pending_job(db):
    job = queue.enqueue(db, "scrape", {"city": "Pune", "limit": 5}, priority=10)
    db.flush()

    assert job.id is not None
    assert job.status == JobStatus.PENDING.value
    assert job.priority == 10
    assert job.attempts == 0
    summary = queue.job_summary(job)
    assert summary["payload"] == {"city": "Pune", "limit": 5}


def test_claim_respects_priority_and_due_time(db):
    later = queue.enqueue(db, "scrape", {}, run_after=datetime.now(timezone.utc) + timedelta(hours=1))
    low = queue.enqueue(db, "scrape", {}, priority=200)
    high = queue.enqueue(db, "scrape", {}, priority=5)
    db.flush()

    first = queue.claim_next_job(db)
    assert first.id == high.id
    assert first.status == JobStatus.RUNNING.value
    assert first.attempts == 1

    second = queue.claim_next_job(db)
    assert second.id == low.id

    # The scheduled job is not due yet.
    assert queue.claim_next_job(db) is None
    assert later.status == JobStatus.PENDING.value


async def test_run_job_records_the_result(isolated_handlers):
    async def handler(job, payload):
        return {"scraped": payload.get("limit", 0)}

    isolated_handlers["scrape"] = handler
    with session_scope() as db:
        job_id = queue.enqueue(db, "scrape", {"limit": 7}).id

    with session_scope() as db:
        claimed_id = queue.claim_next_job(db).id
    await queue.run_job(claimed_id)

    with session_scope() as db:
        refreshed = db.get(Job, job_id)
        assert refreshed.status == JobStatus.SUCCEEDED.value
        assert refreshed.result == '{"scraped": 7}'
        assert refreshed.finished_at is not None


async def test_failing_job_is_retried_then_failed(isolated_handlers):
    calls = {"n": 0}

    async def flaky(job, payload):
        calls["n"] += 1
        raise RuntimeError("upstream blocked")

    isolated_handlers["scrape"] = flaky
    with session_scope() as db:
        job_id = queue.enqueue(db, "scrape", {}, max_attempts=2).id

    for _ in range(2):
        with session_scope() as db:
            job = db.get(Job, job_id)
            # Retries schedule a backoff; make it due so the next claim takes it.
            job.run_after = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.flush()  # sessions run with autoflush off
            claimed_id = queue.claim_next_job(db).id
        await queue.run_job(claimed_id)

    with session_scope() as db:
        final = db.get(Job, job_id)
        assert calls["n"] == 2
        assert final.status == JobStatus.FAILED.value
        assert "upstream blocked" in final.error


async def test_missing_handler_fails_the_job_immediately(isolated_handlers):
    with session_scope() as db:
        job_id = queue.enqueue(db, "unknown_kind", {}).id
    with session_scope() as db:
        claimed_id = queue.claim_next_job(db).id

    await queue.run_job(claimed_id)

    with session_scope() as db:
        refreshed = db.get(Job, job_id)
        assert refreshed.status == JobStatus.FAILED.value
        assert "No handler registered" in refreshed.error


async def test_worker_pool_drains_pending_jobs(isolated_handlers):
    seen: list[int] = []

    async def handler(job, payload):
        seen.append(job.id)
        return {"ok": True}

    isolated_handlers["scrape"] = handler
    with session_scope() as db:
        for _ in range(3):
            queue.enqueue(db, "scrape", {})

    await queue.worker_pool.drain()

    with session_scope() as db:
        remaining = (
            db.execute(select(Job).where(Job.status == JobStatus.PENDING.value)).scalars().all()
        )
    assert remaining == []
    assert len(seen) == 3


def test_publish_records_events_for_sse(db):
    events = queue.get_events_queue()
    while not events.empty():
        events.get_nowait()

    queue.publish({"type": "job.created", "job": {"id": 1}})

    assert events.qsize() == 1
    event = events.get_nowait()
    assert event["type"] == "job.created"
    assert "at" in event

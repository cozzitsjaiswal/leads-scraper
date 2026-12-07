"""The background worker: one queue drain, then wait for the right moment.

The loop is deliberately boring. It never sleeps for a fixed two seconds and
hopes; it computes *why* it cannot send and sleeps until that changes:

* outside business hours -> sleep until 10:00 IST,
* daily cap reached      -> sleep until tomorrow's window,
* pacing gap             -> sleep the remaining seconds.

That is also what makes the worker cheap: an idle engine wakes a few times a
minute, and an engine with nothing to do wakes up tomorrow.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from .config import get_settings
from .db import init_db, session_scope
from .models import Message, MessageStatus
from .safety import (
    is_within_business_hours,
    next_business_window_start,
    pacing_delay,
    sends_today,
    today_cap,
)
from sqlalchemy import select

log = logging.getLogger("wa.worker")


def _idle_seconds() -> float:
    """How long to sleep before looking again. Capped so new work is noticed."""
    settings = get_settings()
    return max(1.0, min(float(settings.worker_poll_seconds), 30.0))


def plan_wait(db) -> tuple[float, str]:
    """Decide how long to sleep and why. Pure-ish: no side effects."""
    settings = get_settings()

    queued = db.execute(
        select(Message.id)
        .where(
            Message.direction == "outbound",
            Message.status == MessageStatus.QUEUED.value,
        )
        .limit(1)
    ).first()
    if queued is None:
        return _idle_seconds(), "queue_empty"

    if not is_within_business_hours():
        target = next_business_window_start()
        seconds = (target - datetime.now(timezone.utc)).total_seconds()
        return max(5.0, min(seconds, 3600.0)), "outside_hours"

    cap = today_cap(db)
    used = sends_today(db)
    if used >= cap:
        target = next_business_window_start()
        seconds = (target - datetime.now(timezone.utc)).total_seconds()
        return max(30.0, min(seconds, 3600.0)), "daily_cap"

    gap = pacing_delay(db)
    if gap > 0:
        return max(1.0, gap), "pacing"

    return 0.0, "ready"


async def run_once() -> dict:
    """One drain. Returns the drain summary plus the next planned wait."""
    from .service import drain_queue
    from .transports import get_adapter

    with session_scope() as db:
        adapter = get_adapter()
        summary = await drain_queue(db, adapter=adapter)
        wait, reason = plan_wait(db)
        summary["next_wait_seconds"] = round(wait, 1)
        summary["next_reason"] = reason
        summary["mode"] = "live" if get_settings().live else "dry_run"
        return summary


async def worker_loop(stop_event: asyncio.Event | None = None) -> None:
    """Drain, then sleep for the computed time. Never exits on a single error."""
    settings = get_settings()
    if not settings.worker_enabled:
        log.info("worker disabled by configuration")
        return

    log.info(
        "worker started (mode=%s, transport=%s, cap=%s/day)",
        settings.send_mode,
        settings.transport,
        today_cap_safe(),
    )
    while True:
        try:
            summary = await run_once()
            if summary.get("sent") or summary.get("failed"):
                log.info(
                    "drained: sent=%s failed=%s deferred=%s next=%ss (%s)",
                    summary["sent"],
                    summary["failed"],
                    summary["deferred"],
                    summary["next_wait_seconds"],
                    summary["next_reason"],
                )
            wait = float(summary.get("next_wait_seconds") or _idle_seconds())
        except asyncio.CancelledError:
            log.info("worker cancelled")
            raise
        except Exception:  # noqa: BLE001 - a bad row must not kill the loop
            log.exception("worker iteration failed; retrying shortly")
            wait = 10.0

        if stop_event is not None:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=wait)
                log.info("worker stop requested")
                return
            except asyncio.TimeoutError:
                continue
        await asyncio.sleep(wait)


def today_cap_safe() -> int:
    """Cap for logging at startup, without opening a second session."""
    try:
        with session_scope() as db:
            return today_cap(db)
    except Exception:  # noqa: BLE001
        return 0


def bootstrap() -> None:
    init_db()
    log.info("database ready")

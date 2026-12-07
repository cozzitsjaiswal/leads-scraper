"""ASGI entrypoint: hydrate stored settings, start the worker, serve the app."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager

from .api import app
from .config import get_settings
from .db import init_db, session_scope
from .models import Setting
from .worker import worker_loop

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
)
log = logging.getLogger("wa.main")

# Settings the operator can change from the dashboard. They live in the DB so a
# restart does not silently undo a deliberate choice.
OVERRIDABLE = ("send_mode", "approval_mode", "business_hours_start", "business_hours_end")


def apply_stored_settings() -> None:
    """Load runtime overrides from the DB onto the settings object."""
    settings = get_settings()
    with session_scope() as db:
        for key in OVERRIDABLE:
            row = db.get(Setting, key)
            if row is None or row.value == "":
                continue
            value: object = row.value
            if key in ("business_hours_start", "business_hours_end"):
                try:
                    value = int(row.value)
                except ValueError:
                    continue
            elif key == "send_mode" and row.value not in ("dry_run", "live"):
                continue
            elif key == "approval_mode" and row.value not in ("manual", "auto"):
                continue
            setattr(settings, key, value)
            log.info("applied stored setting %s=%s", key, value)


@asynccontextmanager
async def lifespan(_app):
    settings = get_settings()
    init_db()
    apply_stored_settings()
    if not settings.api_token:
        log.warning(
            "API_TOKEN is empty: the dashboard and API will refuse every request "
            "until one is set in .env"
        )
    log.info(
        "starting in %s mode (transport=%s, hours %02d:00-%02d:00 %s)",
        settings.send_mode.upper(),
        settings.transport,
        settings.business_hours_start,
        settings.business_hours_end,
        settings.business_timezone,
    )

    stop_event = asyncio.Event()
    task: asyncio.Task | None = None
    if settings.worker_enabled:
        task = asyncio.create_task(worker_loop(stop_event))
    try:
        yield
    finally:
        stop_event.set()
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


app.router.lifespan_context = lifespan

"""Media House OS application entrypoint.

One FastAPI process serves everything: the REST API, the live event stream, the
generated client previews and the single-page Command Center. There is no
external service in the request path.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .api import load_persisted_settings, router as api_router
from .config import BASE_DIR, get_settings
from .db import init_db, session_scope
from .services import previews, queue
from .services.handlers import register_all
from .services.queue import get_events_queue, worker_pool

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
)
log = logging.getLogger("mediahouse")

TEMPLATES_DIR = BASE_DIR / "app" / "templates"
DASHBOARD = TEMPLATES_DIR / "dashboard.html"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    settings.ensure_dirs()
    init_db()
    register_all()
    with session_scope() as db:
        applied = load_persisted_settings(db)
        if applied:
            log.info("applied %s persisted setting(s)", len(applied))

    await worker_pool.start()
    log.info(
        "%s ready | dry_run_email=%s dry_run_calls=%s llm=%s voice=%s",
        settings.app_name,
        settings.dry_run_email,
        settings.dry_run_calls,
        settings.llm_provider,
        settings.voice_mode,
    )
    try:
        yield
    finally:
        await worker_pool.stop()
        log.info("worker pool stopped")


app = FastAPI(
    title="Media House OS",
    version="1.0.0",
    description="Self-hosted autonomous agency platform: leads, email, calls, previews.",
    lifespan=lifespan,
)

app.include_router(api_router)


def _previews_root() -> Path:
    """Where generated previews actually land on disk."""
    return Path(get_settings().previews_dir) / "previews"


@app.get("/api/events/stream")
async def event_stream(request: Request) -> StreamingResponse:
    """Server-sent events: job lifecycle plus pipeline changes, live."""
    queue = get_events_queue()

    async def generator():
        yield f"data: {json.dumps({'type': 'hello', 'ok': True})}\n\n"
        while True:
            if await request.is_disconnected():
                break
            try:
                event = await asyncio.wait_for(queue.get(), timeout=15.0)
            except asyncio.TimeoutError:
                yield ": keep-alive\n\n"
                continue
            yield f"data: {json.dumps(event, default=str)}\n\n"

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/", response_class=HTMLResponse)
def dashboard() -> HTMLResponse:
    if not DASHBOARD.exists():  # pragma: no cover - packaging mistake
        return HTMLResponse("<h1>Media House OS</h1><p>Dashboard template missing.</p>", status_code=500)
    return HTMLResponse(DASHBOARD.read_text(encoding="utf-8"))


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    # 204 must carry no body at all: a JSON body here makes uvicorn abort the
    # connection with "Response content longer than Content-Length".
    return Response(status_code=204)


@app.get("/previews/{slug}/", include_in_schema=False)
def preview_page(slug: str, request: Request):
    """Serve one generated client site (trailing slash form).

    This is the funnel's only real engagement signal, so the open is recorded
    before the file is served. Failures are logged and swallowed: a database
    hiccup must never show the prospect a broken page.
    """
    target = _previews_root() / slug / "index.html"
    if not target.exists():
        return HTMLResponse("<h1>Preview not found</h1>", status_code=404)

    _log_preview_open(slug, request)
    return _no_cache(FileResponse(target, media_type="text/html"))


def _no_cache(response: Response) -> Response:
    # A cached preview would hide every open after the first one.
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


def _log_preview_open(slug: str, request: Request) -> None:
    """Record a preview open via its own session, so the page render stays
    independent of any request-scoped transaction."""
    if request.headers.get("purpose") == "prefetch":
        return  # a browser prefetch is not a read
    try:
        with session_scope() as db:
            view, job = previews.register_view(
                db, slug, source=request.query_params.get("src", "")[:60]
            )
            if view is None:
                return
            payload = {
                "type": "preview.viewed",
                "slug": view.slug,
                "lead_id": view.lead_id,
                "views": view.view_count,
                "follow_up_job": job.id if job else None,
            }
        queue.publish(payload)
    except Exception:  # noqa: BLE001 - never break the page over telemetry
        log.exception("could not record preview open for %s", slug)


def mount_previews() -> None:
    """Static mount so asset-relative requests inside a preview still work.

    Mounted last on purpose: routes are matched in registration order, so
    ``/previews/{slug}/`` above still reaches the handler that records opens
    while assets and nested files fall through to the static mount here.

    Caveat: a request without the trailing slash (``/previews/x``) is answered
    by the mount's own redirect and therefore not counted as a view.
    """
    root = _previews_root()
    root.mkdir(parents=True, exist_ok=True)
    app.mount("/previews", StaticFiles(directory=str(root), html=True), name="previews")


mount_previews()

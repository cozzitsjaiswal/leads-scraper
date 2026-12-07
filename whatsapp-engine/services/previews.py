"""Preview opens: the only engagement signal the free-homepage offer produces.

A prospect opening ``/previews/<slug>`` is the closest thing this funnel has to
"they looked". Before this module that hit went straight to ``StaticFiles`` and
vanished, so the whole preview-for-free hook was silent: the owner could send
hundreds of previews and never learn that one was read.

Recording is deliberately cheap and idempotent-ish. Browsers re-request the page
(back button, reload, prefetch), so the row is per slug and the counter moves
instead of a row per request. A follow-up job is queued once per preview: the
second job would only tell the owner what the first one did.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import GeneratedSite, Job, JobKind, SiteView
from .queue import enqueue

log = logging.getLogger("mediahouse.previews")

# How far ahead a view-triggered follow-up is pushed. The drip's normal spacing
# is 7 days; a prospect who just opened the page is warm now, not next week.
VIEW_FOLLOW_UP_DELAY_DAYS = 2


def record_view(db: Session, slug: str, *, source: str = "") -> SiteView | None:
    """Upsert the view row for this slug.

    Callers only reach this after the preview file exists (the route 404s
    first), so a missing ``GeneratedSite`` row is not a probe: it is a preview
    whose row was deleted. The open is still recorded, just without a lead to
    follow up with.
    """
    slug = (slug or "").strip()
    if not slug:
        return None

    site = db.execute(select(GeneratedSite).where(GeneratedSite.slug == slug)).scalars().first()

    now = datetime.now(timezone.utc)
    view = db.execute(select(SiteView).where(SiteView.slug == slug)).scalars().first()
    if view is None:
        view = SiteView(
            slug=slug,
            site_id=site.id if site else None,
            lead_id=site.lead_id if site else None,
            first_view_at=now,
            last_view_at=now,
            view_count=1,
            source=source[:60],
        )
        db.add(view)
        db.flush()
        return view

    view.view_count += 1
    view.last_view_at = now
    # A preview regenerated for a different lead keeps the row pointing at the
    # current owner of the slug.
    if site is not None:
        view.site_id = site.id
        view.lead_id = site.lead_id
    db.flush()
    return view


def should_queue_follow_up(view: SiteView) -> bool:
    """First open only, and only when there is a lead worth following up."""
    return view.view_count == 1 and view.followup_job_id is None and view.lead_id is not None


def queue_follow_up(db: Session, view: SiteView) -> Job | None:
    """Queue one accelerated follow-up for the lead who opened this preview."""
    if not should_queue_follow_up(view):
        return None

    site = db.execute(select(GeneratedSite).where(GeneratedSite.id == view.site_id)).scalars().first()
    job = enqueue(
        db,
        JobKind.VIEWED_FOLLOW_UP,
        {
            "lead_id": view.lead_id,
            "slug": view.slug,
            "url": site.url_path if site else f"/previews/{view.slug}/",
        },
        priority=10,  # ahead of the bulk drip: this lead is actually reading
        run_after=datetime.now(timezone.utc),
    )
    view.followup_job_id = job.id
    db.flush()
    log.info("preview %s opened by lead %s: follow-up job %s queued", view.slug, view.lead_id, job.id)
    return job


def register_view(db: Session, slug: str, *, source: str = "") -> tuple[SiteView | None, Job | None]:
    """Record the open and queue the follow-up in one call."""
    view = record_view(db, slug, source=source)
    if view is None:
        return None, None
    return view, queue_follow_up(db, view)


def views_for_lead(db: Session, lead_id: int) -> list[SiteView]:
    return list(
        db.execute(select(SiteView).where(SiteView.lead_id == lead_id)).scalars().all()
    )

"""REST API for the Command Center.

All endpoints are same-origin and local-only by default; there is no public
auth because the app is meant to run on the owner's own machine or private VM.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .db import get_session_factory, session_scope
from .models import (
    CallLog,
    GeneratedSite,
    Job,
    JobStatus,
    Lead,
    LeadStatus,
    OutreachEmail,
    EmailStatus,
    SiteView,
)
from .services import crm, queue
from .services.commander import parse as parse_command
from .services.emailer import verify_email
from .services.scoring import score_lead, tier
from .safety import Blocked, assert_can_call, assert_can_email, normalize_email

log = logging.getLogger("mediahouse.api")

router = APIRouter(prefix="/api")


def get_db():
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


# --- Schemas ----------------------------------------------------------------


class LeadIn(BaseModel):
    business_name: str = Field(min_length=1, max_length=200)
    category: str = ""
    city: str = ""
    email: str = ""
    phone: str = ""
    website: str = ""
    instagram: str = ""
    notes: str = ""


class LeadOut(BaseModel):
    id: int
    business_name: str
    category: str
    city: str
    email: str
    phone: str
    whatsapp: str
    website: str
    instagram: str
    status: str
    language: str
    score: int
    tier: str
    score_reason: str
    website_gaps: list[str]
    has_website: bool
    opted_out: bool
    do_not_call: bool
    created_at: datetime | None = None


def lead_out(lead: Lead) -> LeadOut:
    return LeadOut(
        id=lead.id,
        business_name=lead.business_name,
        category=lead.category,
        city=lead.city,
        email=lead.email,
        phone=lead.phone,
        whatsapp=lead.whatsapp,
        website=lead.website,
        instagram=lead.instagram,
        status=lead.status,
        language=lead.language,
        score=lead.score,
        tier=tier(lead.score),
        score_reason=lead.score_reason,
        website_gaps=[gap for gap in (lead.website_gaps or "").split(",") if gap],
        has_website=lead.has_website,
        opted_out=lead.opted_out,
        do_not_call=lead.do_not_call,
        created_at=lead.created_at,
    )


class CommandIn(BaseModel):
    command: str = Field(min_length=2)
    execute: bool = True


class SettingsIn(BaseModel):
    dry_run_email: bool | None = None
    dry_run_calls: bool | None = None
    daily_email_cap: int | None = None
    per_domain_email_cap: int | None = None
    voice_mode: str | None = None
    llm_provider: str | None = None
    stt_provider: str | None = None
    tts_provider: str | None = None


# --- Health -----------------------------------------------------------------


@router.get("/health")
def health(db: Session = Depends(get_db)) -> dict:
    counts = {
        "leads": int(db.execute(select(func.count(Lead.id))).scalar_one() or 0),
        "emails": int(db.execute(select(func.count(OutreachEmail.id))).scalar_one() or 0),
        "calls": int(db.execute(select(func.count(CallLog.id))).scalar_one() or 0),
        "sites": int(db.execute(select(func.count(GeneratedSite.id))).scalar_one() or 0),
        "jobs": int(db.execute(select(func.count(Job.id))).scalar_one() or 0),
        "pending_jobs": int(
            db.execute(select(func.count(Job.id)).where(Job.status == JobStatus.PENDING.value)).scalar_one()
            or 0
        ),
    }
    return {"status": "ok", "counts": counts, "time": datetime.now(timezone.utc).isoformat()}


# --- Leads ------------------------------------------------------------------


@router.get("/leads")
def list_leads(
    city: str = "",
    category: str = "",
    status: str = "",
    min_score: int = 0,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
) -> dict:
    rows, total = crm.list_leads(
        db, city=city, category=category, status=status, min_score=min_score, limit=limit, offset=offset
    )
    return {"total": total, "items": [lead_out(lead).model_dump() for lead in rows]}


@router.post("/leads", status_code=201)
def create_lead(payload: LeadIn, db: Session = Depends(get_db)) -> dict:
    from .scrapers.base import RawLead
    from .safety import is_medical

    if is_medical(payload.business_name, payload.category):
        raise HTTPException(400, "Medical businesses are excluded by policy")

    lead = crm.get_or_create_manual_lead(
        db,
        business_name=payload.business_name,
        category=payload.category,
        city=payload.city,
        email=payload.email,
        phone=payload.phone,
        website=payload.website,
        instagram=payload.instagram,
        source="manual",
    )
    if payload.notes:
        lead.notes = payload.notes
    db.commit()
    db.refresh(lead)
    return lead_out(lead).model_dump()


@router.get("/leads/{lead_id}")
def get_lead(lead_id: int, db: Session = Depends(get_db)) -> dict:
    lead = db.get(Lead, lead_id)
    if lead is None:
        raise HTTPException(404, "Lead not found")
    emails = (
        db.execute(select(OutreachEmail).where(OutreachEmail.lead_id == lead_id).order_by(OutreachEmail.id.desc()))
        .scalars()
        .all()
    )
    calls = (
        db.execute(select(CallLog).where(CallLog.lead_id == lead_id).order_by(CallLog.id.desc()))
        .scalars()
        .all()
    )
    sites = db.execute(select(GeneratedSite).where(GeneratedSite.lead_id == lead_id)).scalars().all()
    return {
        "lead": lead_out(lead).model_dump(),
        "emails": [
            {
                "id": row.id,
                "step": row.step,
                "subject": row.subject,
                "status": row.status,
                "dry_run": row.dry_run,
                "sent_at": row.sent_at,
            }
            for row in emails
        ],
        "calls": [
            {
                "id": row.id,
                "outcome": row.outcome,
                "objection": row.objection,
                "language": row.language,
                "transcript": json.loads(row.transcript) if row.transcript else [],
                "summary": json.loads(row.summary) if row.summary else {},
                "created_at": row.created_at,
            }
            for row in calls
        ],
        "sites": [{"slug": row.slug, "url": row.url_path} for row in sites],
    }


@router.post("/leads/{lead_id}/opt-out")
def opt_out_lead(lead_id: int, channel: str = "all", db: Session = Depends(get_db)) -> dict:
    lead = db.get(Lead, lead_id)
    if lead is None:
        raise HTTPException(404, "Lead not found")
    crm.suppress_lead(db, lead, channel=channel, reason="manual")
    db.commit()
    return {"ok": True, "lead_id": lead_id, "channel": channel}


@router.post("/leads/{lead_id}/score")
def rescore_lead(lead_id: int, db: Session = Depends(get_db)) -> dict:
    lead = db.get(Lead, lead_id)
    if lead is None:
        raise HTTPException(404, "Lead not found")
    lead.score, lead.score_reason = score_lead(lead)
    db.commit()
    return {"lead_id": lead_id, "score": lead.score, "tier": tier(lead.score), "reason": lead.score_reason}


@router.post("/leads/{lead_id}/verify-email")
def verify_lead_email(lead_id: int, db: Session = Depends(get_db)) -> dict:
    lead = db.get(Lead, lead_id)
    if lead is None:
        raise HTTPException(404, "Lead not found")
    result = verify_email(lead.email)
    return {
        "email": result.email,
        "ok": result.ok,
        "syntax_ok": result.syntax_ok,
        "domain_ok": result.domain_ok,
        "mx_records": result.mx_records,
        "reason": result.reason,
    }


# --- Jobs -------------------------------------------------------------------


@router.get("/jobs")
def list_jobs(
    status: str = "", limit: int = Query(50, ge=1, le=200), db: Session = Depends(get_db)
) -> dict:
    query = select(Job).order_by(Job.id.desc()).limit(limit)
    if status:
        query = query.where(Job.status == status)
    rows = db.execute(query).scalars().all()
    return {"items": [queue.job_summary(job) for job in rows]}


@router.post("/jobs", status_code=201)
def create_job(kind: str, payload: dict | None = None, db: Session = Depends(get_db)) -> dict:
    from .models import JobKind

    valid = {item.value for item in JobKind}
    if kind not in valid:
        raise HTTPException(400, f"Unknown job kind. Use one of: {sorted(valid)}")
    job = queue.enqueue(db, kind, payload or {})
    db.commit()
    return queue.job_summary(job)


@router.get("/jobs/{job_id}")
def get_job(job_id: int, db: Session = Depends(get_db)) -> dict:
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    return queue.job_summary(job)


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: int, db: Session = Depends(get_db)) -> dict:
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    if job.status == JobStatus.PENDING.value:
        job.status = JobStatus.CANCELLED.value
        job.finished_at = datetime.now(timezone.utc)
        db.commit()
    return queue.job_summary(job)


# --- Commander --------------------------------------------------------------


@router.post("/command")
def run_command(payload: CommandIn, db: Session = Depends(get_db)) -> dict:
    """Parse a chat instruction and (optionally) enqueue the whole pipeline."""
    plan = parse_command(payload.command)
    created: list[dict] = []

    if payload.execute:
        previous: int | None = None
        for planned in plan.jobs:
            job = queue.enqueue(db, planned.kind, planned.payload, parent_id=previous)
            previous = job.id
            created.append(queue.job_summary(job))
        db.commit()

    return {"plan": plan.as_dict(), "jobs": created}


@router.post("/command/preview")
def preview_command(payload: CommandIn) -> dict:
    return parse_command(payload.command).as_dict()


# --- Campaigns --------------------------------------------------------------


class CampaignIn(BaseModel):
    limit: int = 20
    city: str = ""
    category: str = ""
    live: bool | None = None


@router.post("/campaigns/email")
def start_email_campaign(payload: CampaignIn, db: Session = Depends(get_db)) -> dict:
    job = queue.enqueue(
        db,
        "email_campaign",
        {"limit": payload.limit, "city": payload.city, "category": payload.category, "live": payload.live},
    )
    db.commit()
    return queue.job_summary(job)


@router.post("/campaigns/call")
def start_call_campaign(payload: CampaignIn, db: Session = Depends(get_db)) -> dict:
    job = queue.enqueue(
        db,
        "call_campaign",
        {"limit": payload.limit, "city": payload.city, "category": payload.category, "live": payload.live},
    )
    db.commit()
    return queue.job_summary(job)


@router.get("/campaigns/stats")
def campaign_stats(db: Session = Depends(get_db)) -> dict:
    email_rows = db.execute(select(OutreachEmail.status, func.count(OutreachEmail.id)).group_by(OutreachEmail.status)).all()
    call_rows = db.execute(select(CallLog.outcome, func.count(CallLog.id)).group_by(CallLog.outcome)).all()
    lead_rows = db.execute(select(Lead.status, func.count(Lead.id)).group_by(Lead.status)).all()
    return {
        "emails": {status: count for status, count in email_rows},
        "calls": {outcome: count for outcome, count in call_rows},
        "leads": {status: count for status, count in lead_rows},
    }


# --- Calls / voice ----------------------------------------------------------


class CallStartIn(BaseModel):
    lead_id: int
    language: str | None = None


class CallTurnIn(BaseModel):
    session_id: str
    text: str


@router.post("/calls/start")
def start_call(payload: CallStartIn, db: Session = Depends(get_db)) -> dict:
    """Open a browser test call for one lead and return the agent's first line."""
    from .config import get_settings
    from .voice.session import SESSIONS, open_session

    settings = get_settings()
    lead = db.get(Lead, payload.lead_id)
    if lead is None:
        raise HTTPException(404, "Lead not found")
    try:
        assert_can_call(db, lead, live=not settings.dry_run_calls)
    except Blocked as blocked:
        raise HTTPException(403, f"{blocked.reason}: {blocked.detail}") from blocked

    session = open_session(lead, language=payload.language or lead.language)
    first = session.conversation.opening()
    return {
        "session_id": session.id,
        "lead_id": lead.id,
        "language": session.conversation.language,
        "stage": first.stage.value,
        "say": first.say,
        # This endpoint always runs the in-browser session, whatever the saved
        # voice_mode says, so report what actually happened.
        "mode": "browser",
        "configured_mode": settings.voice_mode,
        "live_connected": False,
        "dry_run": settings.dry_run_calls,
    }


@router.post("/calls/turn")
def call_turn(payload: CallTurnIn, db: Session = Depends(get_db)) -> dict:
    """Feed one customer utterance; returns the agent reply and call state."""
    from .voice.session import SESSIONS, finish_session

    session = SESSIONS.get(payload.session_id)
    if session is None:
        raise HTTPException(404, "Call session not found or expired")

    result = session.conversation.handle_customer(payload.text)
    response = {"session_id": session.id, **result.as_dict()}
    if result.done:
        log = finish_session(db, session)
        response["call_log_id"] = log.id
        db.commit()
    return response


@router.post("/calls/hangup")
def hangup_call(payload: CallTurnIn, db: Session = Depends(get_db)) -> dict:
    from .voice.session import SESSIONS, finish_session

    session = SESSIONS.get(payload.session_id)
    if session is None:
        raise HTTPException(404, "Call session not found or expired")
    session.conversation.hangup()
    log = finish_session(db, session)
    db.commit()
    return {"session_id": session.id, "outcome": log.outcome, "call_log_id": log.id}


@router.get("/calls")
def list_calls(limit: int = Query(25, ge=1, le=200), db: Session = Depends(get_db)) -> dict:
    rows = db.execute(select(CallLog).order_by(CallLog.id.desc()).limit(limit)).scalars().all()
    return {
        "items": [
            {
                "id": row.id,
                "lead_id": row.lead_id,
                "to_number": row.to_number,
                "language": row.language,
                "outcome": row.outcome,
                "objection": row.objection,
                "dry_run": row.dry_run,
                "transcript": json.loads(row.transcript) if row.transcript else [],
                "summary": json.loads(row.summary) if row.summary else {},
                "created_at": row.created_at,
            }
            for row in rows
        ]
    }


@router.get("/voice/status")
def voice_status() -> dict:
    from .voice.providers import provider_status

    return provider_status()


# --- Preview sites ----------------------------------------------------------


@router.get("/sites")
def list_sites(limit: int = Query(50, ge=1, le=200), db: Session = Depends(get_db)) -> dict:
    rows = (
        db.execute(select(GeneratedSite).order_by(GeneratedSite.id.desc()).limit(limit))
        .scalars()
        .all()
    )
    slugs = [row.slug for row in rows]
    views = (
        {
            view.slug: view
            for view in db.execute(select(SiteView).where(SiteView.slug.in_(slugs))).scalars().all()
        }
        if slugs
        else {}
    )
    return {
        "items": [
            {
                "id": row.id,
                "slug": row.slug,
                "business_name": row.business_name,
                "language": row.language,
                "url": row.url_path,
                "lead_id": row.lead_id,
                "created_at": row.created_at,
                "views": views[row.slug].view_count if row.slug in views else 0,
                "first_view_at": views[row.slug].first_view_at if row.slug in views else None,
                "last_view_at": views[row.slug].last_view_at if row.slug in views else None,
                "follow_up_job_id": views[row.slug].followup_job_id if row.slug in views else None,
            }
            for row in rows
        ]
    }


@router.get("/sites/{slug}/views")
def site_views(slug: str, db: Session = Depends(get_db)) -> dict:
    """Open history for one preview: the proof that the offer was seen."""
    view = db.execute(select(SiteView).where(SiteView.slug == slug)).scalars().first()
    if view is None:
        return {"slug": slug, "views": 0, "lead_id": None, "follow_up_job_id": None}
    return {
        "slug": view.slug,
        "views": view.view_count,
        "lead_id": view.lead_id,
        "first_view_at": view.first_view_at,
        "last_view_at": view.last_view_at,
        "follow_up_job_id": view.followup_job_id,
    }


@router.post("/sites")
def generate_sites(payload: CampaignIn, db: Session = Depends(get_db)) -> dict:
    job = queue.enqueue(
        db,
        "generate_site",
        {"limit": payload.limit, "city": payload.city, "category": payload.category},
    )
    db.commit()
    return queue.job_summary(job)


@router.post("/sites/lead/{lead_id}")
def generate_site_for_lead(lead_id: int, language: str = "", db: Session = Depends(get_db)) -> dict:
    """Build a preview synchronously so the owner gets a link immediately."""
    from .config import get_settings
    from .services.site_factory import spec_from_lead, write_site

    settings = get_settings()
    lead = db.get(Lead, lead_id)
    if lead is None:
        raise HTTPException(404, "Lead not found")

    spec = spec_from_lead(lead, language=language or None)
    slug, path = write_site(spec, settings.previews_dir)
    existing = db.execute(select(GeneratedSite).where(GeneratedSite.slug == slug)).scalars().first()
    if existing:
        existing.file_path = path
        existing.lead_id = lead.id
        site = existing
    else:
        site = GeneratedSite(
            lead_id=lead.id,
            slug=slug,
            business_name=spec.business_name,
            language=spec.primary_language,
            html="",
            file_path=path,
            url_path=f"/previews/{slug}/",
        )
        db.add(site)
    db.commit()
    return {"slug": slug, "url": site.url_path, "language": spec.primary_language}


# --- Settings ---------------------------------------------------------------


@router.get("/settings")
def read_settings() -> dict:
    from .config import get_settings

    settings = get_settings()
    return {
        "dry_run_email": settings.dry_run_email,
        "dry_run_calls": settings.dry_run_calls,
        "daily_email_cap": settings.daily_email_cap,
        "per_domain_email_cap": settings.per_domain_email_cap,
        "min_seconds_between_emails": settings.min_seconds_between_emails,
        "skip_medical": settings.skip_medical,
        "owner_name": settings.owner_name,
        "agency_name": settings.agency_name,
        "owner_whatsapp": settings.owner_whatsapp,
        "website_offer_price": settings.website_offer_price,
        "voice_mode": settings.voice_mode,
        "stt_provider": settings.stt_provider,
        "tts_provider": settings.tts_provider,
        "llm_provider": settings.llm_provider,
        "smtp_configured": bool(settings.smtp_host and settings.smtp_user),
        "imap_configured": bool(settings.imap_host and settings.imap_user),
        "sip_configured": bool(settings.sip_trunk_host),
        "live_scraping": settings.enable_live_scraping,
    }


@router.post("/settings")
def update_settings(payload: SettingsIn, db: Session = Depends(get_db)) -> dict:
    """Persist runtime toggles so a restart keeps the owner's choices."""
    from .config import get_settings, reset_settings_cache
    from .models import Setting
    from .services.capabilities import unavailable_reason

    settings = get_settings()
    changes = payload.model_dump(exclude_none=True)

    # Refuse a choice this machine cannot run instead of storing it and
    # failing later at call time, when the owner has no idea why.
    problems = {}
    for key, value in changes.items():
        reason = unavailable_reason(key, str(value), settings)
        if reason:
            problems[key] = reason
    if problems:
        raise HTTPException(400, "; ".join(f"{k}: {v}" for k, v in problems.items()))

    for key, value in changes.items():
        setattr(settings, key, value)
        row = db.get(Setting, key)
        if row is None:
            db.add(Setting(key=key, value=json.dumps(value)))
        else:
            row.value = json.dumps(value)
    db.commit()
    reset_settings_cache()
    load_persisted_settings(db)
    return {"ok": True, "updated": changes}


def load_persisted_settings(db: Session) -> dict:
    """Apply any settings the owner saved in the panel (called at startup).

    A saved value whose requirement disappeared is reset to the choice that
    always works, so a stale row can never boot the app into a dead mode.
    """
    from .config import get_settings
    from .models import Setting
    from .services.capabilities import fallback_for, unavailable_reason

    settings = get_settings()
    applied: dict[str, object] = {}
    for row in db.execute(select(Setting)).scalars().all():
        try:
            value = json.loads(row.value)
        except (json.JSONDecodeError, TypeError):
            continue
        if not hasattr(settings, row.key):
            continue
        reason = unavailable_reason(row.key, str(value), settings)
        if reason:
            # A requirement disappeared since this was saved (a removed key,
            # an uninstalled binary). Keep the app runnable.
            safe = fallback_for(row.key)
            setattr(settings, row.key, safe)
            row.value = json.dumps(safe)
            log.warning("ignored saved %s=%s (%s); using %s", row.key, value, reason, safe)
            continue
        setattr(settings, row.key, value)
        applied[row.key] = value
    db.commit()
    return applied


# --- Events (SSE) -----------------------------------------------------------


@router.get("/events")
async def events() -> dict:
    """Snapshot of recent events; the live stream lives at /api/events/stream."""
    return {"queue_size": queue.get_events_queue().qsize()}

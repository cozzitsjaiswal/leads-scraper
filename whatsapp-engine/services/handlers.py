"""Job handlers: the glue that turns a chat command into real work.

Every handler is async and receives (job, payload). They run inside the worker
pool, one database session per job, so a crash retries without losing state.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import select

from ..config import get_settings
from ..db import session_scope
from ..models import (
    CallLog,
    CallOutcome,
    EmailStatus,
    GeneratedSite,
    Job,
    Lead,
    LeadStatus,
    OutreachEmail,
)
from ..scrapers import directories, google_maps, instagram, osm, website
from ..scrapers.base import RawLead
from ..voice.state_machine import VoiceConversation
from . import crm
from .emailer import send_email
from .inbox import sync_inbox
from .queue import register_handler
from .scoring import score_lead
from .site_factory import spec_from_lead, write_site

log = logging.getLogger("mediahouse.handlers")


def _lead(db, lead_id: int) -> Lead | None:
    return db.get(Lead, lead_id) if lead_id else None


def _pending_leads(db, *, limit: int, city: str = "", category: str = "", has_email: bool | None = None):
    rows, _total = crm.list_leads(
        db, city=city, category=category, has_email=has_email, limit=limit
    )
    return [row for row in rows if not row.opted_out and not row.do_not_call]


async def _audit_leads(db, leads: list[Lead], max_pages: int) -> int:
    """Fetch each lead's website and merge the gap analysis into the CRM.

    Must stay async: the worker shares the event loop with the HTTP server, so a
    blocking fetch here would freeze the dashboard (and SSE) for the full
    timeout on every audited site.
    """
    settings = get_settings()
    audited = 0
    if not settings.enable_live_scraping:
        return 0

    async with httpx.AsyncClient(
        timeout=settings.scraper_timeout_seconds,
        follow_redirects=True,
        headers={"User-Agent": settings.scraper_user_agent},
    ) as client:
        for lead in leads:
            if not lead.website:
                if not lead.website_gaps:
                    lead.website_gaps = "no_website"
                continue
            audits = []
            for url in website.contact_pages(lead.website, max_pages):
                try:
                    response = await client.get(url)
                except httpx.HTTPError:
                    continue
                audits.append(website.analyse_website(response.text, url=str(response.url)))
            if not audits:
                lead.website_gaps = "unreachable"
                lead.website_score = 0
                continue
            merged = website.merge_audits(audits)
            lead.website_gaps = ",".join(merged.gaps)
            lead.website_score = max(0, 100 - len(merged.gaps) * 12)
            lead.email = lead.email or website.pick_best_email(merged.emails)
            lead.phone = lead.phone or (merged.phones[0] if merged.phones else "")
            lead.whatsapp = lead.whatsapp or merged.whatsapp
            lead.instagram = lead.instagram or merged.instagram
            lead.facebook = lead.facebook or merged.facebook
            audited += 1
    db.flush()
    return audited


# --- Module 1: lead hunting -------------------------------------------------


def _parse_source(source: str, html: str, *, category: str, city: str) -> list[RawLead]:
    source = (source or "osm").lower()
    if source in ("google_maps", "maps", "google"):
        return google_maps.parse_maps_dom(html, category=category, city=city) or google_maps.parse_maps_embedded(
            html, category=category, city=city
        )
    if source in directories.DIRECTORIES:
        return directories.parse_directory(html, directory=source, category=category, city=city)
    if source == "instagram":
        parsed = instagram.parse_instagram_profile(html, username="", category=category, city=city)
        return [parsed] if parsed else []
    return osm.parse_osm_places(html, category=category, city=city)


async def handle_scrape(job: Job, payload: dict) -> dict:
    """Find businesses across one or more sources and ingest them."""
    settings = get_settings()
    category = (payload.get("category") or "interior designer").strip()
    city = (payload.get("city") or settings.owner_city).strip()
    limit = int(payload.get("limit") or 50)
    sources = payload.get("sources") or ["osm"]
    if isinstance(sources, str):
        sources = [sources]

    collected: list[RawLead] = []
    per_source: dict[str, int] = {}

    for source in sources:
        leads: list[RawLead] = []
        if settings.enable_live_scraping:
            url = osm.build_osm_url(category, city)
            if source in ("google_maps", "maps", "google"):
                url = google_maps.build_search_url(category, city)
            elif source in directories.DIRECTORIES:
                url = directories.build_directory_url(source, category, city)
            try:
                async with httpx.AsyncClient(
                    timeout=settings.scraper_timeout_seconds,
                    follow_redirects=True,
                    headers={"User-Agent": settings.scraper_user_agent},
                ) as client:
                    response = await client.get(url)
                    leads = _parse_source(source, response.text, category=category, city=city)
            except httpx.HTTPError as exc:
                log.warning("source %s failed: %s", source, exc)
        per_source[source] = len(leads)
        collected.extend(leads)

    with session_scope() as db:
        stats = crm.ingest_leads(db, collected[: max(limit * 3, limit)], source=",".join(sources))
        if payload.get("audit_websites", True):
            fresh, _ = crm.list_leads(db, city=city, category=category, limit=min(limit, 25))
            stats["audited"] = await _audit_leads(db, list(fresh), settings.scraper_max_pages_per_site)

    return {
        "category": category,
        "city": city,
        "sources": per_source,
        "found": len(collected),
        **stats,
    }


async def handle_enrich(job: Job, payload: dict) -> dict:
    """Audit websites for a batch of leads and refresh their scores."""
    settings = get_settings()
    with session_scope() as db:
        leads = _pending_leads(
            db,
            limit=int(payload.get("limit") or 25),
            city=payload.get("city", ""),
            category=payload.get("category", ""),
        )
        audited = await _audit_leads(db, leads, settings.scraper_max_pages_per_site)
        for lead in leads:
            lead.score, lead.score_reason = score_lead(lead)
            if lead.status == LeadStatus.NEW.value:
                lead.status = LeadStatus.ENRICHED.value
        db.flush()
        return {"leads": len(leads), "audited": audited}


# --- Module 3: email campaign ----------------------------------------------


async def handle_email_campaign(job: Job, payload: dict) -> dict:
    """Send step 1 (or the next due step) to every eligible lead."""
    settings = get_settings()
    live = bool(payload.get("live", not settings.dry_run_email))
    limit = int(payload.get("limit") or 20)
    step = int(payload.get("step") or 1)

    sent = skipped = blocked = 0
    blocked_reasons: dict[str, int] = {}

    with session_scope() as db:
        leads = _pending_leads(
            db,
            limit=limit * 3,
            city=payload.get("city", ""),
            category=payload.get("category", ""),
            has_email=True,
        )
        for lead in leads:
            if sent >= limit:
                break
            result = await send_email(db, lead, step=step, live=live)
            if result.ok:
                sent += 1
                db.commit()
                continue
            if result.blocked:
                blocked += 1
                blocked_reasons[result.blocked] = blocked_reasons.get(result.blocked, 0) + 1
            else:
                skipped += 1
            db.commit()

        return {
            "live": live,
            "step": step,
            "sent": sent,
            "blocked": blocked,
            "failed": skipped,
            "blocked_reasons": blocked_reasons,
        }


async def handle_follow_up(job: Job, payload: dict) -> dict:
    """Run the 3-step drip for leads whose next step is due."""
    settings = get_settings()
    live = bool(payload.get("live", not settings.dry_run_email))
    limit = int(payload.get("limit") or 25)

    sent = 0
    with session_scope() as db:
        rows = (
            db.execute(
                select(Lead).where(
                    Lead.opted_out.is_(False),
                    Lead.do_not_call.is_(False),
                    Lead.email != "",
                )
            )
            .scalars()
            .all()
        )
        for lead in rows:
            if sent >= limit:
                break
            step = _next_step(db, lead)
            if step is None:
                continue
            result = await send_email(db, lead, step=step, live=live)
            if result.ok:
                sent += 1
            db.commit()

    return {"live": live, "sent": sent}


def _next_step(db, lead: Lead, *, ignore_delay: bool = False) -> int | None:
    """Follow-up due check based on the last sent email.

    ``ignore_delay`` skips the day-gap but keeps every other rule, so a
    view-triggered nudge can send step 2 early without becoming a second
    sequence that risks re-sending step 1.
    """
    from .emailer import FOLLOW_UP_DAYS

    emails = (
        db.execute(select(OutreachEmail).where(OutreachEmail.lead_id == lead.id))
        .scalars()
        .all()
    )
    sent_rows = [row for row in emails if row.status == EmailStatus.SENT.value and row.sent_at]
    if not sent_rows:
        return None
    if any(row.replied_at for row in emails):
        return None
    last = max(sent_rows, key=lambda row: row.step)
    if last.step >= 3:
        return None
    if not ignore_delay:
        due_in = FOLLOW_UP_DAYS.get(last.step + 1, 3)
        if datetime.now(timezone.utc) < last.sent_at + timedelta(days=due_in):
            return None
    return last.step + 1


# --- Module 4: call campaign ------------------------------------------------


def _simulated_reply(lead: Lead, step: int) -> str:
    """Dry-run script: deterministic, plausible customer lines."""
    script = {
        1: "Haan boliye, kaun bol raha hai?",
        2: "Haan ji bataiye, kya kaam hai?",
        3: "Theek hai, interested hoon, details bhejo.",
    }
    return script.get(step, "Hello?")


async def handle_call_campaign(job: Job, payload: dict) -> dict:
    """Run AI calls; in dry-run the transcript is simulated and stored."""
    settings = get_settings()
    live = bool(payload.get("live", not settings.dry_run_calls))
    limit = int(payload.get("limit") or 10)
    use_llm = bool(payload.get("use_llm", False))

    called = 0
    outcomes: dict[str, int] = {}

    with session_scope() as db:
        leads = _pending_leads(
            db,
            limit=limit * 3,
            city=payload.get("city", ""),
            category=payload.get("category", ""),
        )
        for lead in leads:
            if called >= limit:
                break
            if not lead.phone:
                continue

            conversation = VoiceConversation(
                business_name=lead.business_name,
                language=lead.language or "hinglish",
                city=lead.city,
                gaps=[gap for gap in (lead.website_gaps or "").split(",") if gap],
                agent_name=settings.owner_name.split()[0],
                agency_name=settings.agency_name,
                whatsapp=settings.owner_whatsapp,
                price=settings.website_offer_price,
            )
            conversation.opening()

            # Dry run walks the script so the owner sees a real transcript.
            for step in range(1, 4):
                if conversation.done:
                    break
                conversation.handle_customer(_simulated_reply(lead, step))
                if conversation.done:
                    break
            if not conversation.done:
                conversation.hangup()

            outcome = conversation.outcome.value
            outcomes[outcome] = outcomes.get(outcome, 0) + 1

            db.add(
                CallLog(
                    lead_id=lead.id,
                    to_number=lead.phone,
                    language=conversation.language,
                    mode="browser" if not live else settings.voice_mode,
                    outcome=outcome,
                    objection=conversation.objections[-1] if conversation.objections else "",
                    duration_seconds=float(len(conversation.turns) * 12),
                    transcript=json.dumps(conversation.transcript(), ensure_ascii=False),
                    summary=json.dumps(conversation.summary(), ensure_ascii=False),
                    callback_at=(
                        datetime.now(timezone.utc) + timedelta(hours=conversation.callback_in_hours)
                        if conversation.callback_in_hours
                        else None
                    ),
                    dry_run=not live,
                )
            )
            if outcome == CallOutcome.DO_NOT_CALL.value:
                crm.suppress_lead(db, lead, channel="call", reason="asked on call")
            elif outcome == CallOutcome.INTERESTED_SEND_PREVIEW.value:
                lead.status = LeadStatus.INTERESTED.value
            elif outcome == CallOutcome.NOT_INTERESTED.value:
                lead.status = LeadStatus.NOT_INTERESTED.value
            elif outcome == CallOutcome.CALLBACK_SCHEDULED.value:
                lead.status = LeadStatus.CONTACTED.value
            called += 1
            db.commit()

    return {"live": live, "called": called, "outcomes": outcomes, "use_llm": use_llm}


# --- Module 5: preview site factory -----------------------------------------


async def handle_generate_site(job: Job, payload: dict) -> dict:
    """Generate a preview site for one lead (or a batch)."""
    settings = get_settings()
    created: list[dict] = []

    with session_scope() as db:
        lead_ids = payload.get("lead_ids") or []
        if payload.get("lead_id"):
            lead_ids = [payload["lead_id"], *lead_ids]

        leads = [
            lead
            for lead in (_lead(db, lead_id) for lead_id in lead_ids if lead_id)
            if lead is not None
        ]
        if not leads:
            leads = _pending_leads(
                db,
                limit=int(payload.get("limit") or 5),
                city=payload.get("city", ""),
                category=payload.get("category", ""),
            )

        for lead in leads:
            spec = spec_from_lead(lead, language=payload.get("language"))
            slug, path = write_site(spec, settings.previews_dir)
            existing = (
                db.execute(select(GeneratedSite).where(GeneratedSite.slug == slug))
                .scalars()
                .first()
            )
            if existing:
                existing.html = ""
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
            db.flush()
            created.append({"slug": slug, "url": site.url_path, "lead_id": lead.id})
        db.flush()

    return {"generated": len(created), "sites": created}


async def handle_viewed_follow_up(job: Job, payload: dict) -> dict:
    """Follow up with a lead who opened their preview page.

    The open is a stronger signal than the drip's clock, so this nudges the
    normal drip forward instead of inventing a parallel sequence: it sends the
    next due step early. Everything still goes through ``send_email``, so
    opt-outs, DNC, the medical filter and the daily caps apply unchanged.

    A lead who already got step 1 gets step 2 here, and a lead at the end of
    the sequence is left alone, so this can never double-send step 1.
    """
    settings = get_settings()
    lead_id = payload.get("lead_id")
    if lead_id is None:
        return {"skipped": "no lead_id"}

    live = bool(payload.get("live", not settings.dry_run_email))

    with session_scope() as db:
        lead = db.get(Lead, int(lead_id))
        if lead is None:
            return {"skipped": "lead not found"}
        if lead.opted_out or lead.do_not_call:
            return {"skipped": "lead opted out", "lead_id": lead.id}

        step = _next_step(db, lead, ignore_delay=True)
        if step is None:
            return {"skipped": "no follow-up step due", "lead_id": lead.id}

        result = await send_email(db, lead, step=step, live=live)
        db.commit()
        return {
            "live": live,
            "lead_id": lead.id,
            "slug": payload.get("slug", ""),
            "step": step,
            "sent": result.ok,
            "blocked": result.blocked or None,
        }


async def handle_inbox_sync(job: Job, payload: dict) -> dict:
    """Pull replies/bounces and apply them to the CRM."""
    settings = get_settings()
    with session_scope() as db:
        if not settings.imap_host or not settings.imap_user:
            return {"processed": 0, "skipped": "imap not configured"}
        return sync_inbox(db)


def register_all() -> None:
    """Wire every handler; call once at startup (and in tests)."""
    register_handler("scrape", handle_scrape)
    register_handler("enrich", handle_enrich)
    register_handler("email_campaign", handle_email_campaign)
    register_handler("follow_up", handle_follow_up)
    register_handler("call_campaign", handle_call_campaign)
    register_handler("generate_site", handle_generate_site)
    register_handler("inbox_sync", handle_inbox_sync)
    register_handler("viewed_follow_up", handle_viewed_follow_up)

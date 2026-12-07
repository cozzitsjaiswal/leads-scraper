"""CRM operations: ingest raw leads, deduplicate, filter, and query."""

from __future__ import annotations

import json
import logging

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Lead, LeadStatus
from ..scrapers.base import RawLead
from ..safety import is_medical, normalize_domain, normalize_email, normalize_phone, record_opt_out
from .scoring import score_lead

log = logging.getLogger("mediahouse.crm")

LANGUAGE_BY_CITY = {
    "pune": "marathi",
    "mumbai": "marathi",
    "nashik": "marathi",
    "nagpur": "marathi",
    "kolhapur": "marathi",
    "aurangabad": "marathi",
    "thane": "marathi",
    "delhi": "hindi",
    "noida": "hindi",
    "gurugram": "hindi",
    "jaipur": "hindi",
    "lucknow": "hindi",
    "indore": "hindi",
    "bhopal": "hindi",
    "chandigarh": "hindi",
    "ahmedabad": "hinglish",
    "surat": "hinglish",
    "hyderabad": "hinglish",
    "bengaluru": "hinglish",
    "bangalore": "hinglish",
    "chennai": "hinglish",
}


def language_for(city: str, fallback: str = "hinglish") -> str:
    return LANGUAGE_BY_CITY.get((city or "").strip().lower(), fallback)


def find_duplicate(db: Session, raw: RawLead) -> Lead | None:
    """Dedupe by phone, then email, then domain, then name+city."""
    phone = normalize_phone(raw.phone) or normalize_phone(raw.whatsapp)
    if phone:
        for lead in db.execute(select(Lead).where(Lead.phone != "")).scalars():
            if normalize_phone(lead.phone) == phone or normalize_phone(lead.whatsapp) == phone:
                return lead
    email = normalize_email(raw.email)
    if email:
        found = db.execute(select(Lead).where(Lead.email == email)).scalars().first()
        if found:
            return found
    domain = normalize_domain(raw.website)
    if domain:
        found = db.execute(select(Lead).where(Lead.domain == domain)).scalars().first()
        if found:
            return found
    name = (raw.business_name or "").strip().lower()
    if name:
        found = db.execute(
            select(Lead).where(func.lower(Lead.business_name) == name, Lead.city == raw.city)
        ).scalars().first()
        if found:
            return found
    return None


def ingest_leads(db: Session, raw_leads: list[RawLead], *, source: str = "") -> dict:
    """Insert or enrich leads. Returns counts plus rejected medical leads."""
    settings = get_settings()
    inserted = updated = skipped_medical = duplicates = 0

    for raw in raw_leads:
        if not raw.business_name:
            continue

        medical = is_medical(raw.business_name, raw.category)
        if settings.skip_medical and medical:
            skipped_medical += 1
            continue

        existing = find_duplicate(db, raw)
        if existing:
            duplicates += 1
            # Fill gaps on the existing row without overwriting known values.
            if not existing.email and raw.email:
                existing.email = normalize_email(raw.email)
            if not existing.phone and raw.phone:
                existing.phone = normalize_phone(raw.phone)
            if not existing.website and raw.website:
                existing.website = raw.website
                existing.domain = normalize_domain(raw.website)
                existing.has_website = True
            if raw.website_gaps:
                merged = sorted({*existing.website_gaps.split(","), *raw.website_gaps} - {""})
                existing.website_gaps = ",".join(merged)
            existing.score, existing.score_reason = score_lead(existing)
            updated += 1
            continue

        lead = Lead(
            business_name=raw.business_name.strip()[:200],
            category=(raw.category or "").strip()[:80],
            city=(raw.city or "").strip()[:80],
            area=(raw.area or "").strip()[:120],
            email=normalize_email(raw.email)[:255],
            phone=normalize_phone(raw.phone)[:40],
            whatsapp=normalize_phone(raw.whatsapp)[:40],
            website=(raw.website or "")[:400],
            domain=normalize_domain(raw.website)[:200],
            instagram=(raw.instagram or "")[:200],
            facebook=(raw.facebook or "")[:300],
            address=(raw.address or "")[:400],
            maps_url=(raw.maps_url or "")[:400],
            source=(source or raw.source or "manual")[:60],
            source_url=(raw.source_url or "")[:400],
            has_website=bool(raw.has_website or raw.website),
            website_gaps=",".join(sorted(set(raw.website_gaps))),
            language=raw.language or language_for(raw.city),
            is_medical=medical,
            raw=json.dumps(raw.raw, default=str)[:20000],
        )
        lead.score, lead.score_reason = score_lead(lead)
        lead.website_score = max(0, 100 - len([g for g in lead.website_gaps.split(",") if g]) * 12)
        db.add(lead)
        inserted += 1

    db.flush()
    log.info(
        "ingest: %s new, %s enriched, %s duplicate, %s medical skipped",
        inserted,
        updated,
        duplicates,
        skipped_medical,
    )
    return {
        "inserted": inserted,
        "updated": updated,
        "duplicates": duplicates,
        "skipped_medical": skipped_medical,
        "total": inserted + updated,
    }


def list_leads(
    db: Session,
    *,
    city: str = "",
    category: str = "",
    status: str = "",
    min_score: int = 0,
    has_email: bool | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[Lead], int]:
    query = select(Lead)
    count_query = select(func.count(Lead.id))

    filters = []
    if city:
        filters.append(func.lower(Lead.city) == city.lower())
    if category:
        filters.append(func.lower(Lead.category) == category.lower())
    if status:
        filters.append(Lead.status == status)
    if min_score:
        filters.append(Lead.score >= min_score)
    if has_email is True:
        filters.append(Lead.email != "")
    if has_email is False:
        filters.append(or_(Lead.email == "", Lead.email.is_(None)))
    if filters:
        query = query.where(*filters)
        count_query = count_query.where(*filters)

    total = int(db.execute(count_query).scalar_one() or 0)
    rows = (
        db.execute(query.order_by(Lead.score.desc(), Lead.id.desc()).limit(limit).offset(offset))
        .scalars()
        .all()
    )
    return list(rows), total


def get_or_create_manual_lead(db: Session, **fields) -> Lead:
    """Used by the Command Center when the owner pastes a business directly."""
    raw = RawLead(**{k: v for k, v in fields.items() if k in RawLead.__dataclass_fields__})
    existing = find_duplicate(db, raw)
    if existing:
        return existing
    lead = Lead(
        business_name=raw.business_name,
        category=raw.category,
        city=raw.city,
        email=normalize_email(raw.email),
        phone=normalize_phone(raw.phone),
        website=raw.website,
        domain=normalize_domain(raw.website),
        source=raw.source or "manual",
        language=language_for(raw.city),
        is_medical=is_medical(raw.business_name, raw.category),
        website_gaps=",".join(raw.website_gaps),
    )
    lead.score, lead.score_reason = score_lead(lead)
    db.add(lead)
    db.flush()
    return lead


def suppress_lead(db: Session, lead: Lead, *, channel: str = "all", reason: str = "requested") -> None:
    record_opt_out(db, email=lead.email, phone=lead.phone, channel=channel, reason=reason)
    lead.opted_out = True
    if channel in ("all", "call"):
        lead.do_not_call = True
    lead.status = LeadStatus.DO_NOT_CONTACT.value
    db.flush()

"""Safety and compliance gates.

Every outbound path (email, call, WhatsApp) must pass through here. The rules
are deliberately blunt and additive: a lead is blocked if ANY gate objects.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import get_settings
from .models import EmailStatus, Lead, LeadStatus, OptOut, OutreachEmail

# --- Medical exclusion -------------------------------------------------------

MEDICAL_KEYWORDS = (
    "clinic",
    "clinics",
    "hospital",
    "hospitals",
    "doctor",
    "doctors",
    "dr.",
    "dr ",
    "dental",
    "dentist",
    "dentistry",
    "orthodont",
    "physician",
    "paediatric",
    "pediatric",
    "gynaec",
    "gynec",
    "dermatolog",
    "dermatologist",
    "cardiolog",
    "orthopaed",
    "orthoped",
    "neurolog",
    "oncolog",
    "ophthalmolog",
    "eye care",
    "eye-care",
    "eyecare",
    "ivf",
    "fertility",
    "diagnostic",
    "pathology",
    "pathlab",
    "polyclinic",
    "nursing home",
    "medical",
    "medicine",
    "pharmacy",
    "chemist",
    "ayurved",
    "homeopath",
    "physiotherap",
    "psychiatr",
    "psycholog",
    "counselling",
    "veterinary",
    "pet clinic",
    "dialysis",
    "scan centre",
    "scan center",
    "blood bank",
    "healthcare",
    "health care",
)

MEDICAL_CATEGORY_TOKENS = ("medical", "health", "doctor", "clinic", "hospital", "dental", "pharma")


def is_medical(*parts: str) -> bool:
    """True when any text field looks medical. Errs on the side of exclusion."""
    haystack = " ".join(part for part in parts if part).lower()
    if not haystack:
        return False
    if any(token in haystack for token in MEDICAL_CATEGORY_TOKENS):
        return True
    return any(keyword in haystack for keyword in MEDICAL_KEYWORDS)


# --- Identity normalisation --------------------------------------------------

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
PHONE_RE = re.compile(r"\d+")


def normalize_email(email: str | None) -> str:
    return (email or "").strip().lower()


def normalize_phone(phone: str | None) -> str:
    """Indian-aware phone normalisation: keep the last 10 digits as the identity."""
    digits = "".join(PHONE_RE.findall(phone or ""))
    if not digits:
        return ""
    if digits.startswith("0091"):
        digits = digits[4:]
    elif digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]
    return digits[-10:] if len(digits) >= 10 else digits


def normalize_domain(website: str | None) -> str:
    raw = (website or "").strip().lower()
    if not raw:
        return ""
    raw = re.sub(r"^https?://", "", raw)
    raw = raw.split("/")[0].split("?")[0]
    raw = raw.removeprefix("www.")
    return raw


def valid_email(email: str | None) -> bool:
    return bool(EMAIL_RE.match(normalize_email(email)))


# --- Opt-out lookups ---------------------------------------------------------


def is_opted_out(db: Session, *, email: str = "", phone: str = "", channel: str = "email") -> bool:
    """True if the identity is suppressed for this channel (or for all channels)."""
    email = normalize_email(email)
    phone = normalize_phone(phone)
    if not email and not phone:
        return False

    rows = db.execute(select(OptOut)).scalars().all()
    for row in rows:
        if row.channel not in ("all", channel):
            continue
        if email and normalize_email(row.email) == email:
            return True
        if phone and normalize_phone(row.phone) == phone:
            return True
    return False


def record_opt_out(
    db: Session, *, email: str = "", phone: str = "", channel: str = "all", reason: str = "requested"
) -> OptOut:
    email = normalize_email(email)
    phone = normalize_phone(phone)
    existing = db.execute(
        select(OptOut).where(
            OptOut.email == email, OptOut.phone == phone, OptOut.channel == channel
        )
    ).scalar_one_or_none()
    if existing:
        return existing

    row = OptOut(email=email, phone=phone, channel=channel, reason=reason)
    db.add(row)

    # Mark every matching lead so the UI shows it immediately. The flags follow
    # the channel: an email unsubscribe must not stop calls, and a phone DNC must
    # not stop email. Only channel="all" shuts both down.
    leads = db.execute(select(Lead)).scalars().all()
    for lead in leads:
        if (email and normalize_email(lead.email) == email) or (
            phone and normalize_phone(lead.phone) == phone
        ):
            if channel in ("all", "email"):
                lead.opted_out = True
            if channel in ("all", "call"):
                lead.do_not_call = True
            if lead.opted_out and lead.do_not_call:
                lead.status = LeadStatus.DO_NOT_CONTACT.value
    db.flush()
    return row


# --- Send throttles ----------------------------------------------------------


def emails_sent_today(db: Session, now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    count = db.execute(
        select(func.count(OutreachEmail.id)).where(
            OutreachEmail.status == EmailStatus.SENT.value,
            OutreachEmail.sent_at.is_not(None),
            OutreachEmail.sent_at >= start,
        )
    ).scalar_one()
    return int(count or 0)


def emails_sent_to_domain_today(db: Session, domain: str, now: datetime | None = None) -> int:
    domain = normalize_domain(domain)
    if not domain:
        return 0
    now = now or datetime.now(timezone.utc)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    rows = db.execute(
        select(OutreachEmail.to_email).where(
            OutreachEmail.status == EmailStatus.SENT.value,
            OutreachEmail.sent_at.is_not(None),
            OutreachEmail.sent_at >= start,
        )
    ).scalars().all()
    return sum(1 for address in rows if normalize_domain(address.split("@")[-1]) == domain)


class Blocked(Exception):
    """Raised when a safety gate refuses an outbound action."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


def assert_can_email(
    db: Session,
    lead: Lead,
    *,
    live: bool | None = None,
    now: datetime | None = None,
) -> None:
    """Raise Blocked if this lead must not receive an email right now."""
    settings = get_settings()
    if lead.opted_out:
        raise Blocked("opted_out", "Lead asked not to be contacted")
    if is_opted_out(db, email=lead.email, channel="email"):
        raise Blocked("opted_out", "Address is on the opt-out list")
    if not valid_email(lead.email):
        raise Blocked("invalid_email", "Lead has no valid email address")
    if settings.skip_medical and (lead.is_medical or is_medical(lead.business_name, lead.category)):
        raise Blocked("medical_excluded", "Clinics, doctors and hospitals are never contacted")

    live = settings.dry_run_email is False if live is None else live
    if not live:
        return

    cap = settings.daily_email_cap
    if emails_sent_today(db, now) >= cap:
        raise Blocked("daily_cap", f"Daily cap of {cap} emails reached")
    domain = normalize_domain(lead.domain or lead.email.split("@")[-1])
    if emails_sent_to_domain_today(db, domain, now) >= settings.per_domain_email_cap:
        raise Blocked("domain_cap", f"Already emailed {settings.per_domain_email_cap} addresses at {domain}")


def assert_can_call(db: Session, lead: Lead, *, live: bool | None = None) -> None:
    """Raise Blocked if this lead must not be called right now."""
    settings = get_settings()
    if lead.do_not_call:
        raise Blocked("do_not_call", "Lead is on the Do-Not-Call list")
    if is_opted_out(db, phone=lead.phone, channel="call"):
        raise Blocked("do_not_call", "Number is on the Do-Not-Call list")
    if not normalize_phone(lead.phone):
        raise Blocked("no_phone", "Lead has no phone number")
    if settings.skip_medical and (lead.is_medical or is_medical(lead.business_name, lead.category)):
        raise Blocked("medical_excluded", "Clinics, doctors and hospitals are never called")

    live = settings.dry_run_calls is False if live is None else live
    if not live:
        return
    if settings.voice_mode != "sip":
        raise Blocked("browser_only", "Live calling needs a SIP trunk; use browser test mode")
    if not settings.sip_trunk_host:
        raise Blocked("no_sip_trunk", "No SIP trunk configured")

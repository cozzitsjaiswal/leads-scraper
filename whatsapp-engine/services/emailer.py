"""Native email engine: verification, AI personalization, SMTP sending, drip.

No MailerLite, no SendGrid, no Zapier. Standard library smtplib plus the
owner's own mailbox. DRY_RUN is the default: every message is composed and
recorded, and nothing is transmitted until the owner flips the switch.
"""

from __future__ import annotations

import asyncio
import logging
import re
import smtplib
import ssl
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

import dns.resolver
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import EmailStatus, Lead, OutreachEmail, LeadStatus
from ..safety import Blocked, assert_can_email, is_opted_out
from .llm import LLMAdapter

log = logging.getLogger("mediahouse.email")

# --- Content ----------------------------------------------------------------

GAP_PITCH = {
    "no_website": "aapka koi website nahi hai, isliye customers Google par aapko dhoondh kar competitor ke paas chale jaate hain",
    "unreachable": "aapki website abhi load nahi ho rahi, jo naye customers ko turant trust nahi deta",
    "not_mobile": "aapki website mobile par theek se nahi khulti, aur 80% customers phone se hi dekhte hain",
    "no_whatsapp_cta": "website par WhatsApp booking button nahi hai, isliye enquiry seedha aap tak nahi aati",
    "outdated": "website ka design purana lagta hai, jo premium customers par accha impression nahi banata",
    "no_https": "website secure (HTTPS) nahi hai, browser 'Not secure' dikhata hai",
    "no_contact_form": "website par enquiry form nahi hai",
    "slow_site": "website slow load hoti hai",
    "no_meta": "Google par aapki website ki proper description nahi aati",
}

SUBJECTS = {
    1: "Aapke business ke liye free website preview - {business}",
    2: "Re: {business} - free homepage preview ready hai",
    3: "Last message: {business} ke liye preview",
}


def gap_sentence(gaps: list[str]) -> str:
    for gap in gaps:
        if gap in GAP_PITCH:
            return GAP_PITCH[gap]
    return "aapka online presence abhi complete nahi hai"


def offline_email(lead: Lead, step: int = 1) -> tuple[str, str]:
    """Deterministic Hinglish template: the no-LLM baseline."""
    settings = get_settings()
    gaps = [gap for gap in (lead.website_gaps or "").split(",") if gap]
    pitch = gap_sentence(gaps)
    subject = SUBJECTS.get(step, SUBJECTS[1]).format(business=lead.business_name)

    if step == 1:
        body = (
            f"Namaste {lead.business_name} team,\n\n"
            f"Main {settings.owner_name} hoon, {settings.agency_name} se. Hum {lead.city or 'aapke sheher'} "
            f"ke local businesses ke liye professional websites banate hain.\n\n"
            f"Aapke business ke baare mein dekha: {pitch}.\n\n"
            f"Isliye maine aapke liye ek FREE custom homepage preview banaya hai - bilkul aapke business ke naam "
            f"aur kaam ke hisaab se. Koi charge nahi, koi obligation nahi.\n\n"
            f"Preview dekhna chahen to bas is email ka reply karein ya WhatsApp karein: {settings.owner_whatsapp}\n\n"
            f"Agar aap interested nahi hain, to neeche diye link se opt out kar sakte hain - hum dobara contact nahi karenge.\n\n"
            f"Dhanyavaad,\n{settings.owner_name}\n{settings.agency_name}\n{settings.owner_whatsapp}"
        )
    elif step == 2:
        body = (
            f"Namaste {lead.business_name} team,\n\n"
            f"Pichle hafte maine aapko free website preview ke baare mein likha tha. "
            f"Sirf ek reminder - preview taiyaar hai, aapke business ke naam se.\n\n"
            f"{pitch.capitalize()}.\n\n"
            f"Agar dekhna chahen to reply karein ya WhatsApp: {settings.owner_whatsapp}\n\n"
            f"Opt out: is email ka reply 'STOP' likh kar.\n\n"
            f"Dhanyavaad,\n{settings.owner_name}"
        )
    else:
        body = (
            f"Namaste {lead.business_name} team,\n\n"
            f"Ye mera aakhri message hai is baare mein - main baar baar disturb nahi karunga.\n\n"
            f"Agar kabhi apne business ke liye professional website chahiye, to {settings.agency_name} "
            f"yaad rakhiye. Free preview abhi bhi available hai: {settings.owner_whatsapp}\n\n"
            f"All the best!\n{settings.owner_name}"
        )
    return subject, body


async def personalize_email(lead: Lead, step: int = 1, adapter: LLMAdapter | None = None) -> tuple[str, str]:
    """Compose one email: LLM when available, deterministic template otherwise."""
    subject, body = offline_email(lead, step)
    adapter = adapter or LLMAdapter()
    if adapter.provider == "offline":
        return subject, body

    settings = get_settings()
    gaps = [gap for gap in (lead.website_gaps or "").split(",") if gap]
    prompt = (
        f"Write a short cold email in Hinglish (Hindi+English mix, Roman script) to a "
        f"{lead.category or 'local'} business in {lead.city or 'India'}.\n"
        f"Business name: {lead.business_name}\n"
        f"Website gaps found: {', '.join(gaps) or 'none'}\n"
        f"Sender: {settings.owner_name} from {settings.agency_name}, WhatsApp {settings.owner_whatsapp}.\n"
        f"Follow-up step: {step} of 3.\n"
        "Rules: under 120 words, no emojis, friendly and specific about the gap, "
        "offer a FREE website preview, include the WhatsApp number, and mention opt-out. "
        "Return ONLY the email body text."
    )
    result = await adapter.complete(prompt, offline_fallback=body, max_tokens=400, temperature=0.7)
    return subject, (result.text or body).strip()


# --- Verification -----------------------------------------------------------


@dataclass
class Verification:
    email: str
    syntax_ok: bool
    domain_ok: bool
    mx_records: list[str] = field(default_factory=list)
    reason: str = ""

    @property
    def ok(self) -> bool:
        return self.syntax_ok and self.domain_ok and bool(self.mx_records)


def verify_syntax(email: str) -> bool:
    return bool(re.match(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$", email or ""))


def lookup_mx(domain: str, resolver=None) -> list[str]:
    """MX lookup with a short timeout; returns [] when the domain has none."""
    if not domain:
        return []
    try:
        resolver = resolver or dns.resolver.Resolver()
        resolver.lifetime = 5.0
        answers = resolver.resolve(domain, "MX")
        records = sorted((str(r.exchange).rstrip("."), r.preference) for r in answers)
        return [host for host, _ in records]
    except Exception:  # noqa: BLE001 - NXDOMAIN, timeout and no-MX all mean "unusable"
        return []


def verify_email(email: str, *, resolver=None) -> Verification:
    email = (email or "").strip().lower()
    if not verify_syntax(email):
        return Verification(email, False, False, [], "invalid syntax")
    domain = email.split("@")[-1]
    mx = lookup_mx(domain, resolver)
    if not mx:
        return Verification(email, True, False, [], f"no MX records for {domain}")
    return Verification(email, True, True, mx, "")


# --- Sending ----------------------------------------------------------------


@dataclass
class SendResult:
    ok: bool
    dry_run: bool
    message_id: str = ""
    error: str = ""
    blocked: str = ""


def _build_message(lead: Lead, subject: str, body: str) -> EmailMessage:
    settings = get_settings()
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = formataddr((settings.mail_from_name, settings.smtp_user or "noreply@localhost"))
    message["To"] = lead.email
    message["Message-ID"] = make_msgid(domain=(settings.smtp_user.split("@")[-1] if "@" in settings.smtp_user else "mediahouse.local"))
    message["List-Unsubscribe"] = f"<mailto:{settings.smtp_user or 'unsubscribe@localhost'}?subject=unsubscribe>"
    message.set_content(body)
    return message


def send_via_smtp(message: EmailMessage) -> str:
    """Blocking SMTP send; called from a thread by the async layer."""
    settings = get_settings()
    if not settings.smtp_host or not settings.smtp_user:
        raise RuntimeError("SMTP is not configured (SMTP_HOST / SMTP_USER / SMTP_PASSWORD)")

    context = ssl.create_default_context()
    if settings.smtp_port == 465:
        with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, context=context, timeout=30) as server:
            server.login(settings.smtp_user, settings.smtp_password)
            server.send_message(message)
    else:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30) as server:
            server.ehlo()
            if settings.smtp_use_tls:
                server.starttls(context=context)
                server.ehlo()
            server.login(settings.smtp_user, settings.smtp_password)
            server.send_message(message)
    return message["Message-ID"] or ""


async def send_email(
    db: Session,
    lead: Lead,
    *,
    step: int = 1,
    live: bool | None = None,
    adapter: LLMAdapter | None = None,
    transport=None,
) -> SendResult:
    """Compose, gate and send one email, recording it either way.

    ``transport`` is an injectable callable(EmailMessage) -> str used by tests
    and by the browser preview mode; production uses smtplib.
    """
    settings = get_settings()
    live = (settings.dry_run_email is False) if live is None else live

    try:
        assert_can_email(db, lead, live=live)
    except Blocked as blocked:
        record = OutreachEmail(
            lead_id=lead.id,
            to_email=lead.email,
            step=step,
            status=EmailStatus.SKIPPED.value,
            error=f"{blocked.reason}: {blocked.detail}",
            dry_run=not live,
        )
        db.add(record)
        db.flush()
        return SendResult(ok=False, dry_run=not live, blocked=blocked.reason)

    if is_opted_out(db, email=lead.email, channel="email"):
        return SendResult(ok=False, dry_run=not live, blocked="opted_out")

    subject, body = await personalize_email(lead, step, adapter)
    record = OutreachEmail(
        lead_id=lead.id,
        to_email=lead.email,
        subject=subject,
        body=body,
        step=step,
        status=EmailStatus.QUEUED.value,
        dry_run=not live,
    )
    db.add(record)
    db.flush()

    if not live:
        record.status = EmailStatus.SENT.value
        record.sent_at = datetime.now(timezone.utc)
        record.provider_message_id = f"dry-run-{record.id}"
        lead.status = LeadStatus.CONTACTED.value
        db.flush()
        return SendResult(ok=True, dry_run=True, message_id=record.provider_message_id)

    message = _build_message(lead, subject, body)
    try:
        if transport is not None:
            message_id = await transport(message)
        else:
            message_id = await asyncio.to_thread(send_via_smtp, message)
    except Exception as exc:  # noqa: BLE001 - a failed send must be recorded, not crash the run
        record.status = EmailStatus.FAILED.value
        record.error = str(exc)[:1000]
        db.flush()
        log.warning("send to %s failed: %s", lead.email, exc)
        return SendResult(ok=False, dry_run=False, error=str(exc))

    record.status = EmailStatus.SENT.value
    record.sent_at = datetime.now(timezone.utc)
    record.provider_message_id = message_id or ""
    lead.status = LeadStatus.CONTACTED.value
    db.flush()
    return SendResult(ok=True, dry_run=False, message_id=record.provider_message_id)


# --- Drip sequence ----------------------------------------------------------

FOLLOW_UP_DAYS = {2: 3, 3: 7}


def next_step_for(lead: Lead, db: Session) -> int | None:
    """Which follow-up step is due, if any."""
    sent = [
        row
        for row in db.execute(select(OutreachEmail).where(OutreachEmail.lead_id == lead.id)).scalars()
        if row.status == EmailStatus.SENT.value
    ]
    if not sent:
        return None
    if any(row.replied_at for row in sent):
        return None
    steps = sorted(row.step for row in sent)
    last_step = steps[-1]
    if last_step >= 3:
        return None
    last_sent = max((row.sent_at for row in sent if row.sent_at), default=None)
    if last_sent is None:
        return None
    due = last_sent + timedelta(days=FOLLOW_UP_DAYS.get(last_step + 1, 3))
    if datetime.now(timezone.utc) < due:
        return None
    return last_step + 1


def pause_on_reply(db: Session, email_address: str) -> int:
    """Stop every future email for an address that replied or opted out."""
    rows = (
        db.execute(select(OutreachEmail).where(OutreachEmail.to_email == email_address.lower()))
        .scalars()
        .all()
    )
    paused = 0
    for row in rows:
        if row.status in (EmailStatus.SENT.value, EmailStatus.QUEUED.value, EmailStatus.DRAFT.value):
            row.replied_at = datetime.now(timezone.utc)
            paused += 1
    db.flush()
    return paused

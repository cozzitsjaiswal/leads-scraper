"""IMAP watcher: replies, bounces and opt-out requests.

Replies pause the drip immediately; "unsubscribe"/"stop" replies also add the
address to the opt-out list so no future campaign can reach it.
"""

from __future__ import annotations

import email
import imaplib
import logging
import re
from dataclasses import dataclass, field
from email.header import decode_header, make_header
from email.message import Message

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import EmailStatus, Lead, LeadStatus, OutreachEmail
from ..safety import normalize_email, record_opt_out
from .emailer import pause_on_reply

log = logging.getLogger("mediahouse.inbox")

OPT_OUT_RE = re.compile(
    r"\b(unsubscribe|opt[\s-]?out|remove\s+me|stop\s+emailing|do\s+not\s+(?:email|contact)|mat\s+bhejo|band\s+karo|pareshan\s+mat)\b",
    re.IGNORECASE,
)
BOUNCE_RE = re.compile(
    r"(mailer-daemon|postmaster|delivery (?:status notification|has failed|incomplete)|undeliverable|address not found)",
    re.IGNORECASE,
)
INTERESTED_RE = re.compile(
    r"\b(interested|yes|haan|ha\b|bhejo|send (?:it|me|the)|details|price|kitna|kitne|rate|cost|call me|whatsapp)\b",
    re.IGNORECASE,
)


@dataclass
class InboundMessage:
    from_email: str
    subject: str
    body: str
    is_bounce: bool = False
    is_opt_out: bool = False
    is_positive: bool = False
    headers: dict = field(default_factory=dict)


def decode_header_value(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:  # noqa: BLE001 - malformed headers must not break sync
        return value


def classify_message(from_email: str, subject: str, body: str) -> InboundMessage:
    text = f"{subject}\n{body}"
    sender = normalize_email(from_email)
    is_bounce = bool(BOUNCE_RE.search(sender) or BOUNCE_RE.search(subject))
    is_opt_out = bool(OPT_OUT_RE.search(text))
    is_positive = bool(INTERESTED_RE.search(text)) and not is_opt_out
    return InboundMessage(
        from_email=sender,
        subject=subject,
        body=body,
        is_bounce=is_bounce,
        is_opt_out=is_opt_out,
        is_positive=is_positive,
    )


def parse_raw_message(raw: bytes) -> InboundMessage:
    """Turn a raw RFC822 message into a classified inbound message."""
    message: Message = email.message_from_bytes(raw)
    from_email = normalize_email(email.utils.parseaddr(message.get("From", ""))[1])
    subject = decode_header_value(message.get("Subject"))

    body = ""
    if message.is_multipart():
        for part in message.walk():
            if part.get_content_type() == "text/plain" and "attachment" not in str(
                part.get("Content-Disposition", "")
            ):
                payload = part.get_payload(decode=True) or b""
                body = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
                break
        if not body:
            for part in message.walk():
                if part.get_content_type() == "text/html":
                    payload = part.get_payload(decode=True) or b""
                    body = re.sub(r"<[^>]+>", " ", payload.decode("utf-8", errors="replace"))
                    break
    else:
        payload = message.get_payload(decode=True) or b""
        body = payload.decode(message.get_content_charset() or "utf-8", errors="replace")

    classified = classify_message(from_email, subject, body)
    classified.headers = {"message_id": message.get("Message-ID", ""), "in_reply_to": message.get("In-Reply-To", "")}
    return classified


def process_inbound(db: Session, inbound: InboundMessage) -> dict:
    """Apply one inbound message to the CRM and return what changed."""
    email_address = normalize_email(inbound.from_email)
    result = {"from": email_address, "action": "none", "lead_id": None}

    if not email_address:
        return result

    lead = db.execute(select(Lead).where(Lead.email == email_address)).scalars().first()

    if inbound.is_opt_out:
        record_opt_out(db, email=email_address, channel="all", reason="reply opt-out")
        pause_on_reply(db, email_address)
        if lead:
            lead.status = LeadStatus.DO_NOT_CONTACT.value
            lead.opted_out = True
            lead.do_not_call = True
            result["lead_id"] = lead.id
        db.flush()
        result["action"] = "opted_out"
        return result

    if inbound.is_bounce:
        rows = (
            db.execute(select(OutreachEmail).where(OutreachEmail.to_email == email_address))
            .scalars()
            .all()
        )
        for row in rows:
            if row.status == EmailStatus.SENT.value:
                row.status = EmailStatus.BOUNCED.value
        record_opt_out(db, email=email_address, channel="email", reason="hard bounce")
        db.flush()
        result["action"] = "bounced"
        return result

    pause_on_reply(db, email_address)
    rows = (
        db.execute(select(OutreachEmail).where(OutreachEmail.to_email == email_address))
        .scalars()
        .all()
    )
    for row in rows:
        if row.status == EmailStatus.SENT.value:
            row.status = EmailStatus.REPLIED.value
    if lead:
        lead.status = (
            LeadStatus.INTERESTED.value if inbound.is_positive else LeadStatus.REPLIED.value
        )
        result["lead_id"] = lead.id
    db.flush()
    result["action"] = "replied_positive" if inbound.is_positive else "replied"
    return result


def fetch_new_messages(limit: int = 25) -> list[bytes]:
    """Pull unseen messages from the configured IMAP mailbox."""
    settings = get_settings()
    if not settings.imap_host or not settings.imap_user:
        raise RuntimeError("IMAP is not configured (IMAP_HOST / IMAP_USER / IMAP_PASSWORD)")

    client = imaplib.IMAP4_SSL(settings.imap_host, settings.imap_port)
    try:
        client.login(settings.imap_user, settings.imap_password)
        client.select("INBOX")
        _, data = client.search(None, "UNSEEN")
        ids = (data[0] or b"").split()[-limit:]
        messages: list[bytes] = []
        for message_id in ids:
            _, payload = client.fetch(message_id, "(RFC822)")
            for part in payload:
                if isinstance(part, tuple):
                    messages.append(part[1])
        return messages
    finally:
        try:
            client.logout()
        except Exception:  # noqa: BLE001 - logout failures are irrelevant
            pass


def sync_inbox(db: Session, raw_messages: list[bytes] | None = None) -> dict:
    """Classify and apply messages; used by the job queue and the API."""
    raws = raw_messages if raw_messages is not None else fetch_new_messages()
    applied = [process_inbound(db, parse_raw_message(raw)) for raw in raws]
    return {
        "processed": len(applied),
        "opted_out": sum(1 for item in applied if item["action"] == "opted_out"),
        "bounced": sum(1 for item in applied if item["action"] == "bounced"),
        "replied": sum(1 for item in applied if item["action"].startswith("replied")),
        "results": applied,
    }

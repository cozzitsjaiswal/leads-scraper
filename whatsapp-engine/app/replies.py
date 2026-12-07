"""Inbound replies: classify intent, then act.

Intent detection is rule-based and ordered from most to least consequential.
The ordering is the safety property: "no thanks, don't message me" contains
both "no thanks" and "message me", so opt-out phrases must be tested before
softer negative ones, and both before any positive keyword.

Anything ambiguous is ``question`` and gets flagged for the founder. A false
``interested`` is harmless (it just asks a human to look), whereas a missed
opt-out is the thing that gets a number reported.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import (
    MessageIntent,
    Lead,
    LeadStatus,
    Message,
    MessageDirection,
    MessageStatus,
    ProcessedWebhook,
)
from .safety import normalize_phone, suppress

# Backward-compatible alias used by tests
Intent = MessageIntent

log = logging.getLogger("wa.replies")

OPT_OUT_PHRASES = (
    "stop", "unsubscribe", "opt out", "opt-out", "do not message", "dont message",
    "don't message", "do not contact", "dont contact", "don't contact",
    "remove me", "remove my number", "block me", "no more messages",
    "mat bhejo", "mat bhej", "message mat", "pareshan mat",
    "band karo", "bandh kara", "puna message nako", "nako message",
    "nahi chahiye dobara", "delete my number", "leave me alone",
)

WRONG_NUMBER_PHRASES = (
    "wrong number", "galat number", "chukan number", "chuck number",
    "this is not", "not my number", "koi aur", "vegla number",
    "kon aap", "who is this", "kaun ho", "aap kaun",
)

NOT_INTERESTED_PHRASES = (
    "not interested", "no thanks", "no thank you", "nope", "not needed",
    "already have", "we have a website", "have a website", "not required",
    "nahi chahiye", "interest nahi", "zarurat nahi", "jarurat nahi",
    "nako", "nahi", "no.", "no now", "later maybe",
)

PREVIEW_PHRASES = (
    "send preview", "preview bhejo", "preview pathva", "show me", "dikhao",
    "dakhva", "send it", "send me", "link bhejo", "link pathva", "yes send",
    "haan bhejo", "ho pathva", "please send",
)

INTERESTED_PHRASES = (
    "interested", "yes", "haan", "ha", "ho", "ok", "okay", "sure",
    "tell me more", "details", "kitna", "price", "cost", "rate", "charges",
    "how much", "kaise", "kase", "when can", "call me", "let's talk",
    "lets talk", "bolo", "sanga", "batao", "sangna",
)

log = logging.getLogger("wa.replies")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).lower().strip()


def _has(text: str, phrases: tuple[str, ...]) -> bool:
    return any(phrase in text for phrase in phrases)


def classify_intent(text: str) -> str:
    """Map one inbound message to an intent. Ordered by consequence."""
    body = _norm(text)
    if not body:
        return MessageIntent.UNKNOWN.value
    if _has(body, OPT_OUT_PHRASES):
        return MessageIntent.OPT_OUT.value
    if _has(body, WRONG_NUMBER_PHRASES):
        return MessageIntent.WRONG_NUMBER.value
    if _has(body, NOT_INTERESTED_PHRASES):
        return MessageIntent.NOT_INTERESTED.value
    if _has(body, PREVIEW_PHRASES):
        return MessageIntent.SEND_PREVIEW.value
    if _has(body, INTERESTED_PHRASES):
        return MessageIntent.INTERESTED.value
    if "?" in body or _has(body, ("kya", "kay", "how", "what", "when", "where", "kaise")):
        return MessageIntent.QUESTION.value
    return MessageIntent.UNKNOWN.value


def _cancel_pending(db: Session, lead: Lead) -> int:
    """Drop every queued outbound for this lead. Returns how many were dropped."""
    pending = db.execute(
        select(Message).where(
            Message.lead_id == lead.id,
            Message.direction == MessageDirection.OUTBOUND.value,
            Message.status.in_([MessageStatus.QUEUED.value, MessageStatus.DRAFT.value]),
        )
    ).scalars().all()
    for message in pending:
        message.status = MessageStatus.SKIPPED.value
        message.error = "cancelled: lead replied"
    lead.follow_ups_sent = max(lead.follow_ups_sent or 0, 0)
    db.flush()
    return len(pending)


def preview_reply_text(lead: Lead, founder_whatsapp: str) -> str:
    if lead.preview_url:
        return (
            f"Yeh raha aapke business ka preview: {lead.preview_url}\n"
            "Dekh ke bataiye kaisa laga. Koi charge nahi, sirf feedback chahiye."
        )
    return (
        "Preview taiyaar kar raha hoon, 10-15 minute mein bhejta hoon. "
        f"Urgent ho to {founder_whatsapp} par message kar dijiye."
    )


def record_inbound(
    db: Session,
    *,
    phone: str,
    body: str,
    external_id: str = "",
    received_at: datetime | None = None,
) -> dict:
    """Store an inbound message, classify it and apply the consequences.

    Returns a summary the API and the alert layer both use.
    """
    from .alerts import notify_hot_lead  # local import: avoids a cycle

    normalized = normalize_phone(phone)
    if not normalized:
        return {"ok": False, "reason": "invalid_phone"}

    if external_id:
        existing = db.execute(
            select(ProcessedWebhook).where(ProcessedWebhook.external_id == external_id)
        ).scalars().first()
        if existing is not None:
            # Meta retries aggressively; the same wamid must not be handled twice.
            return {"ok": True, "duplicate": True}
        db.add(ProcessedWebhook(external_id=external_id))

    lead = db.execute(select(Lead).where(Lead.phone == normalized)).scalars().first()
    intent = classify_intent(body)
    now = received_at or datetime.now(timezone.utc)

    if lead is None:
        # An unknown number replied: keep the message so nothing is lost, and
        # make it visible as a lead needing a human.
        lead = Lead(
            phone=normalized,
            status=LeadStatus.NEW.value,
            needs_founder=True,
        )
        db.add(lead)
        db.flush()

    message = Message(
        lead_id=lead.id,
        direction=MessageDirection.INBOUND.value,
        body=(body or "").strip()[:4000],
        status=MessageStatus.RECEIVED.value,
        intent=intent,
        sent_at=now,
    )
    db.add(message)
    lead.status = LeadStatus.REPLIED.value

    action = "flag"
    reply_body = ""

    if intent == MessageIntent.OPT_OUT.value:
        suppress(db, lead.phone, reason="asked to stop", blacklist=True)
        cancelled = _cancel_pending(db, lead)
        lead.follow_ups_sent = 0
        action = "opted_out"
        reply_body = "Samajh gaya, aage koi message nahi karunga. Sorry for the trouble."
        log.info("opt-out recorded for %s, %s queued messages cancelled", lead.phone, cancelled)
    elif intent == MessageIntent.WRONG_NUMBER.value:
        suppress(db, lead.phone, reason="wrong number", blacklist=True)
        _cancel_pending(db, lead)
        action = "blacklisted"
        reply_body = "Sorry, galti se message chala gaya. Aage nahi karunga."
    elif intent == MessageIntent.NOT_INTERESTED.value:
        lead.status = LeadStatus.NOT_INTERESTED.value
        _cancel_pending(db, lead)
        action = "closed"
        reply_body = "Bilkul, koi baat nahi. Disturb ke liye sorry, aage message nahi karunga."
    elif intent in (MessageIntent.INTERESTED.value, MessageIntent.SEND_PREVIEW.value):
        lead.status = LeadStatus.HOT.value
        lead.needs_founder = True
        _cancel_pending(db, lead)
        action = "hot_lead"
        reply_body = (
            preview_reply_text(lead, "918208271038")
            if intent == MessageIntent.SEND_PREVIEW.value
            else ""
        )
    else:
        # question / unknown: a human should answer, so do not auto-reply.
        lead.needs_founder = True
        action = "needs_founder"

    db.flush()

    summary = {
        "ok": True,
        "lead_id": lead.id,
        "phone": lead.phone,
        "intent": intent,
        "action": action,
        "auto_reply": reply_body,
        "message_id": message.id,
    }
    if action == "hot_lead":
        try:
            from .alerts import notify_hot_lead  # local import: avoids a cycle

            notify_hot_lead(db, lead, body, intent)
        except Exception as exc:  # noqa: BLE001 - alerting must never break intake
            log.warning("hot lead alert failed: %s", exc)
        summary["alerted"] = True
    return summary


def queue_auto_reply(db: Session, lead: Lead, body: str) -> Message | None:
    """Queue a single reply the engine composed itself (preview link, opt-out ack).

    Still goes through approval when the operator chose manual mode, so the
    founder can see every word that leaves the number.
    """
    from .config import get_settings

    settings = get_settings()
    if not body.strip():
        return None
    if lead.opted_out and "nahi karunga" not in body:
        return None
    status = (
        MessageStatus.QUEUED.value
        if settings.approval_mode == "auto"
        else MessageStatus.DRAFT.value
    )
    message = Message(
        lead_id=lead.id,
        direction=MessageDirection.OUTBOUND.value,
        body=body.strip()[:4000],
        status=status,
        scheduled_for=datetime.now(timezone.utc) if status == MessageStatus.QUEUED.value else None,
    )
    db.add(message)
    db.flush()
    return message
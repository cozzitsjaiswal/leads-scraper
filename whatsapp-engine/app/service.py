"""Lead intake, drafting and the outbound queue.

The dispatch function here is the only place that calls a transport. It is
synchronous on purpose: the gate, the ledger write and the send happen in one
transaction-shaped block so a message can never be marked sent without a
ledger row (or vice versa).
"""

from __future__ import annotations

import csv
import io
import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .generator import detect_language, generate_message
from .models import (
    Lead,
    LeadStatus,
    Message,
    MessageDirection,
    MessageStatus,
    SendLedger,
)
from .safety import (
    Blocked,
    check_can_send,
    is_medical,
    is_suppressed,
    normalize_phone,
)

log = logging.getLogger("wa.service")


@dataclass
class IntakeResult:
    added: int = 0
    duplicates: int = 0
    invalid: int = 0
    medical: int = 0
    suppressed: int = 0
    errors: list[str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.errors is None:
            self.errors = []

    def as_dict(self) -> dict:
        return {
            "added": self.added,
            "duplicates": self.duplicates,
            "invalid": self.invalid,
            "medical": self.medical,
            "suppressed": self.suppressed,
            "errors": self.errors[:20],
        }


# --- Intake ------------------------------------------------------------------


def _find_lead(db: Session, phone: str) -> Lead | None:
    return db.execute(select(Lead).where(Lead.phone == phone)).scalars().first()


def add_lead(
    db: Session,
    *,
    phone: str,
    business_name: str = "",
    contact_name: str = "",
    city: str = "",
    category: str = "",
    website_url: str = "",
    observation_gap: str = "",
    preview_url: str = "",
    language: str = "",
) -> tuple[Lead | None, str]:
    """Add one lead. Returns ``(lead, reason)`` with reason "" on success."""
    settings = get_settings()
    normalized = normalize_phone(phone)
    if not normalized:
        return None, "invalid_phone"
    if _find_lead(db, normalized) is not None:
        return None, "duplicate"
    if is_suppressed(db, normalized):
        return None, "suppressed"
    if settings.skip_medical and is_medical(business_name, category, contact_name):
        return None, "medical_excluded"

    lead = Lead(
        phone=normalized,
        business_name=(business_name or "").strip()[:200],
        contact_name=(contact_name or "").strip()[:120],
        city=(city or "").strip()[:80],
        category=(category or "").strip()[:120],
        website_url=(website_url or "").strip()[:300],
        observation_gap=(observation_gap or "").strip(),
        preview_url=(preview_url or "").strip()[:300],
        language=(language or settings.default_language),
        is_medical=False,
        status=LeadStatus.NEW.value,
    )
    db.add(lead)
    db.flush()
    return lead, ""


CSV_ALIASES = {
    "phone": {"phone", "mobile", "number", "whatsapp", "phone_number", "contact", "mobile_number"},
    "business_name": {"business_name", "business", "company", "name", "firm"},
    "contact_name": {"contact_name", "owner", "person", "contact_person"},
    "city": {"city", "location", "area", "town"},
    "category": {"category", "type", "industry", "niche"},
    "website_url": {"website", "url", "site", "website_url"},
    "observation_gap": {"observation", "observation_gap", "note", "notes", "gap"},
    "preview_url": {"preview", "preview_url", "preview_link"},
    "language": {"language", "lang"},
}


def _map_row(row: dict[str, str]) -> dict[str, str]:
    lowered = {(key or "").strip().lower(): (value or "").strip() for key, value in row.items()}
    mapped: dict[str, str] = {}
    for field, aliases in CSV_ALIASES.items():
        for alias in aliases:
            if alias in lowered and lowered[alias]:
                mapped[field] = lowered[alias]
                break
    return mapped


def ingest_csv(db: Session, text: str) -> IntakeResult:
    """Import a CSV. Rows are normalised, deduped and medical-checked."""
    result = IntakeResult()
    if not text or not text.strip():
        result.errors.append("Empty CSV")
        return result

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        result.errors.append("No header row found")
        return result

    for index, row in enumerate(reader, start=2):
        mapped = _map_row(row)  # type: ignore[arg-type]
        phone = mapped.get("phone", "")
        if not phone:
            result.invalid += 1
            continue
        lead, reason = add_lead(db, **mapped)  # type: ignore[arg-type]
        if lead is not None:
            result.added += 1
        elif reason == "duplicate":
            result.duplicates += 1
        elif reason == "medical_excluded":
            result.medical += 1
        elif reason == "suppressed":
            result.suppressed += 1
        else:
            result.invalid += 1
            if len(result.errors) < 20:
                result.errors.append(f"row {index}: unusable number {phone!r}")
    db.flush()
    return result


# --- Drafting ----------------------------------------------------------------


async def create_draft(
    db: Session, lead: Lead, *, is_follow_up: bool = False, adapter=None
) -> Message | None:
    """Generate and persist one outbound draft. Returns None when refused."""
    decision = check_can_send(db, lead, ignore_pacing=True)
    if not decision.allowed and decision.reason not in {"pacing"}:
        # Outside hours is fine for drafting; suppression is not.
        if decision.reason in {"opted_out", "blacklisted", "medical_excluded", "invalid_phone"}:
            lead.status = LeadStatus.SKIPPED.value
            db.flush()
            return None

    generated = await generate_message(lead, is_follow_up=is_follow_up, adapter=adapter)
    message = Message(
        lead_id=lead.id,
        direction=MessageDirection.OUTBOUND.value,
        body=generated.body,
        status=MessageStatus.DRAFT.value,
        is_follow_up=is_follow_up,
    )
    db.add(message)
    if lead.status == LeadStatus.NEW.value:
        lead.status = LeadStatus.DRAFTED.value
    lead.language = detect_language(lead)
    db.flush()
    return message


async def draft_all_new(db: Session, *, adapter=None) -> int:
    """Draft for every lead that has no outbound message yet."""
    leads = db.execute(
        select(Lead).where(Lead.opted_out.is_(False), Lead.status == LeadStatus.NEW.value)
    ).scalars().all()
    count = 0
    for lead in leads:
        if await create_draft(db, lead, adapter=adapter) is not None:
            count += 1
    return count


def _set_queued(message: Message, scheduled_for: datetime | None = None) -> None:
    message.status = MessageStatus.QUEUED.value
    message.scheduled_for = scheduled_for or datetime.now(timezone.utc)


def approve_message(db: Session, message: Message) -> Message:
    """One-click approval: the message joins the queue, still subject to the gate."""
    if message.status not in (MessageStatus.DRAFT.value, MessageStatus.QUEUED.value,
                              MessageStatus.FAILED.value):
        raise Blocked("not_approvable", f"message is {message.status}")
    lead = message.lead
    if lead.opted_out or is_suppressed(db, lead.phone):
        raise Blocked("suppressed", "lead opted out or is blacklisted")
    _set_queued(message)
    lead.status = LeadStatus.QUEUED.value
    db.flush()
    return message


def skip_message(db: Session, message: Message) -> Message:
    message.status = MessageStatus.SKIPPED.value
    message.lead.status = LeadStatus.SKIPPED.value
    db.flush()
    return message


def edit_draft(db: Session, message: Message, body: str) -> Message:
    if message.status not in (MessageStatus.DRAFT.value, MessageStatus.FAILED.value):
        raise Blocked("not_editable", f"message is {message.status}")
    text = (body or "").strip()
    if not text:
        raise Blocked("empty_body", "message body cannot be empty")
    message.body = text[:4000]
    db.flush()
    return message


def queue_stats(db: Session) -> dict:
    pending = db.execute(
        select(Message).where(Message.direction == MessageDirection.OUTBOUND.value,
                              Message.status == MessageStatus.QUEUED.value)
    ).scalars().all()
    drafts = db.execute(
        select(Message).where(Message.direction == MessageDirection.OUTBOUND.value,
                              Message.status == MessageStatus.DRAFT.value)
    ).scalars().all()
    return {"queued": len(pending), "drafts": len(drafts)}


# --- Dispatch ----------------------------------------------------------------


@dataclass
class DispatchResult:
    sent: bool
    reason: str = ""
    detail: str = ""
    simulated: bool = False
    scheduled_for: datetime | None = None
    wait_seconds: float = 0.0
    provider_id: str = ""


async def dispatch(db: Session, message: Message, adapter=None, *, at: datetime | None = None) -> DispatchResult:
    """Send one queued message, or refuse it with a reason.

    Order matters: the gate runs *before* the transport is touched, and the
    ledger row is written whether the provider accepted the message or not.
    That is what makes the daily cap count real attempts instead of intents.
    """
    from .transports import get_adapter

    settings = get_settings()
    adapter = adapter or get_adapter()
    lead = message.lead

    if message.status in (MessageStatus.SENT.value, MessageStatus.DELIVERED.value,
                          MessageStatus.READ.value):
        return DispatchResult(False, "already_sent", "This message was already delivered")

    decision = check_can_send(db, lead, at=at, ignore_pacing=True)
    if not decision.allowed:
        if decision.reason in {"outside_hours", "daily_cap", "pacing"}:
            # Keep it queued and tell the UI when to expect it.
            message.scheduled_for = decision.scheduled_for or message.scheduled_for
            message.status = MessageStatus.QUEUED.value
            db.flush()
            return DispatchResult(
                False,
                decision.reason,
                decision.detail,
                scheduled_for=decision.scheduled_for,
                wait_seconds=decision.wait_seconds,
            )
        message.status = MessageStatus.SKIPPED.value
        message.error = decision.detail or decision.reason
        lead.status = LeadStatus.SKIPPED.value
        db.commit()
        return DispatchResult(False, decision.reason, decision.detail)

    message.status = MessageStatus.SENDING.value
    db.commit()

    outcome = await adapter.send(lead.phone, message.body)

    mode = "live" if settings.live else "dry_run"
    db.add(SendLedger(lead_id=lead.id, message_id=message.id, mode=mode, ok=outcome.ok))
    if outcome.ok:
        now = datetime.now(timezone.utc)
        message.status = MessageStatus.SENT.value
        message.sent_at = now
        message.error = ""
        if outcome.provider_id:
            message.wa_message_id = outcome.provider_id
        lead.last_sent_at = now
        lead.status = LeadStatus.SENT.value
        if message.is_follow_up:
            lead.follow_ups_sent = (lead.follow_ups_sent or 0) + 1
    else:
        message.status = MessageStatus.FAILED.value
        message.error = outcome.error[:900]
        lead.status = LeadStatus.SKIPPED.value
    db.commit()

    return DispatchResult(
        sent=outcome.ok,
        reason="" if outcome.ok else "send_failed",
        detail=outcome.error,
        simulated=outcome.simulated,
        provider_id=outcome.provider_id,
    )


async def drain_queue(db: Session, *, limit: int | None = None, adapter=None) -> dict:
    """Send every queued message the gate allows, respecting caps.

    Returns a summary instead of raising, because the worker calls this on a
    loop and a single bad lead must never stop the run.
    """
    from .transports import get_adapter

    adapter = adapter or get_adapter()
    sent = failed = deferred = 0
    queued = db.execute(
        select(Message)
        .where(
            Message.direction == MessageDirection.OUTBOUND.value,
            Message.status == MessageStatus.QUEUED.value,
        )
        .order_by(Message.scheduled_for.is_(None), Message.scheduled_for, Message.id)
    ).scalars().all()

    for message in queued:
        if limit is not None and sent + failed >= limit:
            break
        try:
            result = await dispatch(db, message, adapter)
        except Exception as exc:  # noqa: BLE001 - never kill the worker loop
            log.exception("dispatch crashed for message %s", message.id)
            db.rollback()
            message.status = MessageStatus.FAILED.value
            message.error = f"internal: {exc}"[:900]
            db.commit()
            failed += 1
            continue
        if result.sent:
            sent += 1
        elif result.reason == "send_failed":
            failed += 1
        else:
            deferred += 1
            if result.reason in {"outside_hours", "daily_cap"}:
                break  # no point trying the rest of the queue

    return {"sent": sent, "failed": failed, "deferred": deferred}

"""Live call sessions: one VoiceConversation per active browser test call.

Sessions are held in memory because a call is ephemeral; the durable record is
the ``call_logs`` row written when the call ends. A TTL sweep keeps the dict
from growing if the browser tab is closed mid-call.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import CallLog, CallOutcome, Lead, LeadStatus
from ..services import crm
from .state_machine import VoiceConversation

SESSION_TTL_MINUTES = 30


@dataclass
class CallSession:
    id: str
    lead_id: int
    conversation: VoiceConversation
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    closed: bool = False

    @property
    def expired(self) -> bool:
        return datetime.now(timezone.utc) - self.started_at > timedelta(minutes=SESSION_TTL_MINUTES)


SESSIONS: dict[str, CallSession] = {}


def _sweep() -> None:
    for key in [key for key, session in SESSIONS.items() if session.expired or session.closed]:
        SESSIONS.pop(key, None)


def open_session(lead: Lead, *, language: str | None = None) -> CallSession:
    """Create a conversation for a lead and register it."""
    settings = get_settings()
    _sweep()
    conversation = VoiceConversation(
        business_name=lead.business_name,
        language=language or lead.language or "hinglish",
        city=lead.city,
        gaps=[gap for gap in (lead.website_gaps or "").split(",") if gap],
        agent_name=settings.owner_name.split()[0] if settings.owner_name else "Media House",
        agency_name=settings.agency_name,
        whatsapp=settings.owner_whatsapp,
        price=settings.website_offer_price,
    )
    session = CallSession(id=uuid.uuid4().hex, lead_id=lead.id, conversation=conversation)
    SESSIONS[session.id] = session
    return session


def finish_session(db: Session, session: CallSession) -> CallLog:
    """Persist the transcript and outcome, then apply CRM side effects."""
    conversation = session.conversation
    settings = get_settings()
    outcome = conversation.outcome.value

    log = CallLog(
        lead_id=session.lead_id,
        to_number="",
        language=conversation.language,
        mode=settings.voice_mode,
        outcome=outcome,
        objection=conversation.objections[-1] if conversation.objections else "",
        duration_seconds=float((datetime.now(timezone.utc) - session.started_at).total_seconds()),
        transcript=json.dumps(conversation.transcript(), ensure_ascii=False),
        summary=json.dumps(conversation.summary(), ensure_ascii=False),
        callback_at=(
            datetime.now(timezone.utc) + timedelta(hours=conversation.callback_in_hours)
            if conversation.callback_in_hours
            else None
        ),
        dry_run=settings.dry_run_calls,
    )
    db.add(log)

    lead = db.get(Lead, session.lead_id)
    if lead is not None:
        log.to_number = lead.phone
        if outcome == CallOutcome.DO_NOT_CALL.value:
            crm.suppress_lead(db, lead, channel="call", reason="asked on call")
        elif outcome == CallOutcome.INTERESTED_SEND_PREVIEW.value:
            lead.status = LeadStatus.INTERESTED.value
        elif outcome == CallOutcome.NOT_INTERESTED.value:
            lead.status = LeadStatus.NOT_INTERESTED.value
        elif outcome == CallOutcome.CALLBACK_SCHEDULED.value:
            lead.status = LeadStatus.CONTACTED.value

    session.closed = True
    db.flush()
    SESSIONS.pop(session.id, None)
    return log

"""Unified CRM + WhatsApp outreach schema.

Combines mediahouse-os CRM schema with whatsapp-engine WhatsApp engine schema.
All tables use SQLite WAL mode with SQLAlchemy 2.x style.
"""

from __future__ import annotations

import enum
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    Engine,
    Enum as SAEnum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class UTCDateTime(TypeDecorator):
    """Timezone-aware UTC timestamps on every backend.

    SQLite has no timezone support and hands back naive datetimes, which makes
    aware-vs-naive comparisons crash (drip timing, job scheduling, call
    duration). Values go in as UTC aware datetimes and always come back as
    aware UTC, so application code never has to second-guess the driver.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc)
        return value

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, datetime):
            if value.tzinfo is None:
                return value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc)
        return value


class Base(DeclarativeBase):
    pass


# ---- Enums (mediahouse-os) ----

class LeadStatus(str, enum.Enum):
    NEW = "new"
    ENRICHED = "enriched"
    QUEUED = "queued"
    CONTACTED = "contacted"
    REPLIED = "replied"
    DRAFTED = "drafted"
    SKIPPED = "skipped"
    INTERESTED = "interested"
    CONVERTED = "converted"
    NOT_INTERESTED = "not_interested"
    DO_NOT_CONTACT = "do_not_contact"
    HOT = "hot"
    SENT = "sent"


class EmailStatus(str, enum.Enum):
    DRAFT = "draft"
    QUEUED = "queued"
    SENT = "sent"
    FAILED = "failed"
    BOUNCED = "bounced"
    REPLIED = "replied"
    OPTED_OUT = "opted_out"
    SKIPPED = "skipped"


class CallOutcome(str, enum.Enum):
    INTERESTED_SEND_PREVIEW = "interested_send_preview"
    CALLBACK_SCHEDULED = "callback_scheduled"
    NOT_INTERESTED = "not_interested"
    DO_NOT_CALL = "do_not_call"
    NO_ANSWER = "no_answer"
    VOICEMAIL = "voicemail"
    WRONG_NUMBER = "wrong_number"
    INCOMPLETE = "incomplete"


class JobStatus(str, enum.Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class JobKind(str, enum.Enum):
    SCRAPE = "scrape"
    ENRICH = "enrich"
    EMAIL_CAMPAIGN = "email_campaign"
    CALL_CAMPAIGN = "call_campaign"
    GENERATE_SITE = "generate_site"
    FOLLOW_UP = "follow_up"
    INBOX_SYNC = "inbox_sync"
    VIEWED_FOLLOW_UP = "viewed_follow_up"


class Language(str, enum.Enum):
    HINGLISH = "hinglish"
    MARATHI = "marathi"
    ENGLISH = "english"


# ---- Enums (whatsapp-engine) ----

class SendStatus(str, enum.Enum):
    SENT = "sent"
    DELIVERED = "delivered"
    READ = "read"
    FAILED = "failed"


class MessageIntent(str, enum.Enum):
    INTERESTED = "interested"
    QUESTION = "question"
    SEND_PREVIEW = "send_preview"
    NOT_INTERESTED = "not_interested"
    OPT_OUT = "opt_out"
    WRONG_NUMBER = "wrong_number"
    UNKNOWN = "unknown"


class MessageStatus(str, enum.Enum):
    SENT = "sent"
    DELIVERED = "delivered"
    READ = "read"
    FAILED = "failed"
    QUEUED = "queued"
    DRAFT = "draft"
    RECEIVED = "received"
    SKIPPED = "skipped"
    SENDING = "sending"


class MessageDirection(str, enum.Enum):
    INBOUND = "inbound"
    OUTBOUND = "outbound"


# ---- Core Tables ----

class Lead(Base):
    """Unified lead table combining CRM and WhatsApp engine fields."""

    __tablename__ = "leads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    business_name: Mapped[str] = mapped_column(String(200), nullable=True, default="")
    category: Mapped[str] = mapped_column(String(80), default="", index=True)
    city: Mapped[str] = mapped_column(String(80), default="", index=True)
    area: Mapped[str] = mapped_column(String(120), default="")

    # Email fields (mediahouse-os)
    email: Mapped[str] = mapped_column(String(255), default="", index=True)
    phone: Mapped[str] = mapped_column(String(40), default="", index=True)
    whatsapp: Mapped[str] = mapped_column(String(40), default="")

    # Website / web fields
    website: Mapped[str] = mapped_column(String(400), default="")
    website_url: Mapped[str] = mapped_column(String(400), default="", index=True)
    domain: Mapped[str] = mapped_column(String(200), default="", index=True)
    instagram: Mapped[str] = mapped_column(String(200), default="")
    facebook: Mapped[str] = mapped_column(String(300), default="")
    address: Mapped[str] = mapped_column(String(400), default="")
    maps_url: Mapped[str] = mapped_column(String(400), default="")

    source: Mapped[str] = mapped_column(String(60), default="manual", index=True)
    source_url: Mapped[str] = mapped_column(String(400), default="")

    # Website gaps (mediahouse-os personalization)
    has_website: Mapped[bool] = mapped_column(Boolean, default=False)
    website_gaps: Mapped[str] = mapped_column(Text, default="")  # comma separated tags
    website_score: Mapped[int] = mapped_column(Integer, default=0)
    score: Mapped[int] = mapped_column(Integer, default=0, index=True)
    score_reason: Mapped[str] = mapped_column(Text, default="")

    # Status
    status: Mapped[str] = mapped_column(String(30), default=LeadStatus.NEW.value, index=True)
    language: Mapped[str] = mapped_column(String(10), default=Language.HINGLISH.value)
    is_medical: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    opted_out: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    do_not_call: Mapped[bool] = mapped_column(Boolean, default=False, index=True)

    # WhatsApp engine specific
    last_sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    follow_ups_sent: Mapped[int] = mapped_column(Integer, default=0)
    opted_out_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    opted_out_reason: Mapped[str] = mapped_column(Text, default="")
    preview_url: Mapped[str] = mapped_column(String(400), default="")
    needs_founder: Mapped[bool] = mapped_column(Boolean, default=False)
    contact_name: Mapped[str] = mapped_column(String(200), default="")

    observation_gap: Mapped[str] = mapped_column(String(500), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    raw: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)

    # Relationships
    emails: Mapped[list["OutreachEmail"]] = relationship(back_populates="lead", cascade="all, delete-orphan")
    calls: Mapped[list["CallLog"]] = relationship(back_populates="lead", cascade="all, delete-orphan")
    whatsapp_messages: Mapped[list["WhatsAppMessage"]] = relationship(
        back_populates="lead", cascade="all, delete-orphan"
    )
    messages: Mapped[list["Message"]] = relationship(back_populates="lead", cascade="all, delete-orphan")
    sites: Mapped[list["GeneratedSite"]] = relationship(back_populates="lead", cascade="all, delete-orphan")


class Message(Base):
    """WhatsApp message (lightweight log, separate from SendLedger pacing)."""

    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    body: Mapped[str] = mapped_column(Text, default="")
    direction: Mapped[str] = mapped_column(String(20), default="outbound", index=True)
    status: Mapped[str] = mapped_column(SAEnum(MessageStatus), default=MessageStatus.DRAFT, index=True)
    intent: Mapped[str] = mapped_column(SAEnum(MessageIntent), default=MessageIntent.SEND_PREVIEW, index=True)
    dry_run: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    scheduled_for: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True, index=True)
    error: Mapped[str] = mapped_column(Text, default="")
    wa_message_id: Mapped[str] = mapped_column(String(200), default="", index=True)
    is_follow_up: Mapped[bool] = mapped_column(Boolean, default=False)

    lead: Mapped[Lead] = relationship(back_populates="messages")


class WhatsAppMessage(Base):
    """WhatsApp message log (from whatsapp-engine)."""

    __tablename__ = "whatsapp_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    to_phone: Mapped[str] = mapped_column(String(40), default="")
    from_phone: Mapped[str] = mapped_column(String(40), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default=SendStatus.SENT.value, index=True)
    intent: Mapped[str] = mapped_column(String(20), default=MessageIntent.SEND_PREVIEW.value, index=True)
    dry_run: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)

    lead: Mapped[Lead] = relationship(back_populates="whatsapp_messages")


class OutreachEmail(Base):
    """Email outreach (from mediahouse-os)."""

    __tablename__ = "outreach_emails"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    to_email: Mapped[str] = mapped_column(String(255), default="")
    subject: Mapped[str] = mapped_column(String(300), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    step: Mapped[int] = mapped_column(Integer, default=1)  # 1..3 follow-up sequence
    status: Mapped[str] = mapped_column(String(20), default=EmailStatus.DRAFT.value, index=True)
    provider_message_id: Mapped[str] = mapped_column(String(200), default="")
    error: Mapped[str] = mapped_column(Text, default="")
    dry_run: Mapped[bool] = mapped_column(Boolean, default=True)
    scheduled_for: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    replied_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)

    lead: Mapped[Lead] = relationship(back_populates="emails")


class CallLog(Base):
    """Call log (from mediahouse-os)."""

    __tablename__ = "call_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    to_number: Mapped[str] = mapped_column(String(40), default="")
    language: Mapped[str] = mapped_column(String(10), default="hinglish")
    mode: Mapped[str] = mapped_column(String(20), default="browser")  # browser | sip
    outcome: Mapped[str] = mapped_column(String(40), default=CallOutcome.INCOMPLETE.value, index=True)
    objection: Mapped[str] = mapped_column(String(60), default="")
    duration_seconds: Mapped[float] = mapped_column(Float, default=0.0)
    transcript: Mapped[str] = mapped_column(Text, default="")  # JSON list of turns
    summary: Mapped[str] = mapped_column(Text, default="")
    recording_path: Mapped[str] = mapped_column(String(400), default="")
    callback_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    dry_run: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)

    lead: Mapped[Lead] = relationship(back_populates="calls")


class GeneratedSite(Base):
    """Generated preview site / landing page."""

    __tablename__ = "generated_sites"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    lead_id: Mapped[int | None] = mapped_column(ForeignKey("leads.id", ondelete="SET NULL"), nullable=True, index=True)
    slug: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    business_name: Mapped[str] = mapped_column(String(200), default="")
    language: Mapped[str] = mapped_column(String(10), default="en")
    html: Mapped[str] = mapped_column(Text, default="")
    file_path: Mapped[str] = mapped_column(String(400), default="")
    url_path: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)

    lead: Mapped[Lead | None] = relationship(back_populates="sites")


class SiteView(Base):
    """One open of a generated preview page, keyed by slug."""

    __tablename__ = "site_views"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(120), index=True, default="")
    site_id: Mapped[int | None] = mapped_column(
        ForeignKey("generated_sites.id", ondelete="SET NULL"), nullable=True
    )
    lead_id: Mapped[int | None] = mapped_column(
        ForeignKey("leads.id", ondelete="SET NULL"), nullable=True, index=True
    )
    first_view_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    last_view_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    view_count: Mapped[int] = mapped_column(Integer, default=1)
    followup_job_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source: Mapped[str] = mapped_column(String(60), default="")


class Job(Base):
    """Job queue (from mediahouse-os)."""

    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(40), default=JobKind.SCRAPE.value, index=True)
    payload: Mapped[str] = mapped_column(Text, default="{}")  # JSON
    status: Mapped[str] = mapped_column(String(20), default=JobStatus.PENDING.value, index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    priority: Mapped[int] = mapped_column(Integer, default=100)
    run_after: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
    result: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str] = mapped_column(Text, default="")
    parent_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class OptOut(Base):
    """Unified opt-out table."""

    __tablename__ = "opt_outs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(255), default="", index=True)
    phone: Mapped[str] = mapped_column(String(40), default="", index=True)
    channel: Mapped[str] = mapped_column(String(20), default="all")  # email | call | all
    reason: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)

    __table_args__ = (UniqueConstraint("email", "phone", "channel", name="uq_optout_identity"),)


class Setting(Base):
    """Runtime overrides edited from the Settings panel (never secrets in git)."""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)


# WhatsApp-specific tables (from whatsapp-engine)

class SendLedger(Base):
    """Append-only send ledger for pacing/cap tracking."""

    __tablename__ = "send_ledger"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    message_id: Mapped[int] = mapped_column(Integer, nullable=True)
    e164: Mapped[str] = mapped_column(String(20), default="")
    mode: Mapped[str] = mapped_column(String(20), default="dry_run")
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    attempt_number: Mapped[int] = mapped_column(Integer, default=1)
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    warmed_up_for_day: Mapped[int] = mapped_column(Integer, default=1)  # day number from first entry
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class ProcessedWebhook(Base):
    """Meta webhook retry idempotency."""

    __tablename__ = "processed_webhooks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    webhook_id: Mapped[str] = mapped_column(String(128), unique=True, index=True, nullable=True)
    event_id: Mapped[str] = mapped_column(String(128), unique=True, index=True, nullable=True)
    external_id: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class BlacklistedPhone(Base):
    """Phone suppression table."""

    __tablename__ = "blacklisted_phones"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    phone_e164: Mapped[str] = mapped_column(String(20), unique=True, index=True)
    reason: Mapped[str] = mapped_column(String(100), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
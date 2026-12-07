"""Email engine: composition, gating, transport injection and the drip timing."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.models import EmailStatus, Lead, OutreachEmail
from app.services import emailer
from app.services.emailer import (
    FOLLOW_UP_DAYS,
    next_step_for,
    offline_email,
    pause_on_reply,
    send_email,
    verify_email,
    verify_syntax,
)


def make_lead(**overrides) -> Lead:
    defaults = dict(
        business_name="Studio Nine Interiors",
        category="interior designer",
        city="Pune",
        email="ravi@studio9.in",
        phone="9822012345",
        website="https://studio9.in",
        domain="studio9.in",
        has_website=True,
        website_gaps="not_mobile",
        language="hinglish",
    )
    defaults.update(overrides)
    return Lead(**defaults)


def test_offline_copy_mentions_the_gap_and_whatsapp():
    lead = make_lead()
    subject, body = offline_email(lead, step=1)
    assert "Studio Nine Interiors" in subject
    assert "mobile" in body.lower()
    assert "8208271038" in body.replace(" ", "")
    assert "free" in body.lower()


def test_offline_copy_is_shorter_on_the_last_step():
    lead = make_lead()
    first = offline_email(lead, step=1)[1]
    last = offline_email(lead, step=3)[1]
    assert len(last) < len(first)


def test_verify_email_rejects_bad_syntax_without_network():
    result = verify_email("not-an-email")
    assert result.ok is False
    assert result.syntax_ok is False


def test_verify_email_uses_injected_resolver():
    class FakeAnswer:
        def __init__(self, host):
            self.exchange = host
            self.preference = 10

    class FakeResolver:
        def __init__(self, records=None):
            self.records = records or []
            self.lifetime = 0

        def resolve(self, domain, kind):
            if not self.records:
                raise RuntimeError("NXDOMAIN")
            return [FakeAnswer(host) for host in self.records]

    assert verify_syntax("ravi@studio9.in") is True
    ok = verify_email("ravi@studio9.in", resolver=FakeResolver(["mx.studio9.in."]))
    assert ok.ok is True
    assert ok.mx_records == ["mx.studio9.in"]

    missing = verify_email("ravi@no-mx.in", resolver=FakeResolver())
    assert missing.ok is False
    assert missing.domain_ok is False


async def test_dry_run_composes_and_records_without_sending(db):
    lead = make_lead()
    db.add(lead)
    db.flush()

    result = await send_email(db, lead, step=1, live=False)

    assert result.ok is True and result.dry_run is True
    record = db.query(OutreachEmail).filter_by(lead_id=lead.id).one()
    assert record.status == EmailStatus.SENT.value
    assert record.dry_run is True
    assert record.provider_message_id.startswith("dry-run-")
    assert lead.status == "contacted"


async def test_live_send_uses_the_injected_transport(db, monkeypatch):
    monkeypatch.setattr(emailer.get_settings(), "per_domain_email_cap", 5)
    lead = make_lead()
    db.add(lead)
    db.flush()

    sent: list[object] = []

    async def transport(message):
        sent.append(message)
        return "<abc@studio9.in>"

    result = await send_email(db, lead, step=1, live=True, transport=transport)

    assert result.ok is True and result.dry_run is False
    assert result.message_id == "<abc@studio9.in>"
    assert len(sent) == 1
    message = sent[0]
    assert message["To"] == "ravi@studio9.in"
    assert "List-Unsubscribe" in message
    record = db.query(OutreachEmail).filter_by(lead_id=lead.id).one()
    assert record.status == EmailStatus.SENT.value
    assert record.dry_run is False


async def test_transport_failure_is_recorded_not_raised(db, monkeypatch):
    monkeypatch.setattr(emailer.get_settings(), "per_domain_email_cap", 5)
    lead = make_lead()
    db.add(lead)
    db.flush()

    async def broken(message):
        raise RuntimeError("smtp unavailable")

    result = await send_email(db, lead, step=1, live=True, transport=broken)

    assert result.ok is False
    assert "smtp unavailable" in result.error
    record = db.query(OutreachEmail).filter_by(lead_id=lead.id).one()
    assert record.status == EmailStatus.FAILED.value
    assert "smtp unavailable" in record.error


async def test_blocked_lead_is_recorded_as_skipped(db):
    lead = make_lead(business_name="Smile Dental Clinic", category="dental clinic")
    db.add(lead)
    db.flush()

    result = await send_email(db, lead, step=1, live=False)

    assert result.ok is False
    assert result.blocked == "medical_excluded"
    record = db.query(OutreachEmail).filter_by(lead_id=lead.id).one()
    assert record.status == EmailStatus.SKIPPED.value


def test_next_step_is_not_due_immediately(db):
    lead = make_lead()
    db.add(lead)
    db.flush()
    db.add(
        OutreachEmail(
            lead_id=lead.id,
            to_email=lead.email,
            step=1,
            status=EmailStatus.SENT.value,
            sent_at=datetime.now(timezone.utc),
        )
    )
    db.flush()
    assert next_step_for(lead, db) is None


def test_next_step_becomes_due_after_the_delay(db):
    lead = make_lead()
    db.add(lead)
    db.flush()
    due = datetime.now(timezone.utc) - timedelta(days=FOLLOW_UP_DAYS[2] + 1)
    db.add(
        OutreachEmail(
            lead_id=lead.id,
            to_email=lead.email,
            step=1,
            status=EmailStatus.SENT.value,
            sent_at=due,
        )
    )
    db.flush()
    assert next_step_for(lead, db) == 2


def test_drip_stops_after_three_steps_and_after_a_reply(db):
    lead = make_lead()
    db.add(lead)
    db.flush()
    old = datetime.now(timezone.utc) - timedelta(days=30)

    for step in (1, 2, 3):
        db.add(
            OutreachEmail(
                lead_id=lead.id, to_email=lead.email, step=step,
                status=EmailStatus.SENT.value, sent_at=old,
            )
        )
    db.flush()
    assert next_step_for(lead, db) is None

    db.query(OutreachEmail).delete()
    db.flush()
    db.add(
        OutreachEmail(
            lead_id=lead.id, to_email=lead.email, step=1,
            status=EmailStatus.SENT.value, sent_at=old,
            replied_at=datetime.now(timezone.utc),
        )
    )
    db.flush()
    assert next_step_for(lead, db) is None


def test_pause_on_reply_marks_pending_messages(db):
    lead = make_lead()
    db.add(lead)
    db.flush()
    db.add(
        OutreachEmail(
            lead_id=lead.id, to_email=lead.email, step=2, status=EmailStatus.QUEUED.value
        )
    )
    db.flush()

    assert pause_on_reply(db, lead.email) == 1
    assert db.query(OutreachEmail).filter_by(lead_id=lead.id).one().replied_at is not None

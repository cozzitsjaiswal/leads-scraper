"""Compliance gates: medical exclusion, opt-outs and send throttles."""

from __future__ import annotations

import pytest

from app.config import get_settings
from app.models import EmailStatus, Lead, OutreachEmail, utcnow
from app.safety import (
    Blocked,
    assert_can_call,
    assert_can_email,
    is_medical,
    is_opted_out,
    normalize_domain,
    normalize_email,
    normalize_phone,
    record_opt_out,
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


def test_medical_detection_covers_clinics_and_doctors():
    assert is_medical("Shree Dental Clinic") is True
    assert is_medical("Dr. Kulkarni Orthopaedic") is True
    assert is_medical("Pune Multispeciality Hospital") is True
    assert is_medical("Ayurved Panchakarma Centre") is True
    assert is_medical("Studio Nine Interiors") is False
    assert is_medical("Sharma Gym & Fitness") is False
    assert is_medical("") is False


def test_identity_normalisation():
    assert normalize_email("  Ravi@Studio9.IN ") == "ravi@studio9.in"
    assert normalize_phone("+91 98220 12345") == "9822012345"
    assert normalize_phone("0091-9822012345") == "9822012345"
    assert normalize_phone("(020) 4567 8901") == "2045678901"
    assert normalize_phone("") == ""
    assert normalize_domain("https://www.Studio9.in/about?x=1") == "studio9.in"


def test_assert_can_email_blocks_medical_even_when_opted_in(db):
    lead = make_lead(business_name="Smile Dental Clinic", category="dental clinic")
    db.add(lead)
    db.flush()
    with pytest.raises(Blocked) as blocked:
        assert_can_email(db, lead, live=False)
    assert blocked.value.reason == "medical_excluded"


def test_assert_can_email_blocks_invalid_address(db):
    lead = make_lead(email="not-an-email")
    db.add(lead)
    db.flush()
    with pytest.raises(Blocked) as blocked:
        assert_can_email(db, lead, live=False)
    assert blocked.value.reason == "invalid_email"


def test_assert_can_email_allows_dry_run_without_limits(db):
    lead = make_lead()
    db.add(lead)
    db.flush()
    assert_can_email(db, lead, live=False)  # must not raise


def test_opt_out_stops_email_and_call_immediately(db):
    lead = make_lead()
    db.add(lead)
    db.flush()
    record_opt_out(db, email=lead.email, phone=lead.phone, channel="all", reason="test")
    db.flush()

    assert is_opted_out(db, email=lead.email) is True
    assert is_opted_out(db, phone=lead.phone, channel="call") is True
    assert lead.opted_out is True and lead.do_not_call is True
    assert lead.status == "do_not_contact"

    with pytest.raises(Blocked):
        assert_can_email(db, lead, live=False)
    with pytest.raises(Blocked):
        assert_can_call(db, lead, live=False)


def test_email_only_opt_out_leaves_calls_allowed(db):
    lead = make_lead()
    db.add(lead)
    db.flush()
    record_opt_out(db, email=lead.email, channel="email", reason="unsubscribe")
    db.flush()

    assert is_opted_out(db, email=lead.email, channel="email") is True
    assert is_opted_out(db, email=lead.email, channel="call") is False
    with pytest.raises(Blocked):
        assert_can_email(db, lead, live=False)
    assert_can_call(db, lead, live=False)  # calls are still permitted


def test_daily_cap_blocks_live_sending(db, monkeypatch):
    monkeypatch.setattr(get_settings(), "daily_email_cap", 2)
    lead = make_lead()
    db.add(lead)
    db.flush()
    for _ in range(2):
        db.add(
            OutreachEmail(
                lead_id=lead.id,
                to_email="someone@other.in",
                step=1,
                status=EmailStatus.SENT.value,
                sent_at=utcnow(),
            )
        )
    db.flush()

    with pytest.raises(Blocked) as blocked:
        assert_can_email(db, lead, live=True)
    assert blocked.value.reason == "daily_cap"


def test_per_domain_cap_blocks_repeat_domain(db):
    lead = make_lead()
    db.add(lead)
    db.flush()
    for _ in range(2):
        db.add(
            OutreachEmail(
                lead_id=lead.id,
                to_email="info@studio9.in",
                step=1,
                status=EmailStatus.SENT.value,
                sent_at=utcnow(),
            )
        )
    db.flush()

    with pytest.raises(Blocked) as blocked:
        assert_can_email(db, lead, live=True)
    assert blocked.value.reason == "domain_cap"


def test_live_calls_require_sip_trunk(db):
    lead = make_lead()
    db.add(lead)
    db.flush()
    with pytest.raises(Blocked) as blocked:
        assert_can_call(db, lead, live=True)
    assert blocked.value.reason == "browser_only"


def test_call_blocked_without_phone(db):
    lead = make_lead(phone="")
    db.add(lead)
    db.flush()
    with pytest.raises(Blocked) as blocked:
        assert_can_call(db, lead, live=False)
    assert blocked.value.reason == "no_phone"

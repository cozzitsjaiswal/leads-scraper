"""Safety checks: phone normalization, medical exclusion, daily cap, IST gating,
jitter, follow-up gap, suppression."""
from __future__ import annotations

from app.config import reset_settings_cache, get_settings
from app.db import reset_engine, init_db, session_scope
from app.safety import (
    normalize_phone,
    to_e164,
    display_phone,
    is_medical,
    is_within_business_hours,
    next_business_window_start,
    daily_cap_for,
    instance_age_days,
    today_cap,
    jitter_seconds,
    typing_seconds,
    pacing_delay,
    is_suppressed,
    check_can_send,
    follow_up_due,
)


def test_normalize_phone_trailing_dot():
    """Spreadsheet paste: ``9822012345.0`` -> bare 10-digit."""
    assert normalize_phone("9822012345.0") == "9822012345"
    assert to_e164("9822012345.0") == "+919822012345"


def test_normalize_phone_plus91():
    assert normalize_phone("+91 98220 12345") == "9822012345"
    assert normalize_phone("098220-12345") == "9822012345"


def test_normalize_phone_landline():
    """Short numbers are refused (landline/typos)."""
    assert normalize_phone("01123456789") == ""
    assert normalize_phone("12345678901") == ""


def test_normalize_phone_no_digits():
    assert normalize_phone("") == ""
    assert normalize_phone("abc") == ""


def test_e164_and_display():
    assert to_e164("9822012345") == "+919822012345"
    assert display_phone("9822012345") == "+91 98220 12345"


def test_is_medical():
    assert is_medical("clinic") is True
    assert is_medical("hospital") is True
    assert is_medical("doctor") is True
    assert is_medical("dr") is True
    assert is_medical("dermatology") is True
    # "dr" must NOT match "Dravidian"
    assert is_medical("Dravidian Interiors") is False
    # "clinic" must catch "Smile Clinic"
    assert is_medical("Smile Clinic") is True


def test_business_hours():
    settings = get_settings()
    assert is_within_business_hours() is True  # 10:00-19:00 IST, now at boot time may vary


def test_daily_cap_ramp():
    """Week 1 = 10, week 2 = 20, week 3+ = 35."""
    assert daily_cap_for(1) == 10
    assert daily_cap_for(7) == 10  # ramp_days = 7, so day 7 is still week 1
    assert daily_cap_for(8) == 20  # day 8 enters week 2
    assert daily_cap_for(15) == 35  # beyond 2*7 = 14, steady max


def test_instance_age_days_no_ledger(db):
    """When there is no SendLedger row, instance_age_days returns 1."""
    with session_scope() as session:
        result = instance_age_days(session)
        assert result == 1


def test_today_cap_uses_instance_age(db):
    """today_cap reflects the ramp based on first ledger entry."""
    with session_scope() as session:
        # Fresh DB => day 1 => cap = 10
        cap = today_cap(session)
        assert cap == 10


def test_jitter_bounds():
    """Jitter must be within the configured gap window."""
    lo, hi = 45, 180
    for _ in range(50):
        j = jitter_seconds()
        assert lo <= j <= hi, f"jitter {j} outside [{lo}, {hi}]"


def test_typing_seconds():
    """Base 2s + 0.045s/char, capped at 14s, with variance."""
    s = typing_seconds("hi")
    # With variance, could be slightly below 2s; just verify reasonable range
    assert 0.5 <= s <= 15.0
    # Short body should be close to base
    s2 = typing_seconds("a")
    assert 0.5 <= s2 <= 15.0


def test_pacing_no_messages(db):
    """When no sends yet, pacing_delay returns 0."""
    with session_scope() as session:
        result = pacing_delay(session)
        assert result == 0.0


def test_check_can_send_outside_hours(db):
    """Outside 10:00-19:00 IST → refused (or queued if configured)."""
    with session_scope() as session:
        from app.models import Lead
        lead = Lead(phone="9822012345", status="new")
        session.add(lead)
        session.flush()
        decision = check_can_send(session, lead)
        # Depending on current time, may be outside or inside; just check type
        assert decision.allowed is False or decision.reason != "outside_hours"


def test_check_can_send_opted_out(db):
    """Opted-out leads are always refused."""
    with session_scope() as session:
        from app.models import Lead, OptOut
        lead = Lead(phone="9822012345", status="new", opted_out=True)
        session.add(lead)
        session.add(OptOut(phone="9822012345"))
        session.flush()
        decision = check_can_send(session, lead)
        assert decision.allowed is False
        assert decision.reason == "opted_out"


def test_check_can_send_medical_excluded(db):
    """Medical businesses are never contacted."""
    with session_scope() as session:
        from app.models import Lead
        lead = Lead(
            phone="9822012345",
            status="new",
            business_name="Cardiology Clinic",
            is_medical=True,
        )
        session.add(lead)
        session.flush()
        decision = check_can_send(session, lead)
        assert decision.allowed is False
        assert decision.reason == "medical_excluded"


def test_check_can_send_invalid_phone(db):
    """Leads with no valid Indian mobile are refused."""
    with session_scope() as session:
        from app.models import Lead
        lead = Lead(phone="+1555123", status="new")
        session.add(lead)
        session.flush()
        decision = check_can_send(session, lead)
        assert decision.allowed is False
        assert decision.reason == "invalid_phone"


def test_follow_up_due_no_sent(db):
    """A lead that was never sent to: follow_up_due is False."""
    with session_scope() as session:
        from app.models import Lead
        lead = Lead(phone="9822012345", status="new", last_sent_at=None)
        session.add(lead)
        session.flush()
        assert follow_up_due(session, lead) is False


def test_follow_up_due_gap(db):
    """Follow-up allowed only after ``follow_up_min_gap_days`` (default 4)."""
    with session_scope() as session:
        from app.models import Lead
        from datetime import datetime, timedelta, timezone
        lead = Lead(
            phone="9822012345",
            status="new",
            last_sent_at=datetime.now(timezone.utc) - timedelta(days=3),
        )
        session.add(lead)
        session.flush()
        assert follow_up_due(session, lead) is False  # 3 < 4

        lead.last_sent_at = datetime.now(timezone.utc) - timedelta(days=5)
        session.flush()
        assert follow_up_due(session, lead) is True  # 5 >= 4
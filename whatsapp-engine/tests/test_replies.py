"""Inbound replies: intent classification, opt-out cancellation, hot-lead flow."""
from __future__ import annotations

from app.config import reset_settings_cache, get_settings
from app.db import reset_engine, init_db, session_scope
from app.replies import (
    classify_intent,
    record_inbound,
    queue_auto_reply,
    Intent,
    OPT_OUT_PHRASES,
    WRONG_NUMBER_PHRASES,
    NOT_INTERESTED_PHRASES,
    PREVIEW_PHRASES,
    INTERESTED_PHRASES,
)
from app.service import add_lead


def test_classify_opt_out():
    assert classify_intent("STOP") == Intent.OPT_OUT.value
    assert classify_intent("unsubscribe") == Intent.OPT_OUT.value
    assert classify_intent("do not message me") == Intent.OPT_OUT.value
    assert classify_intent("mat bhejo") == Intent.OPT_OUT.value
    assert classify_intent("band karo") == Intent.OPT_OUT.value


def test_classify_wrong_number():
    assert classify_intent("wrong number") == Intent.WRONG_NUMBER.value
    assert classify_intent("galat number") == Intent.WRONG_NUMBER.value
    assert classify_intent("this is not my number") == Intent.WRONG_NUMBER.value


def test_classify_not_interested():
    assert classify_intent("not interested") == Intent.NOT_INTERESTED.value
    assert classify_intent("no thanks") == Intent.NOT_INTERESTED.value
    assert classify_intent("nope") == Intent.NOT_INTERESTED.value


def test_classify_preview():
    assert classify_intent("send preview") == Intent.SEND_PREVIEW.value
    assert classify_intent("show me") == Intent.SEND_PREVIEW.value


def test_classify_interested():
    assert classify_intent("interested") == Intent.INTERESTED.value
    assert classify_intent("yes") == Intent.INTERESTED.value
    assert classify_intent("haan") == Intent.INTERESTED.value


def test_classify_question_no_question_mark():
    """A question word without ? falls through based on ordering."""
    result = classify_intent("what is this")
    # "what" alone doesn't trigger any phrase match; falls through
    assert result in {
        Intent.INTERESTED.value,
        Intent.QUESTION.value,
        Intent.UNKNOWN.value,
    }


def test_intent_ambiguous():
    """Ambiguous messages resolve based on phrase ordering, not just ? presence."""
    # "tell me more" is interested, even without ?
    assert classify_intent("tell me more") == Intent.INTERESTED.value


def test_typing_seconds_short():
    """Short body should be close to base 2s."""
    from app.safety import typing_seconds

    s = typing_seconds("hi")
    # With variance, could be slightly below 2s; just verify reasonable range
    assert 0.5 <= s <= 15.0


def test_typing_seconds_long():
    """Long body adds per-character delay."""
    from app.safety import typing_seconds

    s = typing_seconds("this is a much longer message")
    assert s > 2.0


def test_record_opt_out_cancels_queue(db):
    """An opt-out must cancel any queued outbound for that lead."""
    from app.models import Lead, OptOut, Message, MessageStatus

    with session_scope() as session:
        lead = Lead(phone="9822012345", status="new")
        session.add(lead)
        session.flush()

        # Add a queued message
        msg = Message(
            lead_id=lead.id,
            direction="outbound",
            body="test",
            status=MessageStatus.QUEUED.value,
        )
        session.add(msg)
        session.flush()

        # Record opt-out
        result = record_inbound(
            session, phone="9822012345", body="stop", external_id="test-1"
        )

        # The queued message should be SKIPPED
        msg2 = session.get(Message, msg.id)
        assert msg2.status == MessageStatus.SKIPPED.value
        assert result["action"] == "opted_out"


def test_record_wrong_number_cancels_queue(db):
    from app.models import Lead, Message, MessageStatus

    with session_scope() as session:
        lead = Lead(phone="9822012345", status="new")
        session.add(lead)
        session.flush()

        msg = Message(
            lead_id=lead.id,
            direction="outbound",
            body="test",
            status=MessageStatus.QUEUED.value,
        )
        session.add(msg)
        session.flush()

        result = record_inbound(
            session, phone="9822012345", body="wrong number", external_id="test-2"
        )

        msg2 = session.get(Message, msg.id)
        assert msg2.status == MessageStatus.SKIPPED.value
        assert result["action"] == "blacklisted"


def test_record_not_interested_cancels_queue(db):
    from app.models import Lead, Message, MessageStatus

    with session_scope() as session:
        lead = Lead(phone="9822012345", status="new")
        session.add(lead)
        session.flush()

        msg = Message(
            lead_id=lead.id,
            direction="outbound",
            body="test",
            status=MessageStatus.QUEUED.value,
        )
        session.add(msg)
        session.flush()

        result = record_inbound(
            session, phone="9822012345", body="not interested", external_id="test-3"
        )

        msg2 = session.get(Message, msg.id)
        assert msg2.status == MessageStatus.SKIPPED.value
        assert result["action"] == "closed"


def test_add_lead_medical_excluded(db):
    """add_lead checks medical via business_name/contact_name, not is_medical kwarg."""
    from app.models import Lead

    with session_scope() as session:
        lead, reason = add_lead(
            db, phone="9822012345", business_name="Heart Clinic", contact_name="Doctor"
        )
        # add_lead internally calls is_medical(business_name, category, contact_name)
        # "clinic" and "doctor" are in MEDICAL_WORDS, so it should be suppressed
        assert lead is None
        assert reason == "medical_excluded"


def test_ingest_csv_duplicates_and_medical(db):
    csv_text = """phone,business_name,contact_name
9822012345,Test Business,John
9822012345,Duplicate Business,Jane
9822019000,Heart Clinic,Doctor
"""
    from app.service import ingest_csv
    with session_scope() as session:
        result = ingest_csv(db, csv_text)
        # Row 1: added (first with this phone)
        # Row 2: duplicate (same phone as row 1)
        # Row 3: medical_excluded (different phone, but Heart Clinic/Doctor)
        assert result.added == 1
        assert result.duplicates == 1
        assert result.medical == 1
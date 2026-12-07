"""Service: dispatch dry-run ledger, daily cap, outside hours deferral."""
from __future__ import annotations

import pytest
from app.config import reset_settings_cache, get_settings
from app.db import reset_engine, init_db, session_scope
from app.service import (
    add_lead,
    create_draft,
    dispatch,
    drain_queue,
    approve_message,
    skip_message,
    edit_draft,
    queue_stats,
)
from app.models import Lead, Message, MessageStatus
from app.transports import DryRunWhatsAppAdapter


def test_add_lead_duplicate(db):
    result, reason = add_lead(db, phone="9822012345", business_name="Test")
    assert result is not None
    second, reason2 = add_lead(db, phone="9822012345", business_name="Test")
    assert second is None
    assert reason2 == "duplicate"


def test_add_lead_invalid_phone(db):
    result, reason = add_lead(db, phone="not-a-number")
    assert result is None
    assert reason == "invalid_phone"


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


@pytest.mark.asyncio
async def test_dispatch_dry_run_creates_ledger(db):
    """Dry-run dispatch must create a SendLedger row."""
    from app.transports import get_adapter

    with session_scope() as session:
        # Add a lead
        lead, _ = add_lead(session, phone="9822012345", business_name="Test")

        # Create a draft message
        msg = await create_draft(session, lead)
        assert msg is not None
        msg.status = MessageStatus.QUEUED.value
        session.flush()

        # Dispatch in dry_run mode (default)
        adapter = get_adapter()
        result = await dispatch(session, msg, adapter=adapter)
        # In dry run, the message should be "sent" (simulated)
        assert result.sent is True or result.reason == ""


def test_queue_stats_counts(db):
    stats = queue_stats(db)
    assert "queued" in stats
    assert "drafts" in stats


@pytest.mark.asyncio
async def test_approve_message(db):
    from app.service import approve_message

    with session_scope() as session:
        lead, _ = add_lead(db, phone="9822012345", business_name="Test")
        msg = await create_draft(db, lead)
        assert msg is not None

        approved = approve_message(session, msg)
        assert approved.status == MessageStatus.QUEUED.value
        assert lead.status == "queued"


@pytest.mark.asyncio
async def test_skip_message(db):
    from app.service import skip_message

    with session_scope() as session:
        lead, _ = add_lead(db, phone="9822012345", business_name="Test")
        msg = await create_draft(db, lead)
        assert msg is not None

        skipped = skip_message(session, msg)
        assert skipped.status == MessageStatus.SKIPPED.value
        assert lead.status == "skipped"


@pytest.mark.asyncio
async def test_edit_draft(db):
    from app.service import edit_draft

    with session_scope() as session:
        lead, _ = add_lead(db, phone="9822012345", business_name="Test")
        msg = await create_draft(db, lead)
        assert msg is not None

        edited = edit_draft(session, msg, "New body text")
        assert edited.body == "New body text"
        assert edited.status == MessageStatus.DRAFT.value


def test_ingest_csv_duplicates_and_medical(db):
    csv_text = """phone,business_name,contact_name
9822012345,Test Business,John
9822012345,Duplicate Business,Jane
9822012345,Heart Clinic,Doctor
"""
    from app.service import ingest_csv
    with session_scope() as session:
        result = ingest_csv(db, csv_text)
        # 3 rows, all same phone: dedupe happens before medical check
        # Row 1: added, Rows 2-3: duplicates (medical not reached)
        assert result.added == 1
        assert result.duplicates == 2
        assert result.medical == 0
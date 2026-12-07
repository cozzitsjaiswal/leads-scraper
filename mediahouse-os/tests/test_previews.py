"""Preview opens: recording the hit and the follow-up it triggers.

The free home page is the whole offer, so an open is the only engagement
signal the funnel produces. These tests pin the two things that were missing:
the hit is stored once per slug, and the first real open nudges the drip.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from fastapi.testclient import TestClient

from app.main import app
from app.models import EmailStatus, GeneratedSite, Lead, OutreachEmail, SiteView
from app.services import previews
from app.services.handlers import handle_viewed_follow_up


@pytest.fixture()
def client():
    # No `with` block: the lifespan would start the worker pool for real.
    return TestClient(app)


def make_lead(db, **overrides) -> Lead:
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
    lead = Lead(**defaults)
    db.add(lead)
    db.commit()
    return lead


def make_site(db, lead: Lead | None, slug: str = "studio-nine-interiors-pune") -> GeneratedSite:
    site = GeneratedSite(
        lead_id=lead.id if lead else None,
        slug=slug,
        business_name=lead.business_name if lead else "Anonymous",
        language="hinglish",
        html="",
        file_path=f"/tmp/{slug}/index.html",
        url_path=f"/previews/{slug}/",
    )
    db.add(site)
    db.commit()
    return site


def test_first_open_creates_a_view_and_queues_one_follow_up(db):
    lead = make_lead(db)
    make_site(db, lead)

    view, job = previews.register_view(db, "studio-nine-interiors-pune")
    db.commit()

    assert view is not None
    assert view.view_count == 1
    assert view.lead_id == lead.id
    assert job is not None
    assert job.kind == "viewed_follow_up"
    assert view.followup_job_id == job.id


def test_reloads_count_up_but_queue_only_one_job(db):
    lead = make_lead(db)
    make_site(db, lead)

    previews.register_view(db, "studio-nine-interiors-pune")
    db.commit()
    second_view, second_job = previews.register_view(db, "studio-nine-interiors-pune")
    third_view, third_job = previews.register_view(db, "studio-nine-interiors-pune")
    db.commit()

    # Counters move, but a reload must not spawn another nudge.
    assert third_view.view_count == 3
    assert second_job is None
    assert third_job is None
    assert second_view.followup_job_id is not None


def test_empty_slug_is_ignored(db):
    view, job = previews.register_view(db, "   ")
    db.commit()
    assert view is None
    assert job is None
    assert db.query(SiteView).count() == 0


def test_open_is_recorded_even_when_the_site_row_is_missing(db):
    """The route 404s on a missing file, so reaching here means a real page.

    A deleted GeneratedSite row must not swallow the open; it just leaves no
    lead to follow up with.
    """
    view, job = previews.register_view(db, "file-only-preview")
    db.commit()
    assert view is not None and view.view_count == 1
    assert view.lead_id is None
    assert job is None


def test_site_without_a_lead_records_the_open_but_queues_nothing(db):
    make_site(db, None, slug="no-lead-preview")

    view, job = previews.register_view(db, "no-lead-preview")
    db.commit()

    assert view is not None and view.view_count == 1
    assert job is None


def test_api_lists_views_alongside_each_site(client, db):
    lead = make_lead(db)
    make_site(db, lead)
    previews.register_view(db, "studio-nine-interiors-pune")
    db.commit()

    item = client.get("/api/sites").json()["items"][0]
    assert item["views"] == 1
    assert item["first_view_at"] is not None
    assert item["follow_up_job_id"] is not None

    detail = client.get("/api/sites/studio-nine-interiors-pune/views").json()
    assert detail["views"] == 1
    assert detail["lead_id"] == lead.id


def test_api_reports_zero_views_for_an_unopened_site(client, db):
    lead = make_lead(db)
    make_site(db, lead)

    item = client.get("/api/sites").json()["items"][0]
    assert item["views"] == 0
    assert item["last_view_at"] is None
    assert client.get("/api/sites/nothing-here/views").json()["views"] == 0


def test_preview_page_route_records_the_open(client, db, tmp_path):
    lead = make_lead(db)
    slug = "studio-nine-interiors-pune"
    target = tmp_path / slug
    target.mkdir()
    (target / "index.html").write_text("<h1>Preview</h1>", encoding="utf-8")

    from app import main

    original = main._previews_root
    main._previews_root = lambda: tmp_path
    try:
        response = client.get(f"/previews/{slug}/")
    finally:
        main._previews_root = original

    assert response.status_code == 200
    assert response.text == "<h1>Preview</h1>"
    # Stored, and never cached: a cached page would hide every later open.
    assert "no-store" in response.headers["cache-control"]

    view = db.query(SiteView).filter_by(slug=slug).first()
    assert view is not None and view.view_count == 1


def test_preview_page_route_skips_browser_prefetches(client, db, tmp_path):
    lead = make_lead(db)
    slug = "studio-nine-interiors-pune"
    target = tmp_path / slug
    target.mkdir()
    (target / "index.html").write_text("<h1>Preview</h1>", encoding="utf-8")

    from app import main

    original = main._previews_root
    main._previews_root = lambda: tmp_path
    try:
        client.get(f"/previews/{slug}/", headers={"Purpose": "prefetch"})
    finally:
        main._previews_root = original

    assert db.query(SiteView).count() == 0


def test_follow_up_sends_the_next_step_early(db, monkeypatch):
    sent: list[int] = []

    async def fake_transport(message):
        sent.append(1)
        return "<test@mediahouse.local>"

    # The handler builds its own message, so patch the transport it reaches.
    import app.services.emailer as emailer_module

    monkeypatch.setattr(emailer_module, "send_via_smtp", lambda message: "<test@mediahouse.local>")
    """A lead sitting on step 1 for less than the drip delay gets step 2."""
    lead = make_lead(db)
    db.add(
        OutreachEmail(
            lead_id=lead.id,
            to_email=lead.email,
            step=1,
            status=EmailStatus.SENT.value,
            sent_at=datetime.now(timezone.utc) - timedelta(hours=2),
            dry_run=True,
        )
    )
    db.commit()

    result = _run_follow_up(db, lead.id)

    assert result["step"] == 2
    assert result["sent"] is True
    step_two = (
        db.query(OutreachEmail)
        .filter_by(lead_id=lead.id, step=2)
        .one()
    )
    assert step_two.status in (EmailStatus.SENT.value, EmailStatus.QUEUED.value)


def test_follow_up_does_nothing_when_no_step_is_due(db):
    lead = make_lead(db)
    result = _run_follow_up(db, lead.id)
    assert result["skipped"] == "no follow-up step due"


def test_follow_up_respects_an_opt_out(db):
    lead = make_lead(db, opted_out=True)
    db.add(
        OutreachEmail(
            lead_id=lead.id,
            to_email=lead.email,
            step=1,
            status=EmailStatus.SENT.value,
            sent_at=datetime.now(timezone.utc) - timedelta(days=3),
            dry_run=True,
        )
    )
    db.commit()

    result = _run_follow_up(db, lead.id)
    assert result["skipped"] == "lead opted out"


def test_follow_up_stops_at_the_end_of_the_sequence(db):
    lead = make_lead(db)
    for step in (1, 2, 3):
        db.add(
            OutreachEmail(
                lead_id=lead.id,
                to_email=lead.email,
                step=step,
                status=EmailStatus.SENT.value,
                sent_at=datetime.now(timezone.utc) - timedelta(days=10 * (4 - step)),
                dry_run=True,
            )
        )
    db.commit()

    result = _run_follow_up(db, lead.id)
    assert result["skipped"] == "no follow-up step due"
    assert db.query(OutreachEmail).filter_by(lead_id=lead.id).count() == 3


def test_follow_up_never_sends_a_reply_to_a_bounced_lead(db):
    lead = make_lead(db)
    db.add(
        OutreachEmail(
            lead_id=lead.id,
            to_email=lead.email,
            step=1,
            status=EmailStatus.BOUNCED.value,
            sent_at=datetime.now(timezone.utc) - timedelta(days=3),
            dry_run=True,
        )
    )
    db.commit()

    result = _run_follow_up(db, lead.id)
    # A bounce is not delivery, so no step counts as "next" and nothing is sent.
    assert result["skipped"] == "no follow-up step due"
    assert db.query(OutreachEmail).filter_by(lead_id=lead.id).count() == 1


def _run_follow_up(db, lead_id: int) -> dict:
    import asyncio

    return asyncio.run(
        handle_viewed_follow_up(
            _FakeJob(),
            {"lead_id": lead_id, "slug": "studio-nine-interiors-pune", "live": True},
        )
    )


class _FakeJob:
    id = 1
    kind = "viewed_follow_up"

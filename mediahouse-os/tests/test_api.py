"""End-to-end HTTP tests: the Command Center talks only through this API."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models import Lead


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


def test_health_reports_counts(client, db):
    make_lead(db)
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["counts"]["leads"] == 1


def test_dashboard_and_favicon_are_served(client):
    page = client.get("/")
    assert page.status_code == 200
    assert "Media House OS" in page.text
    favicon = client.get("/favicon.ico")
    assert favicon.status_code == 204
    # A 204 must be body-less; a body makes uvicorn abort the connection.
    assert favicon.content == b""


def test_leads_can_be_created_listed_and_read(client, db):
    created = client.post(
        "/api/leads",
        json={"business_name": "Pune Interio", "city": "Pune", "category": "interior designer", "phone": "9822012345"},
    )
    assert created.status_code == 201
    lead_id = created.json()["id"]

    listed = client.get("/api/leads", params={"city": "Pune"})
    assert listed.status_code == 200
    body = listed.json()
    assert body["total"] == 1
    assert body["items"][0]["business_name"] == "Pune Interio"
    assert 0 <= body["items"][0]["score"] <= 100

    detail = client.get(f"/api/leads/{lead_id}")
    assert detail.status_code == 200
    assert detail.json()["lead"]["id"] == lead_id
    assert detail.json()["emails"] == []


def test_medical_lead_is_rejected_at_intake(client):
    response = client.post(
        "/api/leads",
        json={"business_name": "Shree Dental Clinic", "category": "dental clinic", "city": "Pune"},
    )
    assert response.status_code == 400
    assert "medical" in response.json()["detail"].lower()


def test_missing_lead_returns_404(client):
    assert client.get("/api/leads/9999").status_code == 404


def test_opt_out_and_rescore(client, db):
    lead = make_lead(db)

    opt_out = client.post(f"/api/leads/{lead.id}/opt-out", params={"channel": "all"})
    assert opt_out.status_code == 200
    db.refresh(lead)
    assert lead.opted_out is True and lead.do_not_call is True

    rescored = client.post(f"/api/leads/{lead.id}/score")
    assert rescored.status_code == 200
    assert rescored.json()["tier"] in {"cold", "warm", "hot"}


def test_command_preview_and_execute(client):
    preview = client.post(
        "/api/command/preview",
        json={"command": "Pune ke 50 interior designers nikalo aur email bhejo"},
    )
    assert preview.status_code == 200
    plan = preview.json()
    assert plan["city"] == "Pune"
    assert [job["kind"] for job in plan["jobs"]] == ["scrape", "enrich", "email_campaign"]

    executed = client.post(
        "/api/command",
        json={"command": "Pune ke 50 interior designers nikalo aur email bhejo", "execute": True},
    )
    assert executed.status_code == 200
    jobs = executed.json()["jobs"]
    assert len(jobs) == 3
    assert all(job["status"] == "pending" for job in jobs)

    listed = client.get("/api/jobs")
    assert len(listed.json()["items"]) == 3


def test_job_cancel(client):
    created = client.post("/api/campaigns/email", json={"limit": 5})
    job_id = created.json()["id"]

    cancelled = client.post(f"/api/jobs/{job_id}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert client.post("/api/jobs/9999/cancel").status_code == 404


def test_campaign_stats_shape(client, db):
    make_lead(db)
    stats = client.get("/api/campaigns/stats")
    assert stats.status_code == 200
    body = stats.json()
    assert set(body) == {"emails", "calls", "leads"}


def test_voice_status_is_offline_capable(client):
    body = client.get("/api/voice/status").json()
    assert body["telephony"]["mode"] == "browser"
    assert body["stt"]["browser"] is True
    assert body["tts"]["browser"] is True
    assert body["llm"]["provider"] == "offline"


def test_browser_call_flow_end_to_end(client, db):
    lead = make_lead(db)

    started = client.post("/api/calls/start", json={"lead_id": lead.id})
    assert started.status_code == 200
    opening = started.json()
    assert opening["stage"] == "greeting"
    assert "Studio Nine Interiors" in opening["say"]
    assert opening["dry_run"] is True
    session_id = opening["session_id"]

    turn = client.post("/api/calls/turn", json={"session_id": session_id, "text": "call mat karo"})
    assert turn.status_code == 200
    body = turn.json()
    assert body["done"] is True
    assert body["outcome"] == "do_not_call"
    assert "call_log_id" in body

    db.refresh(lead)
    assert lead.do_not_call is True

    calls = client.get("/api/calls").json()["items"]
    assert calls[0]["outcome"] == "do_not_call"
    assert calls[0]["transcript"]


def test_call_cannot_start_for_a_suppressed_lead(client, db):
    lead = make_lead(db)
    client.post(f"/api/leads/{lead.id}/opt-out", params={"channel": "all"})

    response = client.post("/api/calls/start", json={"lead_id": lead.id})
    assert response.status_code == 403
    assert "do_not_call" in response.json()["detail"]


def test_preview_site_is_generated_and_served(client, db):
    lead = make_lead(db)

    created = client.post(f"/api/sites/lead/{lead.id}")
    assert created.status_code == 200
    body = created.json()
    assert body["slug"] == "studio-nine-interiors-pune"
    assert body["url"] == "/previews/studio-nine-interiors-pune/"

    page = client.get(body["url"])
    assert page.status_code == 200
    assert "Studio Nine Interiors" in page.text
    assert "wa.me/919822012345" in page.text

    sites = client.get("/api/sites").json()["items"]
    assert sites[0]["slug"] == body["slug"]


def test_missing_preview_returns_404(client):
    assert client.get("/previews/does-not-exist/").status_code == 404


def test_settings_round_trip(client):
    current = client.get("/api/settings").json()
    assert current["dry_run_email"] is True

    updated = client.post("/api/settings", json={"daily_email_cap": 25})
    assert updated.status_code == 200
    assert client.get("/api/settings").json()["daily_email_cap"] == 25

    client.post("/api/settings", json={"daily_email_cap": current["daily_email_cap"]})


def test_events_snapshot(client):
    assert client.get("/api/events").status_code == 200

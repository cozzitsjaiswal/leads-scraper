"""The Settings panel must not save a choice this machine cannot run.

A saved value that needs a missing key, a missing binary or an unwired code
path used to persist silently and then fail at call time. These tests pin the
two halves of the guard: refusing the save, and healing a stale row at startup.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app.api import load_persisted_settings
from app.config import get_settings
from app.db import session_scope
from app.main import app
from app.models import Setting
from app.services.capabilities import unavailable_reason


@pytest.fixture()
def client():
    return TestClient(app)


@pytest.fixture(autouse=True)
def _clean_voice_settings():
    """Each test starts from the shipped defaults and leaves them behind."""

    settings = get_settings()
    before = (settings.voice_mode, settings.llm_provider)
    yield
    settings.voice_mode, settings.llm_provider = before


# --- refusing what cannot run ----------------------------------------------


def test_sip_mode_is_refused_while_not_connected(client):
    response = client.post("/api/settings", json={"voice_mode": "sip"})

    assert response.status_code == 400
    assert "Live calling is not connected yet" in response.json()["detail"]
    assert client.get("/api/settings").json()["voice_mode"] == "browser"


def test_gemini_without_a_key_is_refused(client):
    settings = get_settings()
    assert settings.gemini_api_key == ""  # the test environment ships no key

    response = client.post("/api/settings", json={"llm_provider": "gemini"})

    assert response.status_code == 400
    assert "GEMINI_API_KEY" in response.json()["detail"]
    assert client.get("/api/settings").json()["llm_provider"] == "offline"


def test_groq_without_a_key_is_refused(client):
    response = client.post("/api/settings", json={"llm_provider": "groq"})

    assert response.status_code == 400
    assert "GROQ_API_KEY" in response.json()["detail"]


def test_installed_check_runs_before_the_trunk_check(monkeypatch):
    """A trunk alone must not make sip look runnable."""

    settings = get_settings()
    monkeypatch.setattr(settings, "sip_trunk_host", "sip.example.com", raising=False)

    reason = unavailable_reason("voice_mode", "sip", settings)

    assert reason is not None
    assert "not connected yet" in reason


# --- allowing what does work ----------------------------------------------


def test_browser_and_offline_are_saved(client):
    response = client.post(
        "/api/settings", json={"voice_mode": "browser", "llm_provider": "offline"}
    )

    assert response.status_code == 200
    body = client.get("/api/settings").json()
    assert body["voice_mode"] == "browser"
    assert body["llm_provider"] == "offline"


def test_unknown_provider_is_refused_not_stored(client):
    response = client.post("/api/settings", json={"llm_provider": "paid-magic"})

    assert response.status_code == 400
    assert client.get("/api/settings").json()["llm_provider"] == "offline"


def test_a_valid_change_survives_when_another_key_is_invalid(client):
    """A refused save must not half-apply the rest of the payload."""

    response = client.post(
        "/api/settings", json={"voice_mode": "sip", "daily_email_cap": 7}
    )

    assert response.status_code == 400
    # The whole request is rejected: no partial write.
    assert client.get("/api/settings").json()["daily_email_cap"] != 7


# --- healing a stale row at startup ---------------------------------------


def test_stale_sip_row_is_reset_on_startup():
    with session_scope() as db:
        db.add(Setting(key="voice_mode", value=json.dumps("sip")))
        db.commit()

        load_persisted_settings(db)

        row = db.get(Setting, "voice_mode")
        assert json.loads(row.value) == "browser"
        assert get_settings().voice_mode == "browser"


def test_stale_gemini_row_is_reset_on_startup():
    with session_scope() as db:
        db.add(Setting(key="llm_provider", value=json.dumps("gemini")))
        db.commit()

        load_persisted_settings(db)

        row = db.get(Setting, "llm_provider")
        assert json.loads(row.value) == "offline"
        assert get_settings().llm_provider == "offline"


def test_a_runnable_saved_row_is_still_applied():
    """The heal must not throw away choices that do work."""

    with session_scope() as db:
        db.add(Setting(key="daily_email_cap", value=json.dumps(17)))
        db.commit()

        load_persisted_settings(db)

        assert get_settings().daily_email_cap == 17


def test_calls_endpoint_reports_browser_even_when_sip_is_saved(client, db):
    from tests.test_api import make_lead  # reuse the fully-scored lead builder

    lead = make_lead(db)
    db.commit()
    get_settings().voice_mode = "sip"  # pretend a stale value survived

    response = client.post("/api/calls/start", json={"lead_id": lead.id})

    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "browser"
    assert body["configured_mode"] == "sip"
    assert body["live_connected"] is False

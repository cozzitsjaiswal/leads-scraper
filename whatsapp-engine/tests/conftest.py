"""Test fixtures: every test gets its own SQLite file and its own settings.

The app caches settings and the engine in module globals, so the fixtures have
to reset both. Without that, the first test's database would leak into the
next one and a passing suite would prove nothing.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# A test must never be able to reach the network or a real number.
os.environ.setdefault("API_TOKEN", "test-token")
os.environ.setdefault("SEND_MODE", "dry_run")
os.environ.setdefault("WORKER_ENABLED", "false")
os.environ.setdefault("LLM_PROVIDER", "offline")


@pytest.fixture()
def settings(tmp_path, monkeypatch):
    """Fresh settings pointing at a temp database."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    monkeypatch.setenv("API_TOKEN", "test-token")
    monkeypatch.setenv("SEND_MODE", "dry_run")
    monkeypatch.setenv("WORKER_ENABLED", "false")
    monkeypatch.setenv("LLM_PROVIDER", "offline")
    monkeypatch.setenv("META_ACCESS_TOKEN", "")
    monkeypatch.setenv("META_PHONE_NUMBER_ID", "")
    monkeypatch.setenv("META_WEBHOOK_SECRET", "")
    monkeypatch.setenv("META_VERIFY_TOKEN", "")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setenv("HOT_LEAD_WEBHOOK_URL", "")

    from app import config as config_module
    from app import db as db_module

    config_module.reset_settings_cache()
    db_module.reset_engine()
    loaded = config_module.get_settings()
    loaded.ensure_dirs()
    db_module.init_db()
    yield loaded
    db_module.reset_engine()
    config_module.reset_settings_cache()


@pytest.fixture()
def db(settings):
    from app.db import session_scope

    with session_scope() as session:
        yield session


@pytest.fixture()
def client(settings):
    from fastapi.testclient import TestClient

    from app.api import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def auth_headers():
    return {"Authorization": "Bearer test-token"}


@pytest.fixture()
def dry_adapter():
    from app.transports import DryRunWhatsAppAdapter

    return DryRunWhatsAppAdapter()

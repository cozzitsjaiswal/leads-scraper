"""Test fixtures: an isolated SQLite database and a clean CRM per test.

Environment is set before the app package is imported so the cached settings
and engine point at a temporary directory, never the owner's real data.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

TMP_DIR = Path(tempfile.mkdtemp(prefix="mediahouse-tests-"))

os.environ.update(
    {
        "DATABASE_URL": f"sqlite:///{TMP_DIR / 'test.db'}",
        "DATA_DIR": str(TMP_DIR),
        "PREVIEWS_DIR": str(TMP_DIR / "previews"),
        "ENABLE_LIVE_SCRAPING": "false",
        "DRY_RUN_EMAIL": "true",
        "DRY_RUN_CALLS": "true",
        "LLM_PROVIDER": "offline",
        "VOICE_MODE": "browser",
        "DAILY_EMAIL_CAP": "40",
        "PER_DOMAIN_EMAIL_CAP": "2",
    }
)

import pytest  # noqa: E402

from app.config import get_settings, reset_settings_cache  # noqa: E402
from app.db import get_engine, init_db, reset_engine, session_scope  # noqa: E402
from app.models import Base  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _database():
    reset_settings_cache()
    reset_engine()
    init_db()
    yield
    reset_engine()


@pytest.fixture(autouse=True)
def clean_tables():
    """Truncate every table between tests so counts are predictable."""
    yield
    with session_scope() as db:
        for table in reversed(Base.metadata.sorted_tables):
            db.execute(table.delete())
        db.commit()


@pytest.fixture()
def db():
    with session_scope() as session:
        yield session
        session.commit()


@pytest.fixture()
def settings():
    return get_settings()

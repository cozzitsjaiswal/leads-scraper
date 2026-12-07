"""Application settings, read from the environment or the database settings panel.

Whilst this file is shared between the mediahouse-os and whatsapp-engine projects,
only whatsapp-engine–specific settings are kept here.  Mediahouse‑os values are
overridden via ``.env`` or the database settings panel at runtime.

Everything defaults to a safe, offline‑capable state: DRY_RUN on, no outbound
calls/emails until the owner flips the switch. No paid SaaS keys are required
to boot the app.

This file must use `from __future__ import annotations` so that pydantic can resolve
type hints without evaluating forward references at import time.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Core -------------------------------------------------------------
    app_name: str = "WhatsApp Engine"
    database_url: str = "sqlite:///./whatsapp.db"
    # Resolved URL used by the engine (set from DATABASE_URL env or database_url default)
    database_url_resolved: str | None = None
    data_dir: str = str(DATA_DIR)
    previews_dir: str = str(DATA_DIR / "previews")

    # --- Safety -----------------------------------------------------------
    # Keep both true until you have read the README and tested in DRY_RUN.
    dry_run_email: bool = True
    dry_run_calls: bool = True
    skip_medical: bool = True

    # --- LLM adapter -----------------------------------------------------
    # "offline" is deterministic and needs no key. Ollama is fully local.
    llm_provider: str = "offline"
    llm_model: str = "llama3.1"
    ollama_base_url: str = "http://127.0.0.1:11434"

    # --- Voice engine ----------------------------------------------------
    voice_mode: str = "browser"

    # --- Queue -----------------------------------------------------------
    worker_concurrency: int = 2
    job_max_attempts: int = 3
    job_retry_delay_seconds: float = 5.0

    # --- WhatsApp engine specific ----
    transport: str = "dry_run"  # dry_run | meta_cloud | local_session
    send_mode: str = "dry_run"  # dry_run | live (with confirm)
    approval_mode: str = "manual"  # manual | auto
    business_hours_start: int = 10  # 10:00 IST
    business_hours_end: int = 19  # 19:00 IST
    business_timezone: str = "Asia/Kolkata"
    min_gap_seconds: int = 45  # minimum gap between sends
    max_gap_seconds: int = 180  # maximum gap (with jitter)
    follow_up_min_gap_days: int = 4  # min gap before one follow-up
    max_follow_ups: int = 3

    # --- Typing simulation (for reply pacing) --------------------------
    typing_base_seconds: float = 0.5
    typing_seconds_per_char: float = 0.05
    typing_max_seconds: float = 5.0

    # --- Outside-hours queue toggle --------------------------------------
    queue_outside_hours: bool = False

    # --- Progressive warm-up -------------------------------------------
    warmup_week1_cap: int = 10
    warmup_week2_cap: int = 20
    warmup_week3plus_cap: int = 35
    warmup_ramp_days: int = 7  # days at each level before growing

    # --- Owner identity --------------------------------------------------
    owner_name: str = "Shubham Jaiswal"
    owner_whatsapp: str = "+918208271038"
    agency_name: str = "Media House"

    # --- Default language for messages ---------------------------------
    default_language: str = "hinglish"

    # --- Live mode flag ------------------------------------------------
    live: bool = False

    # --- API token -----------------------------------------------------
    # Empty means dashboard and API refuse every request until set in .env
    api_token: str = ""

    # --- Worker ----------------------------------------------------------
    worker_enabled: bool = True

    # --- LLM adapter -----------------------------------------------------
    # "offline" is deterministic and needs no key. Ollama is fully local.
    llm_provider: str = "offline"
    llm_model: str = "llama3.1"
    ollama_base_url: str = "http://127.0.0.1:11434"

    # --- Voice engine ----------------------------------------------------
    voice_mode: str = "browser"

    def ensure_dirs(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        Path(DATA_DIR / "previews").mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    # Resolve DATABASE_URL env var into database_url_resolved if not set
    if settings.database_url_resolved is None:
        settings.database_url_resolved = settings.database_url
    settings.ensure_dirs()
    return settings


def reset_settings_cache() -> None:
    """Used by tests that change the environment."""
    get_settings.cache_clear()
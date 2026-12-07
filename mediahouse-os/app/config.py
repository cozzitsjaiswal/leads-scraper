"""Application settings, read from the environment or the database settings panel.

Everything defaults to a safe, offline-capable state: DRY_RUN on, no outbound
calls, no paid providers. Nothing here requires an API key to boot.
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
    app_name: str = "Media House OS"
    database_url: str = f"sqlite:///{DATA_DIR / 'mediahouse.db'}"
    previews_dir: str = str(DATA_DIR / "previews")

    # --- Safety -----------------------------------------------------------
    # Both engines start in dry run: nothing leaves the machine until the
    # owner flips them live in the Settings panel.
    dry_run_email: bool = True
    dry_run_calls: bool = True
    daily_email_cap: int = 40
    per_domain_email_cap: int = 2
    min_seconds_between_emails: float = 3.0
    skip_medical: bool = True

    # --- Owner identity / offer ------------------------------------------
    owner_name: str = "Shubham Jaiswal"
    agency_name: str = "Media House"
    owner_whatsapp: str = "+918208271038"
    owner_city: str = "Pune"
    website_offer_price: int = 4999

    # --- SMTP / IMAP (native, no SaaS) ------------------------------------
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_use_tls: bool = True
    mail_from_name: str = "Media House"
    imap_host: str = ""
    imap_port: int = 993
    imap_user: str = ""
    imap_password: str = ""

    # --- LLM adapter ------------------------------------------------------
    # provider: offline | ollama | gemini | groq
    llm_provider: str = "offline"
    llm_model: str = "llama3.1"
    ollama_base_url: str = "http://127.0.0.1:11434"
    gemini_api_key: str = ""
    groq_api_key: str = ""
    llm_timeout_seconds: float = 30.0

    # --- Voice engine -----------------------------------------------------
    # browser | sip ; providers are pluggable and swappable at runtime.
    voice_mode: str = "browser"
    # Default to the browser: whisper and edge-tts are optional binaries that
    # are not installed by `pip install -r requirements.txt`.
    stt_provider: str = "browser"  # browser | whisper | deepgram
    tts_provider: str = "browser"  # browser | edge | piper
    whisper_model: str = "base"
    deepgram_api_key: str = ""
    sip_trunk_host: str = ""
    sip_trunk_user: str = ""
    sip_trunk_password: str = ""
    sip_caller_id: str = ""

    # --- Scraping ---------------------------------------------------------
    scraper_user_agent: str = (
        "MediaHouseOS/1.0 (+https://mediahouse.local; contact: owner@mediahouse.local)"
    )
    scraper_timeout_seconds: float = 20.0
    scraper_max_pages_per_site: int = 3
    enable_live_scraping: bool = True

    # --- Queue ------------------------------------------------------------
    worker_concurrency: int = 2
    job_max_attempts: int = 3
    job_retry_delay_seconds: float = 5.0

    data_dir: Path = Field(default=DATA_DIR)

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        Path(self.previews_dir).mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_dirs()
    return settings


def reset_settings_cache() -> None:
    """Used by tests that change the environment."""
    get_settings.cache_clear()

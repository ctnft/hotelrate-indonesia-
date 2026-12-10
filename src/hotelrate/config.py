import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def project_root() -> Path | None:
    """The repo folder holding .env, reports/ and .playwright/.

    HOTELRATE_HOME wins when set; otherwise the source checkout this package was
    installed from (editable install). None for a plain site-packages install.
    """
    override = os.environ.get("HOTELRATE_HOME", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    candidate = Path(__file__).resolve().parents[2]
    if (candidate / "pyproject.toml").is_file():
        return candidate
    return None


def _env_files() -> tuple[str, ...]:
    # Later files win: a .env in the current folder still overrides the project one.
    root = project_root()
    return (str(root / ".env"), ".env") if root else (".env",)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_env_files(), env_file_encoding="utf-8", extra="ignore")

    app_env: str = "dev"
    log_level: str = "INFO"

    database_url: str = "postgresql+asyncpg://hotelrate:hotelrate@localhost:5432/hotelrate"

    crawl_interval_minutes: int = Field(default=10, ge=1, le=120)
    crawl_concurrency: int = Field(default=4, ge=1, le=20)
    request_timeout_seconds: int = Field(default=25, ge=5, le=120)
    google_request_timeout_seconds: int = Field(default=90, ge=5, le=180)
    crawl_insert_batch_size: int = Field(default=200, ge=20, le=2000)
    platform_max_concurrency: int = Field(default=2, ge=1, le=8)
    # Upper bound for one crawl attempt (open page, wait, parse) before giving up.
    platform_attempt_timeout_seconds: int = Field(default=180, ge=30, le=900)
    platform_request_stagger_ms: int = Field(default=250, ge=0, le=3000)
    batch_hotel_concurrency: int = Field(default=3, ge=1, le=10)
    batch_task_concurrency: int = Field(default=6, ge=1, le=30)

    headless: bool = True
    demo_mode: bool = True
    playwright_user_data_dir: str = ""
    playwright_user_data_dir_trip: str = ""
    playwright_user_data_dir_booking: str = ""
    playwright_user_data_dir_agoda: str = ""
    playwright_user_data_dir_google_hotels: str = ""
    playwright_user_data_dir_traveloka: str = ""
    playwright_user_data_dir_tiket: str = ""
    # Private (incognito-like) crawling, BROWSER_PRIVATE_MODE=true: a fresh browser context per crawl, so no
    # cookies, history or cache carry over between visits. Platforms listed in
    # browser_persistent_platforms still use their saved profile in .playwright/
    # (e.g. sites where you solved a bot check or logged in by hand).
    browser_private_mode: bool = False
    browser_persistent_platforms: str = "traveloka,tiket"
    # "msedge" (system Microsoft Edge), "chrome" (system Google Chrome),
    # or "chromium" (Playwright-managed binary from `playwright install chromium`).
    playwright_browser_channel: str = "msedge"
    playwright_disable_automation_flags: bool = True

    default_checkin_offset_days: int = Field(default=7, ge=0, le=365)
    default_length_of_stay: int = Field(default=1, ge=1, le=30)
    default_adults: int = Field(default=2, ge=1, le=8)
    default_children: int = Field(default=0, ge=0, le=6)
    default_locale: str = Field(default="en-US", min_length=2, max_length=35)
    default_market: str = Field(
        default="",
        max_length=2,
        description="Optional ISO 3166-1 alpha-2; empty = infer from default_locale for Google gl.",
    )
    default_currency: str = Field(
        default="USD",
        min_length=3,
        max_length=3,
        description="ISO 4217 used when a request does not name a currency (e.g. IDR).",
    )
    default_timezone: str = Field(
        default="",
        max_length=64,
        description="IANA zone for the browser context (e.g. Asia/Jakarta); empty = system zone.",
    )
    # ota_watch.py: Telegram alerts (empty = print alerts in the terminal only) and
    # the tax + service rate added to prices an OTA shows before taxes (Indonesia: 21%).
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    watch_tax_service_rate: float = Field(default=0.21, ge=0, le=1)
    # Page screenshots in reports/: "never", "on_empty" (no price found), or "always".
    debug_screenshots: str = Field(default="on_empty", pattern=r"^(never|on_empty|always)$")

    target_city: str = ""
    firecrawl_base_url: str = "http://localhost:3002"
    firecrawl_timeout_seconds: int = Field(default=20, ge=3, le=120)
    firecrawl_enabled: bool = True
    firecrawl_api_key: str = ""
    firecrawl_fallback_for_live_quote: bool = True
    # Skip Google Hotels if Playwright keeps failing (Google often blocks automation)
    google_skip: bool = True
    url_mapping_cache_path: str = "reports/url_mapping_cache.json"
    # Save page HTML to reports/ when Google only returns fallback results (for debugging selectors)
    google_debug_save_html: bool = False
    # Save Google runtime HTML + probe JSON (large files, enable only for troubleshooting)
    google_debug_save_runtime_artifacts: bool = False
    booking_debug_save_json: bool = False
    agoda_debug_save_json: bool = False
    trip_debug_save_json: bool = False
    traveloka_debug_save_json: bool = False
    tiket_debug_save_json: bool = False


@lru_cache
def get_settings() -> Settings:
    return Settings()

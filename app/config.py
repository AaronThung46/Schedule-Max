"""Application settings loaded from environment variables and .env."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # LLM configuration (primary budget model + automatic fallback on 503/traffic)
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_fallback_model: str = "gemini-3.8-flash"

    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-6-luna"
    openai_fallback_model: str = "gpt-6.1-terra"

    anthropic_api_key: str = ""
    anthropic_model: str = "claude-haiku-5-5"
    anthropic_fallback_model: str = "claude-sonnet-5-6"

    llm_provider: Literal["auto", "gemini", "openai", "anthropic"] = "auto"

    # Scraper limits
    scraper_max_linked_pages: int = 6
    scraper_max_file_bytes: int = 5 * 1024 * 1024  # 5 MB per page/PDF
    scraper_max_upload_bytes: int = 10 * 1024 * 1024  # 10 MB for uploaded PDFs
    scraper_timeout_seconds: float = 15.0
    scraper_user_agent: str = (
        "ScheduleSync/0.1 (+course-schedule-consolidator; respectful-fetch)"
    )

    # Storage mode: "sqlite" (local single-user DB) or "browser" (stateless server; browser localStorage)
    storage_mode: Literal["sqlite", "browser"] = "sqlite"
    database_path: str = "data/schedule_max.db"

    # Rate limit for scrape/LLM endpoints (requests per minute per IP; 0 = unlimited)
    rate_limit_per_minute: int = 20

    # Optional automatic background re-check interval in hours (0 = disabled)
    auto_recheck_hours: float = 0.0

    def active_llm_provider(self) -> str | None:
        """Return the configured LLM provider name, or None if unavailable."""
        has_gemini = bool(self.gemini_api_key.strip())
        has_openai = bool(self.openai_api_key.strip())
        has_anthropic = bool(self.anthropic_api_key.strip())

        if self.llm_provider == "gemini":
            return "gemini" if has_gemini else None
        if self.llm_provider == "openai":
            return "openai" if has_openai else None
        if self.llm_provider == "anthropic":
            return "anthropic" if has_anthropic else None

        if has_gemini:
            return "gemini"
        if has_openai:
            return "openai"
        if has_anthropic:
            return "anthropic"
        return None

    def resolved_db_path(self) -> Path:
        path = Path(self.database_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        return path


@lru_cache
def get_settings() -> Settings:
    return Settings()

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    gemini_api_key: str = ""
    gemini_text_model: str = "gemini-flash-latest"
    gemini_vision_model: str = "gemini-flash-latest"
    # Used when the first model is out of quota or overloaded.
    gemini_text_fallback_model: str = "gemini-flash-lite-latest"
    gemini_vision_fallback_model: str = "gemini-flash-lite-latest"
    gemini_timeout_seconds: int = 60

    redis_url: str = "redis://localhost:6379/0"
    database_url: str = "postgresql://wi:wi@localhost:5432/wi"

    cache_ttl_seconds: int = 7 * 24 * 3600
    request_timeout_seconds: int = 20
    playwright_timeout_ms: int = 18000
    max_discovered_pages: int = 3
    job_timeout_seconds: int = 420

    # Longer than the soft limit, so the task has time to record the failure itself.
    job_hard_timeout_seconds: int = 480

    user_agent: str = "WebsiteIntelligenceBot/1.0 (+https://github.com/danyamanko8/website-intelligence-agent)"


@lru_cache
def get_settings() -> Settings:
    return Settings()

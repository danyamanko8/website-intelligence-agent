from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    gemini_api_key: str = ""
    gemini_text_model: str = "gemini-flash-latest"
    gemini_vision_model: str = "gemini-flash-latest"
    # Free-tier daily quotas are tracked per model, so a lighter fallback model
    # has its own separate budget -- confirmed live: gemini-flash-latest hit its
    # 20-req/day free-tier cap mid-testing, gemini-flash-lite-latest kept working.
    gemini_text_fallback_model: str = "gemini-flash-lite-latest"
    gemini_vision_fallback_model: str = "gemini-flash-lite-latest"

    redis_url: str = "redis://localhost:6379/0"
    database_url: str = "postgresql://wi:wi@localhost:5432/wi"

    cache_ttl_seconds: int = 7 * 24 * 3600
    request_timeout_seconds: int = 20
    playwright_timeout_ms: int = 18000
    max_discovered_pages: int = 3

    user_agent: str = "WebsiteIntelligenceBot/1.0 (+https://example.com/bot)"

    # Optional last-resort fetch fallback for sites whose bot-management (Cloudflare
    # etc.) blocks both the plain GET and our own Playwright render. Left empty,
    # this stage is simply skipped -- nothing else depends on it.
    scrapingant_api_key: str = ""
    # Confirmed live: at the default 60s, one genuinely-stuck page fetch stalled
    # a 4-page job for a full minute. 30s still gives their managed browser a
    # real shot while capping the worst case per page.
    scrapingant_timeout_seconds: int = 30

    model_config = SettingsConfigDict(env_file=".env")


@lru_cache
def get_settings() -> Settings:
    return Settings()

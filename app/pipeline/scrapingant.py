import logging

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)

API_URL = "https://api.scrapingant.com/v2/general"


class ScrapingAntError(Exception):
    pass


def is_configured() -> bool:
    return bool(get_settings().scrapingant_api_key)


def fetch_html(url: str) -> str:
    """Fetches a page through ScrapingAnt's managed browser + proxy pool. This is
    deliberately not tried until local httpx/Playwright both fail to get real
    content -- it's metered (free tier: 10k credits/month), so it's the last
    resort for sites whose bot-management blocks direct/local fetches, not the
    default path for ordinary JS-heavy sites."""
    settings = get_settings()
    if not settings.scrapingant_api_key:
        raise ScrapingAntError("SCRAPINGANT_API_KEY is not configured")

    params = {
        "url": url,
        "x-api-key": settings.scrapingant_api_key,
        "browser": "true",
        # Tell ScrapingAnt's own server the same budget as our client timeout,
        # so it gives up and responds instead of us hitting a client-side
        # ReadTimeout after it's already spent the full window server-side.
        "timeout": str(settings.scrapingant_timeout_seconds),
    }
    try:
        resp = httpx.get(
            API_URL, params=params, timeout=settings.scrapingant_timeout_seconds + 5
        )
        resp.raise_for_status()
        return resp.text
    except httpx.HTTPError as exc:
        raise ScrapingAntError(f"ScrapingAnt request failed for {url}: {exc}") from exc

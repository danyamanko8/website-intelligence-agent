import logging
from dataclasses import dataclass

import httpx
from selectolax.parser import HTMLParser
from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from app.config import get_settings
from app.pipeline import scrapingant
from app.pipeline.ratelimit import throttle
from app.pipeline.robots import is_allowed

logger = logging.getLogger(__name__)

MIN_VISIBLE_TEXT_CHARS = 200

# Common cookie-consent / modal overlay dismiss buttons, checked in order.
COOKIE_BANNER_SELECTORS = [
    "#onetrust-accept-btn-handler",
    "button#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll",
    "[data-testid='cookie-accept']",
    "button[aria-label='Accept all']",
    "button[aria-label='Accept cookies']",
    "text=/^(Accept all|Accept All Cookies|I Accept|Accept)$/i",
    "text=/^(Agree|Ich stimme zu|J'accepte|Aceptar)$/i",
]


class FetchError(Exception):
    pass


@dataclass
class FetchResult:
    html: str
    final_url: str
    fetch_method: str  # "http" | "playwright" | "scrapingant"


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code >= 500
    return isinstance(exc, (httpx.TransportError, httpx.TimeoutException))


@retry(
    retry=retry_if_exception(_is_retryable),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=8),
    reraise=True,
)
def _http_get(url: str) -> httpx.Response:
    settings = get_settings()
    throttle(url)
    resp = httpx.get(
        url,
        headers={"User-Agent": settings.user_agent},
        timeout=settings.request_timeout_seconds,
        follow_redirects=True,
    )
    resp.raise_for_status()
    return resp


def _visible_text(html: str) -> str:
    tree = HTMLParser(html)
    for tag in tree.css("script, style, noscript"):
        tag.decompose()
    title = tree.css_first("title")
    title_text = title.text(strip=True) if title else ""
    body_text = tree.body.text(separator=" ", strip=True) if tree.body else ""
    return f"{title_text} {body_text}".strip()


def _visible_text_len(html: str) -> int:
    return len(_visible_text(html))


# Interstitial/challenge pages from common bot-management services -- these are
# often long enough to clear MIN_VISIBLE_TEXT_CHARS (Cloudflare's default "Just a
# moment..." page is ~260 chars) despite carrying zero real page content, so a
# pure length check isn't enough to tell them apart from a genuinely thin page.
_CHALLENGE_PAGE_SIGNATURES = (
    "just a moment",
    "checking your browser",
    "performing security verification",
    "verify you are human",
    "verify you are a human",
    "attention required! | cloudflare",
    "pardon our interruption",
    "request unsuccessful. incapsula",
    "enable javascript and cookies to continue",
)


def dismiss_cookie_banners(page) -> None:
    for selector in COOKIE_BANNER_SELECTORS:
        try:
            locator = page.locator(selector).first
            if locator.is_visible(timeout=500):
                locator.click(timeout=1000)
                page.wait_for_timeout(300)
        except Exception:
            continue


def _fetch_with_playwright(url: str) -> FetchResult:
    from playwright.sync_api import sync_playwright  # imported lazily: heavy + optional at import time

    settings = get_settings()
    throttle(url)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            # Intentionally NOT overriding the user agent here: this path only runs
            # after we've already announced ourselves honestly via the plain GET's
            # bot UA and checked robots.txt. A real rendered browser is how we
            # handle JS-heavy sites AND sites whose WAF blocks simple HTTP clients
            # by UA/TLS fingerprint (e.g. a 403 on the plain GET) -- it's the same
            # request a human visitor's browser would make, not fingerprint evasion.
            context = browser.new_context()
            page = context.new_page()
            page.set_default_timeout(settings.playwright_timeout_ms)
            try:
                page.goto(url, wait_until="networkidle", timeout=settings.playwright_timeout_ms)
            except Exception as exc:
                logger.warning("networkidle wait failed for %s, using domcontentloaded: %s", url, exc)
                page.goto(url, wait_until="domcontentloaded", timeout=settings.playwright_timeout_ms)
            dismiss_cookie_banners(page)
            html = page.content()
            final_url = page.url
            return FetchResult(html=html, final_url=final_url, fetch_method="playwright")
        finally:
            browser.close()


def _looks_blocked(html: str) -> bool:
    text = _visible_text(html)
    if len(text) < MIN_VISIBLE_TEXT_CHARS:
        return True
    lowered = text.lower()
    return any(signature in lowered for signature in _CHALLENGE_PAGE_SIGNATURES)


def _try_scrapingant(url: str) -> FetchResult | None:
    if not scrapingant.is_configured():
        return None
    logger.info("trying ScrapingAnt fallback for %s", url)
    try:
        html = scrapingant.fetch_html(url)
    except scrapingant.ScrapingAntError as exc:
        logger.warning("ScrapingAnt fallback failed for %s: %s", url, exc)
        return None
    return FetchResult(html=html, final_url=url, fetch_method="scrapingant")


def fetch_page(url: str) -> FetchResult:
    """Plain GET first; falls back to Playwright rendering for empty SPA shells or
    a blocking status code (401/403/429, often a WAF/UA-based rule a real browser
    gets past). If Playwright's own render still looks blocked (e.g. a Cloudflare
    challenge page), ScrapingAnt is tried last -- it's metered, so it's only
    reached once the two free/local options have both failed to get real content."""
    if not is_allowed(url):
        raise FetchError(f"robots.txt disallows fetching {url}")

    plain_result: FetchResult | None = None
    try:
        resp = _http_get(url)
        plain_result = FetchResult(html=resp.text, final_url=str(resp.url), fetch_method="http")
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status not in (401, 403, 429):
            raise FetchError(f"HTTP {status} fetching {url}") from exc
        logger.info("HTTP %s on plain GET for %s, trying rendered fallbacks", status, url)
    except httpx.HTTPError as exc:
        raise FetchError(f"network error fetching {url}: {exc}") from exc

    if plain_result and not _looks_blocked(plain_result.html):
        return plain_result

    logger.info("falling back to Playwright for %s", url)
    playwright_result: FetchResult | None = None
    try:
        playwright_result = _fetch_with_playwright(url)
    except Exception as exc:
        logger.warning("Playwright fetch failed for %s: %s", url, exc)

    if playwright_result and not _looks_blocked(playwright_result.html):
        return playwright_result

    scrapingant_result = _try_scrapingant(url)
    if scrapingant_result and not _looks_blocked(scrapingant_result.html):
        return scrapingant_result

    # Nothing cleared the bar -- graceful degradation: return the best of what we
    # got rather than failing outright, unless we truly got nothing at all.
    for candidate in (scrapingant_result, playwright_result, plain_result):
        if candidate:
            return candidate
    raise FetchError(f"could not fetch usable content from {url}")

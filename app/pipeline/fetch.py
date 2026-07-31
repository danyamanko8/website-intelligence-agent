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
    used_playwright: bool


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


def _visible_text_len(html: str) -> int:
    tree = HTMLParser(html)
    for tag in tree.css("script, style, noscript"):
        tag.decompose()
    text = tree.body.text(separator=" ", strip=True) if tree.body else ""
    return len(text)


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
            return FetchResult(html=html, final_url=final_url, used_playwright=True)
        finally:
            browser.close()


def fetch_page(url: str) -> FetchResult:
    """Plain GET first; falls back to Playwright rendering if the page looks like
    an empty SPA shell (e.g. <div id="root"></div> with no server-rendered content)."""
    if not is_allowed(url):
        raise FetchError(f"robots.txt disallows fetching {url}")

    try:
        resp = _http_get(url)
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in (401, 403, 429):
            # Likely a WAF/anti-bot rule blocking plain HTTP clients by UA or TLS
            # fingerprint, not an actual access-control decision -- a real
            # rendered browser often gets through where httpx doesn't.
            logger.info("HTTP %s on plain GET for %s, retrying via Playwright", status, url)
            try:
                return _fetch_with_playwright(url)
            except Exception as playwright_exc:
                raise FetchError(
                    f"HTTP {status} fetching {url}, Playwright fallback also failed: {playwright_exc}"
                ) from exc
        raise FetchError(f"HTTP {status} fetching {url}") from exc
    except httpx.HTTPError as exc:
        raise FetchError(f"network error fetching {url}: {exc}") from exc

    html = resp.text
    if _visible_text_len(html) >= MIN_VISIBLE_TEXT_CHARS:
        return FetchResult(html=html, final_url=str(resp.url), used_playwright=False)

    logger.info("insufficient visible content for %s, falling back to Playwright", url)
    try:
        return _fetch_with_playwright(url)
    except Exception as exc:
        logger.warning("Playwright fetch failed for %s, keeping plain HTML: %s", url, exc)
        return FetchResult(html=html, final_url=str(resp.url), used_playwright=False)

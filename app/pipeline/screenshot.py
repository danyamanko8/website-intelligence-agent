import io
import logging

from PIL import Image

from app.config import get_settings
from app.pipeline.fetch import _looks_blocked, dismiss_cookie_banners
from app.pipeline.ratelimit import throttle

logger = logging.getLogger(__name__)


def capture_screenshot(url: str) -> bytes | None:
    """Full-page PNG screenshot. Returns None on failure -- screenshot + style
    description are optional extras, not worth failing the whole job over."""
    from playwright.sync_api import sync_playwright

    settings = get_settings()
    throttle(url)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                # Deliberately not overriding the user agent, matching the
                # rationale in fetch.py's own Playwright path: announcing
                # ourselves as a bot here (as this used to do) makes THIS
                # session more likely to hit a WAF challenge than the session
                # that fetched the page content, so the screenshot can end up
                # showing a different (blocked) page than the one just analyzed.
                context = browser.new_context(viewport={"width": 1440, "height": 900})
                page = context.new_page()
                page.set_default_timeout(settings.playwright_timeout_ms)
                try:
                    page.goto(url, wait_until="networkidle", timeout=settings.playwright_timeout_ms)
                except Exception as exc:
                    logger.info("networkidle wait failed for %s, using domcontentloaded: %s", url, exc)
                    page.goto(url, wait_until="domcontentloaded", timeout=settings.playwright_timeout_ms)
                dismiss_cookie_banners(page)
                if _looks_blocked(page.content()):
                    # Confirmed live: a screenshot session can independently hit
                    # a bot challenge / interstitial even when the HTML content
                    # fetch (via a different path, e.g. ScrapingAnt) succeeded --
                    # Gemini vision would otherwise confidently describe the
                    # challenge page's styling as if it were the site's own.
                    logger.warning("screenshot session for %s looks blocked, discarding", url)
                    return None
                return page.screenshot(full_page=True, type="png")
            finally:
                browser.close()
    except Exception as exc:
        logger.warning("screenshot failed for %s: %s", url, exc)
        return None


def dominant_colors(png_bytes: bytes, num_colors: int = 5) -> list[str]:
    """Median-cut quantization down to a small palette, returned as hex, most
    frequent first. Good enough for an "overall impression" summary -- no need
    for a full k-means clustering pass."""
    try:
        image = Image.open(io.BytesIO(png_bytes)).convert("RGB")
        image.thumbnail((200, 200))
        quantized = image.quantize(colors=num_colors, method=Image.MEDIANCUT)
        palette = quantized.getpalette()
        color_counts = sorted(quantized.getcolors(), reverse=True)

        hex_colors = []
        for _, index in color_counts[:num_colors]:
            r, g, b = palette[index * 3: index * 3 + 3]
            hex_colors.append(f"#{r:02x}{g:02x}{b:02x}")
        return hex_colors
    except Exception as exc:
        logger.warning("dominant color extraction failed: %s", exc)
        return []

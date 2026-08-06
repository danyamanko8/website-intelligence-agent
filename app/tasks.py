import logging
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

from app.celery_app import celery_app
from app.models import ExtractResult, JobStatus, Meta, Visuals
from app.pipeline.discover import discover_extra_pages
from app.pipeline.extract import PageExtract, extract_page
from app.pipeline.fetch import FetchError, fetch_page
from app.pipeline.screenshot import capture_screenshot, dominant_colors
from app.pipeline.summarize import describe_style, summarize_business
from app.storage import get_cached_result, set_cached_result, update_job

logger = logging.getLogger(__name__)

# Discovered pages are independent of each other, so fetching them one at a
# time was pure wasted wall-clock -- confirmed live: 3 extra pages on a
# bot-protected domain each took ~30s (ScrapingAnt's own budget) fetched
# sequentially, for ~90s that a small thread pool turns into ~30s. The
# per-domain rate limiter (ratelimit.py) still serializes the plain-HTTP/
# Playwright tiers to 1/sec for politeness; this only parallelizes the wait,
# not the request rate to the target site.
_MAX_CONCURRENT_PAGE_FETCHES = 3


def _fetch_and_extract(extra_url: str) -> tuple[str, PageExtract] | None:
    try:
        extra_fetch = fetch_page(extra_url)
        extra_extract = extract_page(extra_fetch.final_url, extra_fetch.html)
        return extra_fetch.final_url, extra_extract
    except Exception as exc:
        # Graceful degradation: one uncooperative discovered page shouldn't
        # sink the whole job -- keep whatever pages did work.
        logger.warning("failed to fetch discovered page %s: %s", extra_url, exc)
        return None


@celery_app.task(
    bind=True,
    autoretry_for=(httpx.TransportError, httpx.TimeoutException),
    retry_backoff=True,
    retry_backoff_max=60,
    retry_kwargs={"max_retries": 3},
)
def run_extraction(
    self,
    job_id: str,
    url: str,
    callback_url: str | None,
    include_screenshot: bool,
    force_refresh: bool,
):
    start = time.monotonic()
    update_job(job_id, JobStatus.processing)

    if not force_refresh:
        cached = get_cached_result(url, include_screenshot)
        if cached:
            cached.meta = cached.meta or Meta()
            cached.meta.cache_hit = True
            update_job(job_id, JobStatus.done, result=cached)
            _maybe_callback(callback_url, cached)
            return cached.model_dump(mode="json")

    try:
        home_fetch = fetch_page(url, want_screenshot=include_screenshot)
    except FetchError as exc:
        result = ExtractResult(url=url, status=JobStatus.failed, error=str(exc))
        update_job(job_id, JobStatus.failed, result=result, error=str(exc))
        _maybe_callback(callback_url, result)
        return result.model_dump(mode="json")

    home_extract = extract_page(home_fetch.final_url, home_fetch.html)
    pages_extract = [home_extract]
    pages_crawled = [home_fetch.final_url]
    logo_url = home_extract.logo_url
    hero_images: list[str] = list(home_extract.hero_images)
    warnings: list[str] = []

    if home_fetch.looks_blocked:
        # Confirmed live (canva.com, warbyparker.com maintenance page): without
        # this, a bot-challenge/interstitial/down page used to come back as a
        # plain "done" job with no indication anything was wrong. Also skip
        # discovering + fetching extra pages here -- crawling more pages of a
        # block page just burns time and fetch budget for nothing.
        warnings.append(
            f"{home_fetch.final_url} looks like a bot-challenge, interstitial, or "
            f"otherwise unusable page (fetched via {home_fetch.fetch_method}) -- "
            "skipped further page discovery; treat business/visuals below as unreliable."
        )
        extra_urls: list[str] = []
    else:
        try:
            extra_urls = discover_extra_pages(home_fetch.final_url, home_fetch.html)
        except Exception as exc:
            logger.warning("discovery failed for %s: %s", url, exc)
            extra_urls = []

    if extra_urls:
        with ThreadPoolExecutor(max_workers=min(len(extra_urls), _MAX_CONCURRENT_PAGE_FETCHES)) as pool:
            for outcome in pool.map(_fetch_and_extract, extra_urls):
                if outcome is None:
                    continue
                final_url, extra_extract = outcome
                pages_extract.append(extra_extract)
                pages_crawled.append(final_url)
                if not logo_url:
                    logo_url = extra_extract.logo_url
                hero_images.extend(extra_extract.hero_images)

    hero_images = list(dict.fromkeys(hero_images))
    business, business_warning = summarize_business(pages_extract)
    if business_warning:
        warnings.append(business_warning)
    if business.content_unavailable:
        # A more reliable, semantic signal than home_fetch.looks_blocked's fixed
        # signature list -- catches block/error/maintenance pages the heuristic
        # doesn't recognize (confirmed live: canva.com's block page slipped past
        # _looks_blocked but was correctly flagged here).
        reason = business.content_unavailable_reason or "content does not look like the real site"
        warnings.append(f"extracted content looks unusable ({reason}) -- business fields may be empty or wrong")

    dominant_colors_list: list[str] = []
    style_description = None
    content_usable = not home_fetch.looks_blocked and not business.content_unavailable
    if include_screenshot:
        if not content_usable:
            # Don't spend a Playwright render + Gemini vision call confidently
            # describing a block/error page's styling as if it were the site's
            # own (confirmed live on canva.com).
            warnings.append(
                f"screenshot/style analysis skipped for {home_fetch.final_url}: "
                "homepage content looks unusable"
            )
        else:
            # If fetching the homepage already needed a Playwright render, that
            # session captured the screenshot too -- avoids launching a second
            # browser for the same page (see fetch_page's want_screenshot).
            screenshot_bytes = home_fetch.screenshot_bytes
            if screenshot_bytes is None:
                screenshot_bytes = capture_screenshot(home_fetch.final_url)
            if screenshot_bytes:
                dominant_colors_list = dominant_colors(screenshot_bytes)
                style_description, style_warning = describe_style(screenshot_bytes)
                if style_warning:
                    warnings.append(style_warning)
            else:
                warnings.append(f"screenshot capture failed for {home_fetch.final_url}")

    elapsed_ms = int((time.monotonic() - start) * 1000)
    result = ExtractResult(
        url=url,
        status=JobStatus.done,
        business=business,
        visuals=Visuals(
            logo_url=logo_url,
            hero_images=hero_images[:5],
            dominant_colors=dominant_colors_list,
            style_description=style_description,
        ),
        meta=Meta(
            pages_crawled=pages_crawled,
            processing_time_ms=elapsed_ms,
            cache_hit=False,
            warnings=warnings,
        ),
    )

    update_job(job_id, JobStatus.done, result=result)
    set_cached_result(url, include_screenshot, result)
    _maybe_callback(callback_url, result)
    return result.model_dump(mode="json")


def _maybe_callback(callback_url: str | None, result: ExtractResult) -> None:
    if not callback_url:
        return
    try:
        httpx.post(callback_url, json=result.model_dump(mode="json"), timeout=10)
    except httpx.HTTPError as exc:
        logger.warning("webhook callback to %s failed: %s", callback_url, exc)

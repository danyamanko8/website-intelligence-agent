import logging
import time

import httpx

from app.celery_app import celery_app
from app.models import ExtractResult, JobStatus, Meta, Visuals
from app.pipeline.discover import discover_extra_pages
from app.pipeline.extract import extract_page
from app.pipeline.fetch import FetchError, fetch_page
from app.pipeline.screenshot import capture_screenshot, dominant_colors
from app.pipeline.summarize import describe_style, summarize_business
from app.storage import get_cached_result, normalize_domain, set_cached_result, update_job

logger = logging.getLogger(__name__)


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

    domain = normalize_domain(url)
    if not force_refresh:
        cached = get_cached_result(domain)
        if cached:
            cached.meta = cached.meta or Meta()
            cached.meta.cache_hit = True
            update_job(job_id, JobStatus.done, result=cached)
            _maybe_callback(callback_url, cached)
            return cached.model_dump(mode="json")

    try:
        home_fetch = fetch_page(url)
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

    try:
        extra_urls = discover_extra_pages(home_fetch.final_url, home_fetch.html)
    except Exception as exc:
        logger.warning("discovery failed for %s: %s", url, exc)
        extra_urls = []

    for extra_url in extra_urls:
        try:
            extra_fetch = fetch_page(extra_url)
            extra_extract = extract_page(extra_fetch.final_url, extra_fetch.html)
            pages_extract.append(extra_extract)
            pages_crawled.append(extra_fetch.final_url)
            if not logo_url:
                logo_url = extra_extract.logo_url
            hero_images.extend(extra_extract.hero_images)
        except Exception as exc:
            # Graceful degradation: one uncooperative discovered page shouldn't
            # sink the whole job -- keep whatever pages did work.
            logger.warning("failed to fetch discovered page %s: %s", extra_url, exc)
            continue

    hero_images = list(dict.fromkeys(hero_images))
    warnings: list[str] = []
    business, business_warning = summarize_business(pages_extract)
    if business_warning:
        warnings.append(business_warning)

    dominant_colors_list: list[str] = []
    style_description = None
    if include_screenshot:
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
    set_cached_result(domain, result)
    _maybe_callback(callback_url, result)
    return result.model_dump(mode="json")


def _maybe_callback(callback_url: str | None, result: ExtractResult) -> None:
    if not callback_url:
        return
    try:
        httpx.post(callback_url, json=result.model_dump(mode="json"), timeout=10)
    except httpx.HTTPError as exc:
        logger.warning("webhook callback to %s failed: %s", callback_url, exc)

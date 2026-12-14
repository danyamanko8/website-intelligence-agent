import logging
import time
from concurrent.futures import ThreadPoolExecutor

from celery.exceptions import SoftTimeLimitExceeded

from app import http_client
from app.celery_app import celery_app
from app.config import get_settings
from app.models import ExtractResult, JobStatus, Meta, Visuals
from app.pipeline import browser
from app.pipeline.colors import dominant_colors
from app.pipeline.discover import discover_extra_pages
from app.pipeline.extract import PageExtract, extract_page
from app.pipeline.fetch import FetchError, FetchResult, fetch_page
from app.pipeline.summarize import describe_style, summarize_business
from app.storage import get_cached_result, set_cached_result, update_job

logger = logging.getLogger(__name__)

MAX_HERO_IMAGES = 5


@celery_app.task
def run_extraction(
    job_id: str, url: str, callback_url: str | None, include_screenshot: bool, force_refresh: bool
) -> None:
    """Always leaves the job done or failed: a client polls until it sees one of them."""
    update_job(job_id, JobStatus.processing)
    try:
        result = _cached(url, include_screenshot) if not force_refresh else None
        if result is None:
            result = _extract(url, include_screenshot)
            if not result.meta.warnings:
                set_cached_result(url, include_screenshot, result)
    except FetchError as exc:
        result = ExtractResult(url=url, status=JobStatus.failed, error=str(exc))
    except SoftTimeLimitExceeded:
        logger.error("job %s for %s took too long", job_id, url)
        error = f"the job took longer than {get_settings().job_timeout_seconds} seconds"
        result = ExtractResult(url=url, status=JobStatus.failed, error=error)
    except Exception:
        logger.exception("job %s for %s failed", job_id, url)
        result = ExtractResult(url=url, status=JobStatus.failed, error="internal error")

    update_job(job_id, result.status, result=result, error=result.error)
    if callback_url:
        _send_callback(callback_url, result)


def _cached(url: str, include_screenshot: bool) -> ExtractResult | None:
    result = get_cached_result(url, include_screenshot)
    if result:
        result.meta = (result.meta or Meta()).model_copy(update={"cache_hit": True})
    return result


def _extract(url: str, include_screenshot: bool) -> ExtractResult:
    started_at = time.monotonic()
    home = fetch_page(url, want_screenshot=include_screenshot)
    pages = [extract_page(home.final_url, home.html), *_extra_pages(home)]

    warnings: list[str] = []
    business, warning = summarize_business(pages)
    if warning:
        warnings.append(warning)
    if business.content_unavailable:
        reason = business.content_unavailable_reason or "no reason given"
        warnings.append(f"the pages do not describe a business: {reason}")

    visuals = Visuals(
        logo_url=next((page.logo_url for page in pages if page.logo_url), None),
        hero_images=list(dict.fromkeys(image for page in pages for image in page.hero_images))[:MAX_HERO_IMAGES],
    )
    if include_screenshot and not business.content_unavailable:
        screenshot = home.screenshot or _screenshot(home.final_url)
        if screenshot:
            visuals.dominant_colors = dominant_colors(screenshot)
            visuals.style_description, warning = describe_style(screenshot)
        else:
            warning = "no screenshot: the page could not be rendered"
        if warning:
            warnings.append(warning)

    return ExtractResult(
        url=url,
        status=JobStatus.done,
        business=business,
        visuals=visuals,
        meta=Meta(
            pages_crawled=[page.url for page in pages],
            processing_time_ms=int((time.monotonic() - started_at) * 1000),
            warnings=warnings,
        ),
    )


def _extra_pages(home: FetchResult) -> list[PageExtract]:
    urls = discover_extra_pages(home.final_url, home.html)
    if not urls:
        return []
    # Requests to one site still start a second apart, see ratelimit.py.
    with ThreadPoolExecutor(max_workers=len(urls)) as pool:
        return [page for page in pool.map(_extra_page, urls) if page]


def _extra_page(url: str) -> PageExtract | None:
    try:
        fetched = fetch_page(url)
        return extract_page(fetched.final_url, fetched.html)
    except Exception as exc:  # one bad page must not cost the whole job
        logger.warning("skipping %s: %s", url, exc)
        return None


def _screenshot(url: str) -> bytes | None:
    try:
        return browser.render(url, want_screenshot=True).screenshot
    except (browser.RenderError, http_client.UnsafeUrlError) as exc:
        logger.warning("could not render %s: %s", url, exc)
        return None


def _send_callback(callback_url: str, result: ExtractResult) -> None:
    try:
        http_client.post_json(callback_url, result.model_dump(mode="json")).raise_for_status()
    except http_client.REQUEST_ERRORS as exc:
        logger.warning("callback to %s failed: %s", callback_url, exc)

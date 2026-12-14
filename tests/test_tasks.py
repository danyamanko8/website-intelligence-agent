import io
import json

import httpx
import pytest
import respx
from celery.exceptions import SoftTimeLimitExceeded
from PIL import Image

from app import storage, tasks
from app.http_client import UnsafeUrlError
from app.models import Business, JobStatus
from app.pipeline.browser import RenderedPage, RenderError
from app.pipeline.fetch import FetchError, FetchResult

URL = "https://acme.example.com/"
HTML = '<html><body><header><img class="logo" src="/logo.png"></header><p>We build widgets.</p></body></html>'


def png():
    image = io.BytesIO()
    Image.new("RGB", (40, 40), "#ff0000").save(image, "PNG")
    return image.getvalue()


class Pipeline:
    """Stands in for the network, the browser and the model."""

    def __init__(self):
        self.pages = {URL: HTML}
        self.extra_urls = []
        self.business = Business(industry="Software")
        self.warning = None
        self.render_result = RenderedPage(html=HTML, final_url=URL, status=200, screenshot=png())
        self.summaries = 0

    def fetch_page(self, url, want_screenshot=False):
        page = self.pages[url]
        if isinstance(page, BaseException):
            raise page
        return FetchResult(html=page, final_url=url, fetch_method="http")

    def summarize_business(self, pages):
        self.summaries += 1
        return self.business, self.warning

    def render(self, url, want_screenshot=False):
        if isinstance(self.render_result, Exception):
            raise self.render_result
        return self.render_result


@pytest.fixture
def pipeline(monkeypatch, database, redis_server):
    pipeline = Pipeline()
    monkeypatch.setattr(tasks, "fetch_page", pipeline.fetch_page)
    monkeypatch.setattr(tasks, "discover_extra_pages", lambda url, html: pipeline.extra_urls)
    monkeypatch.setattr(tasks, "summarize_business", pipeline.summarize_business)
    monkeypatch.setattr(tasks, "describe_style", lambda screenshot: ("Minimalist.", None))
    monkeypatch.setattr(tasks.browser, "render", pipeline.render)
    return pipeline


def run(url=URL, callback_url=None, include_screenshot=False, force_refresh=False):
    storage.create_job("1", url)
    tasks.run_extraction("1", url, callback_url, include_screenshot, force_refresh)
    result = storage.get_job("1")
    with storage.get_engine().begin() as conn:
        conn.execute(storage.jobs_table.delete())
    return result


def test_finished_job(pipeline):
    pipeline.extra_urls = [f"{URL}about", f"{URL}broken"]
    pipeline.pages |= {f"{URL}about": HTML, f"{URL}broken": FetchError("HTTP 500")}

    result = run()

    assert result.status == JobStatus.done
    assert result.business.industry == "Software"
    assert result.visuals.logo_url == f"{URL}logo.png"
    assert result.meta.pages_crawled == [URL, f"{URL}about"]
    assert result.meta.warnings == []


def test_unreadable_homepage_fails_the_job(pipeline):
    pipeline.pages[URL] = FetchError("HTTP 404 fetching it")

    result = run()

    assert result.status == JobStatus.failed
    assert result.error == "HTTP 404 fetching it"


def test_unexpected_error_fails_the_job_without_details(pipeline):
    pipeline.pages[URL] = TypeError("a bug")

    result = run()

    assert result.status == JobStatus.failed
    assert result.error == "internal error"


def test_time_limit_fails_the_job(pipeline):
    pipeline.pages[URL] = SoftTimeLimitExceeded()

    result = run()

    assert result.status == JobStatus.failed
    assert "took longer than" in result.error


def test_second_request_comes_from_the_cache(pipeline):
    run()
    result = run()

    assert result.meta.cache_hit
    assert pipeline.summaries == 1


def test_force_refresh_skips_the_cache(pipeline):
    run()
    result = run(force_refresh=True)

    assert not result.meta.cache_hit
    assert pipeline.summaries == 2


def test_incomplete_result_is_not_cached(pipeline):
    pipeline.warning = "no business summary: quota"
    assert run().meta.warnings == ["no business summary: quota"]

    pipeline.warning = None
    result = run()

    assert not result.meta.cache_hit
    assert result.meta.warnings == []


def test_page_that_says_nothing_about_a_business(pipeline):
    pipeline.business = Business(content_unavailable=True, content_unavailable_reason="maintenance page")

    result = run(include_screenshot=True)

    assert result.meta.warnings == ["the pages do not describe a business: maintenance page"]
    assert result.visuals.style_description is None


def test_screenshot(pipeline):
    result = run(include_screenshot=True)

    assert result.visuals.dominant_colors == ["#ff0000"]
    assert result.visuals.style_description == "Minimalist."


@pytest.mark.parametrize("error", [RenderError("no browser"), UnsafeUrlError("private")])
def test_failed_screenshot_is_a_warning(pipeline, error):
    pipeline.render_result = error

    result = run(include_screenshot=True)

    assert result.status == JobStatus.done
    assert result.meta.warnings == ["no screenshot: the page could not be rendered"]


@respx.mock
def test_callback_gets_the_result(pipeline):
    callback = respx.post("https://client.example.com/hook").mock(return_value=httpx.Response(200))

    run(callback_url="https://client.example.com/hook")

    assert json.loads(callback.calls[0].request.content)["business"]["industry"] == "Software"


@respx.mock
@pytest.mark.parametrize("answer", [{"return_value": httpx.Response(500)}, {"side_effect": httpx.ConnectError("down")}])
def test_failed_callback_does_not_fail_the_job(pipeline, answer):
    respx.post("https://client.example.com/hook").mock(**answer)

    assert run(callback_url="https://client.example.com/hook").status == JobStatus.done

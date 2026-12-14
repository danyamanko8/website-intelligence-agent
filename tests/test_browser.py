"""Runs real Chromium against a local server: `playwright install chromium` first."""

import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from playwright.sync_api import Error, sync_playwright

from app.http_client import UnsafeUrlError
from app.pipeline import browser
from app.pipeline.browser import RenderError, render

PAGE = b"""<html><body style="height: 9000px; margin: 0">
<script>document.body.prepend('rendered by ' + navigator.userAgent)</script>
<button aria-label="Accept all" onclick="this.remove()">Accept</button></body></html>"""


@pytest.fixture(scope="module", autouse=True)
def chromium():
    try:
        with sync_playwright() as playwright:
            playwright.chromium.launch().close()
    except Error:
        if os.environ.get("CI"):
            raise
        pytest.skip("Chromium is not installed")


@pytest.fixture
def site():
    paths = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            paths.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(PAGE)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/", paths
    server.shutdown()


def test_page_is_rendered_with_a_screenshot(site, settings, monkeypatch):
    monkeypatch.setattr(browser, "ensure_public_url", lambda url: None)
    monkeypatch.setattr(browser, "is_public_address", lambda address: True)

    page = render(site[0], want_screenshot=True)

    assert page.status == 200
    assert f"rendered by {settings.user_agent}" in page.html
    assert "Accept all" not in page.html
    width, height = (int.from_bytes(page.screenshot[start : start + 4]) for start in (16, 20))
    assert (width, height) == (1440, browser.MAX_SCREENSHOT_HEIGHT)


def test_private_address_is_never_requested(site):
    url, paths = site

    with pytest.raises(RenderError, match="ERR_BLOCKED_BY_CLIENT"):
        render(url)
    assert paths == []


def test_answer_from_a_private_server_is_dropped(site, monkeypatch):
    # What a redirect to an internal host looks like: the filter never saw it.
    monkeypatch.setattr(browser, "ensure_public_url", lambda url: None)

    with pytest.raises(UnsafeUrlError):
        render(site[0])

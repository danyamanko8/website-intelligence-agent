import httpx
import pytest
import respx

from app.pipeline import fetch as fetch_module
from app.pipeline import scrapingant
from app.pipeline.fetch import FetchError, FetchResult, _looks_blocked, _visible_text_len, fetch_page


def test_visible_text_len_ignores_script_and_style():
    html = "<html><body><script>var x = 1;</script><style>.a{}</style><p>hello world</p></body></html>"
    assert _visible_text_len(html) == len("hello world")


def test_looks_blocked_detects_cloudflare_challenge_despite_sufficient_length():
    # Real Cloudflare "Just a moment..." interstitial text is ~260 chars -- long
    # enough to clear a pure length check, so this must be caught by content
    # signature instead.
    html = (
        "<html><head><title>Just a moment...</title></head><body>"
        "rozetka.com.ua Performing security verification "
        "This website uses a security service to protect against malicious bots. "
        "This page is displayed while the website verifies you are not a bot. "
        "Ray ID: a23c99580a3eb183 Performance and Security by Cloudflare Privacy"
        "</body></html>"
    )
    assert len(html) > 200
    assert _looks_blocked(html) is True


def test_looks_blocked_accepts_real_content():
    html = "<html><head><title>Acme</title></head><body>" + "Real product info. " * 20 + "</body></html>"
    assert _looks_blocked(html) is False


@respx.mock
def test_fetch_page_returns_plain_html_when_content_sufficient():
    long_text = "Lorem ipsum dolor sit amet. " * 20
    respx.get("https://robots-ok.example.com/robots.txt").mock(return_value=httpx.Response(404))
    respx.get("https://robots-ok.example.com/").mock(
        return_value=httpx.Response(200, html=f"<html><body><p>{long_text}</p></body></html>")
    )

    result = fetch_page("https://robots-ok.example.com/")

    assert result.fetch_method == "http"
    assert "Lorem ipsum" in result.html


@respx.mock
def test_fetch_page_raises_on_4xx_without_retry():
    respx.get("https://gone.example.com/robots.txt").mock(return_value=httpx.Response(404))
    route = respx.get("https://gone.example.com/").mock(return_value=httpx.Response(404))

    with pytest.raises(FetchError):
        fetch_page("https://gone.example.com/")

    assert route.call_count == 1


@respx.mock
def test_fetch_page_respects_robots_disallow():
    respx.get("https://blocked.example.com/robots.txt").mock(
        return_value=httpx.Response(200, text="User-agent: *\nDisallow: /\n")
    )

    with pytest.raises(FetchError):
        fetch_page("https://blocked.example.com/")


@respx.mock
def test_fetch_page_falls_back_to_playwright_on_403(monkeypatch):
    long_text = "Lorem ipsum dolor sit amet. " * 20
    respx.get("https://waf.example.com/robots.txt").mock(return_value=httpx.Response(404))
    respx.get("https://waf.example.com/").mock(return_value=httpx.Response(403))

    monkeypatch.setattr(
        fetch_module,
        "_fetch_with_playwright",
        lambda url, want_screenshot=False: FetchResult(
            html=f"<html><body><p>{long_text}</p></body></html>",
            final_url=url,
            fetch_method="playwright",
        ),
    )

    result = fetch_page("https://waf.example.com/")

    assert result.fetch_method == "playwright"
    assert "Lorem ipsum" in result.html


@respx.mock
def test_fetch_page_falls_back_to_scrapingant_when_playwright_still_blocked(monkeypatch):
    long_text = "Real content behind the challenge. " * 10
    respx.get("https://cf-protected.example.com/robots.txt").mock(return_value=httpx.Response(404))
    respx.get("https://cf-protected.example.com/").mock(return_value=httpx.Response(403))

    monkeypatch.setattr(
        fetch_module,
        "_fetch_with_playwright",
        lambda url, want_screenshot=False: FetchResult(html="<html><body>Just a moment...</body></html>", final_url=url, fetch_method="playwright"),
    )
    monkeypatch.setattr(scrapingant, "is_configured", lambda: True)
    monkeypatch.setattr(scrapingant, "fetch_html", lambda url: f"<html><body><p>{long_text}</p></body></html>")

    result = fetch_page("https://cf-protected.example.com/")

    assert result.fetch_method == "scrapingant"
    assert "Real content" in result.html


@respx.mock
def test_fetch_page_degrades_gracefully_when_scrapingant_not_configured(monkeypatch):
    respx.get("https://cf-protected2.example.com/robots.txt").mock(return_value=httpx.Response(404))
    respx.get("https://cf-protected2.example.com/").mock(return_value=httpx.Response(403))

    monkeypatch.setattr(
        fetch_module,
        "_fetch_with_playwright",
        lambda url, want_screenshot=False: FetchResult(html="<html><body>Just a moment...</body></html>", final_url=url, fetch_method="playwright"),
    )
    monkeypatch.setattr(scrapingant, "is_configured", lambda: False)

    result = fetch_page("https://cf-protected2.example.com/")

    assert result.fetch_method == "playwright"
    assert "Just a moment" in result.html

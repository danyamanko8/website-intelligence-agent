import httpx
import pytest
import respx

from app.pipeline.fetch import FetchError, _visible_text_len, fetch_page


def test_visible_text_len_ignores_script_and_style():
    html = "<html><body><script>var x = 1;</script><style>.a{}</style><p>hello world</p></body></html>"
    assert _visible_text_len(html) == len("hello world")


@respx.mock
def test_fetch_page_returns_plain_html_when_content_sufficient():
    long_text = "Lorem ipsum dolor sit amet. " * 20
    respx.get("https://robots-ok.example.com/robots.txt").mock(return_value=httpx.Response(404))
    respx.get("https://robots-ok.example.com/").mock(
        return_value=httpx.Response(200, html=f"<html><body><p>{long_text}</p></body></html>")
    )

    result = fetch_page("https://robots-ok.example.com/")

    assert result.used_playwright is False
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

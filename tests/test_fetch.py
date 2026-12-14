import httpx
import pytest
import respx

from app.http_client import UnsafeUrlError
from app.pipeline import browser
from app.pipeline.browser import RenderedPage, RenderError
from app.pipeline.fetch import FetchError, fetch_page

URL = "https://acme.example.com/"
ARTICLE = f"<html><body><p>{'We build widgets for factories. ' * 20}</p></body></html>"
EMPTY_APP = "<html><head><title>Acme</title></head><body><div id='root'></div></body></html>"
CHALLENGE = "<html><head><title>Just a moment...</title></head><body>Checking your browser</body></html>"


@pytest.fixture
def robots():
    """robots.txt by host. A host that is not here has none."""
    return {}


@pytest.fixture(autouse=True)
def web(robots):
    def robots_txt(request):
        text = robots.get(request.url.host)
        return httpx.Response(200, text=text) if text else httpx.Response(404)

    with respx.mock(assert_all_called=False) as router:
        router.get(path="/robots.txt").mock(side_effect=robots_txt)
        yield router


@pytest.fixture
def render(monkeypatch):
    """Replaces the browser. Set .page or .error to choose what it does."""

    class Browser:
        def __init__(self):
            self.page = None
            self.error = None
            self.urls = []

        def __call__(self, url, want_screenshot=False):
            self.urls.append(url)
            if self.error:
                raise self.error
            return self.page

    fake = Browser()
    monkeypatch.setattr(browser, "render", fake)
    return fake


def test_plain_page_needs_no_browser(web, render):
    web.get(URL).mock(return_value=httpx.Response(200, html=ARTICLE))

    result = fetch_page(URL)

    assert result.fetch_method == "http"
    assert "widgets" in result.html
    assert render.urls == []


def test_almost_empty_page_is_rendered(web, render):
    web.get(URL).mock(return_value=httpx.Response(200, html=EMPTY_APP))
    render.page = RenderedPage(html=ARTICLE, final_url=URL, status=200, screenshot=b"png")

    result = fetch_page(URL, want_screenshot=True)

    assert result.fetch_method == "browser"
    assert result.screenshot == b"png"


def test_short_page_is_kept_when_the_browser_fails(web, render):
    web.get(URL).mock(return_value=httpx.Response(200, html=EMPTY_APP))
    render.error = RenderError("no browser")

    assert fetch_page(URL).fetch_method == "http"


def test_page_that_renders_a_private_address_is_dropped(web, render):
    web.get(URL).mock(return_value=httpx.Response(200, html=EMPTY_APP))
    render.error = UnsafeUrlError("http://10.0.0.5/ is not a public address")

    with pytest.raises(FetchError, match="not a public address"):
        fetch_page(URL)


@pytest.mark.parametrize("status", [401, 403, 429])
def test_refusal_is_respected(web, render, status):
    route = web.get(URL).mock(return_value=httpx.Response(status, html=CHALLENGE))

    with pytest.raises(FetchError, match="refused automated access"):
        fetch_page(URL)
    assert route.call_count == 1
    assert render.urls == []


def test_challenge_page_is_an_error(web, render):
    web.get(URL).mock(return_value=httpx.Response(200, html=CHALLENGE))

    with pytest.raises(FetchError, match="bot challenge"):
        fetch_page(URL)
    assert render.urls == []


def test_challenge_shown_only_in_the_browser_is_an_error(web, render):
    web.get(URL).mock(return_value=httpx.Response(200, html=EMPTY_APP))
    render.page = RenderedPage(html=CHALLENGE, final_url=URL, status=200)

    with pytest.raises(FetchError, match="bot challenge"):
        fetch_page(URL)


def test_article_with_a_challenge_phrase_is_not_a_challenge(web):
    article = ARTICLE.replace("</p>", f"{'More about our tools. ' * 100} It takes just a moment to sign up.</p>")
    web.get(URL).mock(return_value=httpx.Response(200, html=article))

    assert fetch_page(URL).fetch_method == "http"


def test_missing_page_is_not_retried(web):
    route = web.get(URL).mock(return_value=httpx.Response(404))

    with pytest.raises(FetchError, match="HTTP 404"):
        fetch_page(URL)
    assert route.call_count == 1


def test_server_error_is_retried(web):
    route = web.get(URL).mock(side_effect=[httpx.Response(503), httpx.Response(200, html=ARTICLE)])

    assert fetch_page(URL).fetch_method == "http"
    assert route.call_count == 2


def test_server_error_that_stays_is_reported(web):
    web.get(URL).mock(return_value=httpx.Response(500))

    with pytest.raises(FetchError, match="HTTP 500"):
        fetch_page(URL)


@pytest.mark.parametrize(
    ("error", "message"), [(httpx.ReadTimeout("slow"), "timed out"), (httpx.ConnectError("down"), "could not fetch")]
)
def test_network_errors_are_reported(web, error, message):
    web.get(URL).mock(side_effect=error)

    with pytest.raises(FetchError, match=message):
        fetch_page(URL)


def test_file_is_not_a_page(web):
    web.get(URL).mock(return_value=httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF"))

    with pytest.raises(FetchError, match="application/pdf"):
        fetch_page(URL)


def test_robots_txt_is_obeyed(web, robots):
    robots["acme.example.com"] = "User-agent: *\nDisallow: /\n"
    page = web.get(URL).mock(return_value=httpx.Response(200, html=ARTICLE))

    with pytest.raises(FetchError, match=r"robots\.txt"):
        fetch_page(URL)
    assert not page.called


def test_robots_txt_of_a_redirect_target_is_obeyed(web, robots):
    robots["other.example.com"] = "User-agent: *\nDisallow: /\n"
    web.get(URL).mock(return_value=httpx.Response(302, headers={"location": "https://other.example.com/"}))
    target = web.get("https://other.example.com/").mock(return_value=httpx.Response(200, html=ARTICLE))

    with pytest.raises(FetchError, match=r"robots\.txt"):
        fetch_page(URL)
    assert not target.called


def test_redirect_is_followed(web):
    web.get(URL).mock(return_value=httpx.Response(301, headers={"location": "/en"}))
    web.get(f"{URL}en").mock(return_value=httpx.Response(200, html=ARTICLE))

    assert fetch_page(URL).final_url == f"{URL}en"


def test_redirect_loop_ends(web):
    web.get(URL).mock(return_value=httpx.Response(302, headers={"location": URL}))

    with pytest.raises(FetchError, match="too many redirects"):
        fetch_page(URL)

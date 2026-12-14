import logging
from dataclasses import dataclass
from urllib.parse import urljoin

import httpx
from selectolax.lexbor import LexborHTMLParser
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from app import http_client
from app.pipeline import browser
from app.pipeline.ratelimit import throttle
from app.pipeline.robots import is_allowed

logger = logging.getLogger(__name__)

# Less visible text than this usually means an app that renders in the browser.
MIN_VISIBLE_TEXT_CHARS = 200
# Challenge pages are short. A long page that contains one of the phrases is an
# article, not a challenge.
MAX_CHALLENGE_TEXT_CHARS = 1500
MAX_REDIRECTS = 5
REFUSED_STATUSES = (401, 403, 429)

_CHALLENGE_PHRASES = (
    "just a moment",
    "checking your browser",
    "performing security verification",
    "verify you are human",
    "verify you are a human",
    "attention required! | cloudflare",
    "pardon our interruption",
    "request unsuccessful. incapsula",
    "enable javascript and cookies to continue",
)


class FetchError(Exception):
    """The page could not be read. The message is shown to the API client."""


@dataclass
class FetchResult:
    html: str
    final_url: str
    fetch_method: str  # "http" | "browser"
    # Set only when the page had to be rendered anyway and a screenshot was wanted.
    screenshot: bytes | None = None


def fetch_page(url: str, want_screenshot: bool = False) -> FetchResult:
    """Plain GET first; a browser only for pages that come back almost empty.

    A site that refuses the request or shows a bot challenge is left alone: the
    service does not try to get around it."""
    response = _get_page(url)
    plain = FetchResult(html=response.text, final_url=str(response.url), fetch_method="http")
    _raise_if_challenge(plain)
    if len(_visible_text(plain.html)) >= MIN_VISIBLE_TEXT_CHARS:
        return plain

    logger.info("%s has almost no text, rendering it", plain.final_url)
    try:
        page = browser.render(plain.final_url, want_screenshot=want_screenshot)
    except http_client.UnsafeUrlError as exc:
        raise FetchError(str(exc)) from exc
    except browser.RenderError as exc:
        logger.warning("could not render %s: %s", plain.final_url, exc)
        return plain

    if page.status and page.status >= 400:
        raise FetchError(_status_message(page.status, page.final_url))
    _raise_if_disallowed(page.final_url)
    rendered = FetchResult(page.html, page.final_url, "browser", page.screenshot)
    _raise_if_challenge(rendered)
    return rendered


def _get_page(url: str) -> httpx.Response:
    """Follows redirects one by one, so robots.txt is checked for every host."""
    for _ in range(MAX_REDIRECTS + 1):
        _raise_if_disallowed(url)
        try:
            response = _http_get(url)
        except httpx.HTTPStatusError as exc:
            raise FetchError(_status_message(exc.response.status_code, url)) from exc
        except httpx.TimeoutException as exc:
            raise FetchError(f"timed out fetching {url}") from exc
        except http_client.REQUEST_ERRORS as exc:
            raise FetchError(f"could not fetch {url}: {exc}") from exc

        if response.has_redirect_location:
            url = urljoin(url, response.headers["location"])
            continue
        if response.status_code >= 400:
            raise FetchError(_status_message(response.status_code, url))
        content_type = response.headers.get("content-type", "text/html").split(";")[0].strip().lower()
        if content_type not in ("text/html", "application/xhtml+xml"):
            raise FetchError(f"{url} is {content_type}, not a web page")
        return response
    raise FetchError(f"too many redirects from {url}")


def _is_transient(exc: BaseException) -> bool:
    return isinstance(exc, httpx.TransportError | httpx.HTTPStatusError)


@retry(
    retry=retry_if_exception(_is_transient),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=8),
    reraise=True,
)
def _http_get(url: str) -> httpx.Response:
    throttle(url)
    response = http_client.get(url, follow_redirects=False)
    if response.is_server_error:
        response.raise_for_status()
    return response


def _status_message(status: int, url: str) -> str:
    if status in REFUSED_STATUSES:
        return f"{url} refused automated access (HTTP {status})"
    return f"HTTP {status} fetching {url}"


def _raise_if_disallowed(url: str) -> None:
    if not is_allowed(url):
        raise FetchError(f"robots.txt disallows fetching {url}")


def _raise_if_challenge(result: FetchResult) -> None:
    if _is_challenge(result.html):
        raise FetchError(f"{result.final_url} answered with a bot challenge")


def _is_challenge(html: str) -> bool:
    text = _visible_text(html)
    return len(text) <= MAX_CHALLENGE_TEXT_CHARS and any(phrase in text.lower() for phrase in _CHALLENGE_PHRASES)


def _visible_text(html: str) -> str:
    tree = LexborHTMLParser(html)
    for tag in tree.css("script, style, noscript"):
        tag.decompose()
    title = tree.css_first("title")
    title_text = title.text(strip=True) if title else ""
    body_text = tree.body.text(separator=" ", strip=True) if tree.body else ""
    return f"{title_text} {body_text}".strip()

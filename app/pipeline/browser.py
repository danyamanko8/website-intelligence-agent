import logging
from dataclasses import dataclass
from urllib.parse import urlsplit

from app.config import get_settings
from app.http_client import UnsafeUrlError, ensure_public_url, is_public_address
from app.pipeline.ratelimit import throttle

logger = logging.getLogger(__name__)

VIEWPORT = {"width": 1440, "height": 900}
# A style description needs the top of the page, not a 30,000 px scroll.
MAX_SCREENSHOT_HEIGHT = 4000

COOKIE_BANNER_SELECTORS = [
    "#onetrust-accept-btn-handler",
    "button#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll",
    "[data-testid='cookie-accept']",
    "button[aria-label='Accept all']",
    "button[aria-label='Accept cookies']",
    "text=/^(Accept all|Accept All Cookies|I Accept|Accept)$/i",
    "text=/^(Agree|Ich stimme zu|J'accepte|Aceptar)$/i",
]


class RenderError(Exception):
    pass


@dataclass
class RenderedPage:
    html: str
    final_url: str
    status: int | None
    screenshot: bytes | None = None


def render(url: str, want_screenshot: bool = False) -> RenderedPage:
    """Opens the page in headless Chromium under the same user agent as the plain
    HTTP client."""
    from playwright.sync_api import Error as PlaywrightError  # heavy, and not needed for most sites

    try:
        return _render(url, want_screenshot)
    except PlaywrightError as exc:
        raise RenderError(str(exc)) from exc


def _render(url: str, want_screenshot: bool) -> RenderedPage:
    from playwright.sync_api import sync_playwright

    settings = get_settings()
    throttle(url)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            context = browser.new_context(user_agent=settings.user_agent, viewport=VIEWPORT, service_workers="block")
            context.route("**/*", _PrivateRequestFilter())
            # Requests of a web socket do not go through the filter.
            context.route_web_socket("**/*", lambda web_socket: web_socket.close())
            page = context.new_page()
            page.set_default_timeout(settings.playwright_timeout_ms)
            responses: list = []
            context.on("response", responses.append)

            response = page.goto(url, wait_until="domcontentloaded")
            _wait_until_quiet(page)
            _dismiss_cookie_banners(page)
            html = page.content()
            screenshot = _screenshot(page) if want_screenshot else None
            _ensure_public_servers(responses)
            return RenderedPage(
                html=html,
                final_url=page.url,
                status=response.status if response else None,
                screenshot=screenshot,
            )
        finally:
            browser.close()


class _PrivateRequestFilter:
    def __init__(self) -> None:
        self._allowed: dict[str, bool] = {}

    def __call__(self, route) -> None:
        origin = "{0.scheme}://{0.netloc}".format(urlsplit(route.request.url))
        if origin not in self._allowed:
            try:
                ensure_public_url(origin)
                self._allowed[origin] = True
            except UnsafeUrlError:
                self._allowed[origin] = False
        if self._allowed[origin]:
            route.continue_()
        else:
            route.abort("blockedbyclient")


def _ensure_public_servers(responses: list) -> None:
    """Playwright does not route redirected requests, so look at which servers
    actually answered and drop the whole page if one of them was private."""
    from playwright.sync_api import Error as PlaywrightError

    for response in responses:
        try:
            server = response.server_addr()
        except PlaywrightError:  # the browser keeps no address for some responses
            continue
        if server and not is_public_address(server["ipAddress"].strip("[]")):
            raise UnsafeUrlError(f"{response.url} is not a public address")


def _wait_until_quiet(page) -> None:
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

    try:
        page.wait_for_load_state("networkidle")
    except PlaywrightTimeoutError:
        logger.info("%s never went quiet, using it as it is", page.url)


def _dismiss_cookie_banners(page) -> None:
    from playwright.sync_api import Error as PlaywrightError

    for selector in COOKIE_BANNER_SELECTORS:
        try:
            button = page.locator(selector).first
            if button.is_visible():
                button.click(timeout=1000)
                page.wait_for_timeout(300)
        except PlaywrightError:
            continue


def _screenshot(page) -> bytes | None:
    from playwright.sync_api import Error as PlaywrightError

    try:
        page_height = page.evaluate("document.documentElement.scrollHeight")
        height = min(max(page_height, VIEWPORT["height"]), MAX_SCREENSHOT_HEIGHT)
        clip = {"x": 0, "y": 0, "width": VIEWPORT["width"], "height": height}
        return page.screenshot(full_page=True, clip=clip, type="png")
    except PlaywrightError as exc:
        logger.warning("screenshot failed for %s: %s", page.url, exc)
        return None

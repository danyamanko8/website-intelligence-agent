import logging
import time
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

from app import http_client
from app.config import get_settings

logger = logging.getLogger(__name__)

_CACHE: dict[str, tuple[RobotFileParser, float]] = {}
_CACHE_TTL_SECONDS = 3600
_MAX_CACHE_ENTRIES = 2000


def is_allowed(url: str) -> bool:
    """Checks robots.txt for our user agent. A missing or unreachable robots.txt
    means allowed."""
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"

    cached = _CACHE.get(origin)
    if cached and time.monotonic() - cached[1] < _CACHE_TTL_SECONDS:
        parser = cached[0]
    else:
        parser = _load(origin)
        if len(_CACHE) >= _MAX_CACHE_ENTRIES:
            _CACHE.clear()
        _CACHE[origin] = (parser, time.monotonic())

    return parser.can_fetch(get_settings().user_agent, url)


def _load(origin: str) -> RobotFileParser:
    parser = RobotFileParser()
    lines: list[str] = []
    try:
        response = http_client.get(f"{origin}/robots.txt")
        if response.is_success:
            lines = response.text.splitlines()
    except http_client.REQUEST_ERRORS as exc:
        logger.info("no robots.txt at %s: %s", origin, exc)
    parser.parse(lines)
    return parser

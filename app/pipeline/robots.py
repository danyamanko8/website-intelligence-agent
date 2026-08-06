import logging
import time
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)

_CACHE: dict[str, tuple[RobotFileParser, float]] = {}
_CACHE_TTL_SECONDS = 3600
# A long-running worker fetching many distinct domains would otherwise grow
# this dict forever; cheap enough to just drop everything past a size cap
# rather than implement real LRU eviction for a best-effort robots.txt cache.
_MAX_CACHE_ENTRIES = 2000


def _robots_url(url: str) -> str:
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}/robots.txt"

def _origin(url: str) -> str:
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}"


def is_allowed(url: str) -> bool:
    """Best-effort robots.txt check. Fails open (allowed) if robots.txt can't be fetched
    or parsed, since a missing/broken robots.txt is not a disallow signal."""
    settings = get_settings()
    origin = _origin(url)

    cached = _CACHE.get(origin)
    if cached and (time.monotonic() - cached[1]) < _CACHE_TTL_SECONDS:
        parser = cached[0]
    else:
        parser = RobotFileParser()
        try:
            resp = httpx.get(
                _robots_url(url),
                headers={"User-Agent": settings.user_agent},
                timeout=settings.request_timeout_seconds,
                follow_redirects=True,
            )
            if resp.status_code >= 400:
                parser.parse([])
            else:
                parser.parse(resp.text.splitlines())
        except httpx.HTTPError as exc:
            logger.warning("robots.txt fetch failed for %s: %s", origin, exc)
            parser.parse([])
        if len(_CACHE) >= _MAX_CACHE_ENTRIES:
            _CACHE.clear()
        _CACHE[origin] = (parser, time.monotonic())

    return parser.can_fetch(settings.user_agent, url)

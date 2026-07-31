import threading
import time
from urllib.parse import urlparse

_MIN_INTERVAL_SECONDS = 1.0
_lock = threading.Lock()
_last_request_at: dict[str, float] = {}


def throttle(url: str) -> None:
    """Blocks briefly so requests to the same domain stay >= 1/sec apart.
    Process-local only -- fine for a single worker; a multi-worker deployment
    would need this backed by Redis, but that's overkill for this service's scale."""
    domain = urlparse(url).netloc
    with _lock:
        last = _last_request_at.get(domain, 0.0)
        wait = _MIN_INTERVAL_SECONDS - (time.monotonic() - last)
        if wait > 0:
            time.sleep(wait)
        _last_request_at[domain] = time.monotonic()

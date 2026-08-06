import threading
import time
from urllib.parse import urlparse

_MIN_INTERVAL_SECONDS = 1.0
# A long-running worker shouldn't accumulate one lock/timestamp per domain it
# has ever touched -- crude but sufficient: reset once the registry gets large.
_MAX_TRACKED_DOMAINS = 2000

_registry_lock = threading.Lock()
_domain_locks: dict[str, threading.Lock] = {}
_last_request_at: dict[str, float] = {}


def _lock_for(domain: str) -> threading.Lock:
    with _registry_lock:
        lock = _domain_locks.get(domain)
        if lock is None:
            if len(_domain_locks) >= _MAX_TRACKED_DOMAINS:
                _domain_locks.clear()
                _last_request_at.clear()
            lock = threading.Lock()
            _domain_locks[domain] = lock
        return lock


def throttle(url: str) -> None:
    """Blocks briefly so requests to the same domain stay >= 1/sec apart.
    Process-local only -- fine for a single worker; a multi-worker deployment
    would need this backed by Redis, but that's overkill for this service's scale.

    Each domain gets its own lock, held for the domain's own sleep -- that still
    serializes concurrent requests *to that one domain* (the intended behavior),
    it just no longer serializes requests to *other* domains too. Previously a
    single global lock wrapped the whole function including time.sleep(), so
    throttling one domain blocked every other domain's fetches in the same
    worker process for the duration of that sleep."""
    domain = urlparse(url).netloc
    lock = _lock_for(domain)
    with lock:
        last = _last_request_at.get(domain, 0.0)
        wait = _MIN_INTERVAL_SECONDS - (time.monotonic() - last)
        if wait > 0:
            time.sleep(wait)
        _last_request_at[domain] = time.monotonic()

import threading
import time
from urllib.parse import urlsplit

MIN_INTERVAL_SECONDS = 1.0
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
            lock = _domain_locks[domain] = threading.Lock()
        return lock


def throttle(url: str) -> None:
    """Keeps requests to one domain at least a second apart, within this process.
    The lock is per domain, so waiting for one site does not hold up another."""
    domain = urlsplit(url).netloc
    with _lock_for(domain):
        last = _last_request_at.get(domain)
        if last is not None:
            wait = MIN_INTERVAL_SECONDS - (time.monotonic() - last)
            if wait > 0:
                time.sleep(wait)
        _last_request_at[domain] = time.monotonic()

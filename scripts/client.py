"""A small client for the API, standard library only."""

import json
import time
import urllib.error
import urllib.request


class ApiError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"HTTP {status}: {detail}")
        self.status = status


def extract(api: str, url: str, timeout: float = 600, **options) -> dict:
    """Starts a job and waits for its result."""
    job = _request(f"{api}/extract", {"url": url, **options})
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = _request(f"{api}/extract/{job['job_id']}")
        if result["status"] in ("done", "failed"):
            return result
        time.sleep(1)
    raise TimeoutError(f"job {job['job_id']} is still {result['status']} after {timeout:.0f} s")


def _request(url: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        raise ApiError(exc.code, exc.read().decode()) from exc

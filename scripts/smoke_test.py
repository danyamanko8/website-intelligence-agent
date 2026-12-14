#!/usr/bin/env python3
"""Checks a running stack. Needs no Gemini key: without one a job still reads the
site and finishes with a warning.

    python3 scripts/smoke_test.py [http://localhost:8000]
"""

import sys

from client import ApiError, extract


def main() -> None:
    api = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"

    for url in ("http://redis:6379/", "http://169.254.169.254/"):
        try:
            extract(api, url)
        except ApiError as exc:
            if exc.status != 422:
                raise
            print(f"ok: {url} is rejected")
        else:
            sys.exit(f"{url} was accepted")

    # A short page, so the job goes through the browser as well.
    result = extract(api, "https://example.com/", include_screenshot=True, force_refresh=True)
    if result["status"] != "done" or not result["visuals"]["dominant_colors"]:
        sys.exit(f"the job did not finish as expected: {result}")
    print(f"ok: read {result['meta']['pages_crawled']}, warnings: {result['meta']['warnings']}")


if __name__ == "__main__":
    main()

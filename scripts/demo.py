#!/usr/bin/env python3
"""Runs one job and prints the result as text instead of JSON.

python3 scripts/demo.py https://www.python.org --screenshot
"""

import argparse
import sys
import urllib.error

from client import ApiError, extract


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("url")
    parser.add_argument("--screenshot", action="store_true", help="also describe the visual style")
    parser.add_argument("--fresh", action="store_true", help="ignore the cache")
    parser.add_argument("--api", default="http://localhost:8000")
    args = parser.parse_args()

    try:
        result = extract(args.api, args.url, include_screenshot=args.screenshot, force_refresh=args.fresh)
    except (ApiError, TimeoutError, urllib.error.URLError) as exc:
        sys.exit(f"error: {exc}")
    if result["status"] == "failed":
        sys.exit(f"failed: {result['error']}")
    show(result)


def show(result: dict) -> None:
    business, visuals, meta = result["business"], result["visuals"], result["meta"]
    sections = {
        "Business": {
            "Industry": business["industry"],
            "Summary": business["summary"],
            "Products": business["products_or_services"],
            "Audience": business["target_audience"],
            "Tone": business["tone_of_voice"],
            "Keywords": ", ".join(business["keywords"]),
        },
        "Visuals": {
            "Logo": visuals["logo_url"],
            "Images": visuals["hero_images"],
            "Colours": " ".join(visuals["dominant_colors"]),
            "Style": visuals["style_description"],
        },
        "Job": {
            "Pages": meta["pages_crawled"],
            "Time": f"{meta['processing_time_ms'] / 1000:.1f} s{' (cached)' if meta['cache_hit'] else ''}",
            "Warnings": meta["warnings"],
        },
    }
    for title, fields in sections.items():
        print(f"\n{title}")
        for name, value in fields.items():
            if isinstance(value, list):
                value = "".join(f"\n    - {item}" for item in value)
            print(f"  {name + ':':<10} {value or '-'}")


if __name__ == "__main__":
    main()

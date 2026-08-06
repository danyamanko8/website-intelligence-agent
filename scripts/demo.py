#!/usr/bin/env python3
"""Live-demo helper: calls /extract, polls to completion, and prints a
readable "client profile card" instead of raw JSON -- meant for showing the
service to clients/stakeholders during a call, not for automated use.

Usage:
    python3 scripts/demo.py https://example.com
    python3 scripts/demo.py https://example.com --screenshot
    python3 scripts/demo.py https://example.com --fresh   # force_refresh=true
    python3 scripts/demo.py --replay scripts/demo_fixtures/stripe.json

`--replay <file>` skips the live API entirely and renders a saved response --
a safety net if wifi/API dies mid-meeting. Capture fixtures ahead of time with:
    curl -s http://localhost:8000/extract/<job_id> > scripts/demo_fixtures/name.json
"""
import json
import sys
import time
import urllib.request

API = "http://localhost:8000"
BOLD = "\033[1m"
DIM = "\033[2m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
RED = "\033[31m"
CYAN = "\033[36m"
RESET = "\033[0m"


def post_json(path: str, payload: dict) -> dict:
    req = urllib.request.Request(
        f"{API}{path}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read())


def get_json(path: str) -> dict:
    with urllib.request.urlopen(f"{API}{path}") as resp:
        return json.loads(resp.read())


def bullet_list(items, indent="    "):
    return "\n".join(f"{indent}- {item}" for item in items) if items else f"{indent}{DIM}(none){RESET}"


def render_swatches(colors):
    if not colors:
        return f"{DIM}(no screenshot requested / captured){RESET}"
    return "  ".join(f"{c}" for c in colors)


def main():
    if len(sys.argv) < 2:
        print("usage: demo.py <url> [--screenshot] [--fresh]  |  demo.py --replay <file>")
        sys.exit(1)

    if sys.argv[1] == "--replay":
        with open(sys.argv[2]) as f:
            result = json.load(f)
        print(f"\n{BOLD}→ (replay) {result.get('url')}{RESET}\n")
        render(result)
        return

    url = sys.argv[1]
    include_screenshot = "--screenshot" in sys.argv[2:]
    force_refresh = "--fresh" in sys.argv[2:]

    print(f"\n{BOLD}→ Аналізуємо: {url}{RESET}")
    if include_screenshot:
        print(f"{DIM}  (зі скриншотом і аналізом стилю){RESET}")

    t0 = time.monotonic()
    job = post_json(
        "/extract",
        {"url": url, "include_screenshot": include_screenshot, "force_refresh": force_refresh},
    )
    job_id = job["job_id"]

    result = None
    while True:
        result = get_json(f"/extract/{job_id}")
        if result["status"] in ("done", "failed"):
            break
        time.sleep(1)
    elapsed = time.monotonic() - t0

    print(f"{DIM}  ({elapsed:.1f}s){RESET}\n")
    render(result)


def render(result: dict) -> None:

    if result["status"] == "failed":
        print(f"{RED}✗ Не вдалося отримати дані: {result.get('error')}{RESET}\n")
        return

    business = result.get("business") or {}
    visuals = result.get("visuals") or {}
    meta = result.get("meta") or {}

    if business.get("content_unavailable"):
        print(f"{YELLOW}⚠ Контент виглядає непридатним для аналізу: "
              f"{business.get('content_unavailable_reason') or 'причина не вказана'}{RESET}")
        print(f"{DIM}  (сервіс чесно про це повідомляє замість вигаданих даних){RESET}\n")

    print(f"{BOLD}{CYAN}┌─ Бізнес-профіль {'─' * 40}{RESET}")
    print(f"  {BOLD}Індустрія:{RESET}       {business.get('industry') or '—'}")
    print(f"  {BOLD}Аудиторія:{RESET}       {business.get('target_audience') or '—'}")
    print(f"  {BOLD}Тон комунікації:{RESET} {business.get('tone_of_voice') or '—'}")
    print(f"  {BOLD}Опис:{RESET}")
    print(f"    {business.get('summary') or '—'}")
    print(f"  {BOLD}Продукти/послуги:{RESET}")
    print(bullet_list(business.get("products_or_services", [])))
    print(f"  {BOLD}Ключові слова:{RESET} {', '.join(business.get('keywords', [])) or '—'}")
    print(f"{CYAN}└{'─' * 58}{RESET}\n")

    print(f"{BOLD}{CYAN}┌─ Візуальна ідентика {'─' * 37}{RESET}")
    print(f"  {BOLD}Логотип:{RESET} {visuals.get('logo_url') or '—'}")
    print(f"  {BOLD}Hero-зображення:{RESET}")
    print(bullet_list(visuals.get("hero_images", [])))
    print(f"  {BOLD}Домінантні кольори:{RESET} {render_swatches(visuals.get('dominant_colors', []))}")
    print(f"  {BOLD}Опис стилю:{RESET} {visuals.get('style_description') or '—'}")
    print(f"{CYAN}└{'─' * 58}{RESET}\n")

    print(f"{BOLD}{CYAN}┌─ Службова інформація {'─' * 36}{RESET}")
    print(f"  {BOLD}Кеш:{RESET} {'так' if meta.get('cache_hit') else 'ні (свіжий запит)'}")
    print(f"  {BOLD}Час обробки:{RESET} {meta.get('processing_time_ms', 0) / 1000:.1f}с")
    print(f"  {BOLD}Проскановані сторінки ({len(meta.get('pages_crawled', []))}):{RESET}")
    print(bullet_list(meta.get("pages_crawled", [])))
    if meta.get("warnings"):
        print(f"  {YELLOW}{BOLD}Попередження:{RESET}")
        for w in meta["warnings"]:
            print(f"    {YELLOW}⚠ {w}{RESET}")
    print(f"{CYAN}└{'─' * 58}{RESET}\n")


if __name__ == "__main__":
    main()

# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A FastAPI + Celery service that takes a company URL and returns structured business
intelligence (industry, products, audience, tone, keywords) and optionally a
visual-style read of the site (dominant colors, style description), via a
scrape → extract → LLM-summarize pipeline backed by Gemini. See `README.md` for the
full API walkthrough and the architecture-decision rationale behind each design
choice below — this file only covers what you need to navigate and modify the code.

## Commands

```bash
# Run the full stack (api on :8000, worker, redis, postgres)
docker compose up --build

# Run tests (host venv, not inside Docker)
source .venv/bin/activate
pip install -r requirements-dev.txt
pytest                              # all tests
pytest tests/test_fetch.py          # one file
pytest tests/test_fetch.py::test_fetch_page_falls_back_to_playwright_on_403  # one test
```

Tests run against the pipeline modules directly (mocked HTTP via `respx`,
monkeypatched Playwright/LLM calls) — they don't need Docker, Redis, Postgres, or
real API keys.

There is no lint/format command configured in this repo.

## Architecture

### Request lifecycle

`POST /extract` (`app/main.py`) writes a `pending` job row to Postgres and enqueues
`run_extraction` (`app/tasks.py`) on Celery; the HTTP response returns immediately
with a `job_id`. All actual work — fetching, rendering, LLM calls — happens in the
Celery worker process, not the API process. `GET /extract/{job_id}` just reads the
job row back from Postgres. An optional `callback_url` gets POSTed the final result
as a webhook instead of (or in addition to) polling.

`app/tasks.py::run_extraction` is the orchestrator; read it first when tracing how a
request flows. Order of operations: cache check → fetch homepage → extract
structured data → discover extra pages → fetch+extract those in parallel →
LLM business summary → optional screenshot/style analysis → assemble `ExtractResult`
→ persist + cache + webhook.

### Pipeline modules (`app/pipeline/`)

- **`fetch.py`** — `fetch_page(url, want_screenshot)` is a 3-tier fallback: plain
  `httpx` GET (bot UA, robots.txt-gated, rate-limited) → Playwright render (real
  browser UA, deliberately not spoofed) → ScrapingAnt (metered, last resort). Each
  tier only escalates if the previous one returned a blocking status code (401/403/429)
  or the content "looks blocked" (`_looks_blocked`: thin text or matches a known
  challenge-page signature list). The returned `FetchResult.looks_blocked` flag
  propagates that signal to the caller instead of silently treating a bot-challenge
  page as a normal success. If a Playwright render was already needed and a
  screenshot was requested, it's captured in that same browser session
  (`FetchResult.screenshot_bytes`) rather than launching a second browser later.
- **`extract.py`** — parses one already-fetched page: title/meta/OG/JSON-LD via
  `selectolax`, main body text via `trafilatura`. Logo detection is deliberately
  restricted to `<header>`/`<nav>` (an `<img>` inside a homepage-link first, a
  `class`/`id` "logo" hint second) — scanning the whole page picks up unrelated
  images (customer-logo carousels, partner-integration icons). Hero-image detection
  filters out small/icon-shaped images the same way.
- **`discover.py`** — finds extra pages worth crawling (about/contact/products/services,
  matched via multilingual keyword lists) from `sitemap.xml` (including expanding a
  `<sitemapindex>` into its child sitemaps) or, failing that, nav/footer links.
  Candidates are chosen round-robin across categories (`CATEGORY_PRIORITY`), not
  "first N in document order" — a nav dominated by near-duplicate "services" links
  shouldn't crowd out the one "about" page.
- **`summarize.py`** — builds the LLM prompt from all fetched pages and calls
  `LLMClient.generate_structured`. The response schema includes a
  `content_unavailable` boolean the model sets itself when the crawled content isn't
  real business content (bot-challenge, maintenance page, 404, paywall) — this is
  the authoritative signal `tasks.py` uses to skip screenshot/style analysis, since a
  fixed-signature block-page check (`fetch.py`'s `_looks_blocked`) misses pages it
  doesn't recognize.
- **`screenshot.py`** — captures + color-quantizes (Pillow median-cut) a full-page
  screenshot. Runs its own `_looks_blocked` check on the rendered page before
  returning — a separately-launched screenshot session can independently hit a
  challenge page even when the content fetch succeeded via a different path.
- **`ratelimit.py`** / **`robots.py`** — process-local, per-domain state (rate-limit
  timestamps, robots.txt parse cache). Each domain gets its own lock in
  `ratelimit.py` so throttling one domain's fetches never blocks another domain's in
  the same worker process. Both caches are size-capped, not real LRU — a
  long-running worker just clears the dict past a threshold rather than tracking
  per-entry recency.

### LLM layer (`app/llm_client.py`)

Single integration point for Gemini (text + vision) so swapping providers later
means touching this file, not the pipeline. Free-tier quota is tracked per model by
Google, so a 429 on the primary model (`gemini-flash-latest`) falls back to a
separate, separately-budgeted model (`gemini-flash-lite-latest`) rather than
retrying the same exhausted quota; `LLMQuotaExhaustedError` is only raised once both
are exhausted. Gemini's structured-output schema rejects fields with default
values, so the LLM-facing Pydantic models (`_BusinessLLMResponse`,
`_StyleDescription` in `summarize.py`) mirror the public models with everything
required, converted after the call returns.

### Storage (`app/storage.py`)

Postgres (`jobs` table) is the source of truth for job status/results — queried by
`GET /extract/{job_id}`. Redis is a separate, TTL'd cache keyed on
**normalized URL path + query + `include_screenshot`**, not bare domain — different
pages on the same domain, or the same page requested with/without a screenshot, must
not collide into one cache entry.

### Concurrency notes

`run_extraction` fetches discovered extra pages concurrently
(`ThreadPoolExecutor`, capped by `_MAX_CONCURRENT_PAGE_FETCHES`) since they're
independent of each other; the per-domain rate limiter still serializes the actual
request rate to any one target domain, so this parallelizes wait time, not request
frequency. Playwright's sync API is safe to use from multiple threads as long as
each call owns its own browser/context/page instances (never shared across threads),
which every call site here does.

## Environment

Config is centralized in `app/config.py` (`Settings`, loaded from `.env`). Notable
non-obvious ones: `max_discovered_pages` (default 3) caps the discovery budget,
`scrapingant_api_key` left empty simply skips that fallback tier entirely (no
error), `cache_ttl_seconds` controls how long a Redis cache entry survives.

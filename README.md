# Website Intelligence Service

Takes a company URL, returns structured business intelligence (industry, products,
audience, tone, keywords) and optionally a visual-style read of the site, via a
FastAPI + Celery pipeline backed by Gemini.

## Architecture decisions (and why)

- **Postgres for job records, Redis for cache + broker/result-backend.** The spec
  allowed either; splitting them is the right call once you have both a queue (needs
  a fast broker) and a job history you actually want to query/audit later (needs a
  real table, not a TTL'd blob).
- **No screenshot storage/serving.** The result schema has `dominant_colors` and
  `style_description`, not a screenshot URL — so the screenshot is captured
  in-memory, fed to color extraction + Gemini vision, and discarded. Adding a file
  store (S3/local volume) would be pure overhead for data nobody asked to keep.
- **Rate limiting is per-process, in-memory** (`pipeline/ratelimit.py`), not
  Redis-backed. Fine at the scale of "one worker fetching one site's few pages at a
  time"; a multi-worker fleet hammering the *same* domain concurrently would need a
  shared limiter instead. Documented as a known gap, not solved speculatively.
- **`llm_client.py` is the only file that knows about Gemini.** `summarize.py` calls
  `generate_structured(prompt, pydantic_schema, image_bytes=...)` — swapping to a
  self-hosted Qwen2.5-VL later means rewriting `LLMClient`, not the pipeline.
- **Gemini structured output** (`response_mime_type=application/json` +
  `response_schema=<pydantic model>`) is used instead of prompting for JSON and
  parsing free text — it's the free-tier feature this exists for. Note: Gemini's
  schema converter rejects fields with default values, so the LLM-facing schema
  (`_BusinessLLMResponse` in `summarize.py`) is a stricter, all-required mirror of
  the public `Business` model — converted after the call returns.
- **`LLMClient.generate_structured` retries transient failures** (3 attempts,
  exponential backoff) instead of the caller's broad `except Exception` silently
  discarding a whole summarization on one dropped connection -- confirmed live
  ("RemoteDisconnected" mid-request during a long ScrapingAnt-heavy job wiped out
  an otherwise-successful job's `business` field before this was added).
- **Model: `gemini-flash-latest`**, not a pinned dated version. Google retires
  dated model snapshots for new API keys with little notice (confirmed live during
  development: a freshly issued key got a 404 on `gemini-2.5-flash` — "no longer
  available to new users" — while the `-latest` alias worked immediately). The
  alias always resolves to Google's current recommended flash model.
- **Quota-exhaustion falls back to a second model, then surfaces a warning
  instead of failing silently.** Free-tier daily quotas (20 req/day/model on the
  standard flash tier) are tracked *per model*, so `gemini-flash-lite-latest` has
  its own separate budget — confirmed live: `gemini-flash-latest` hit its cap
  mid-testing, the lite fallback kept working. If *both* are exhausted,
  `LLMClient` raises `LLMQuotaExhaustedError` with a clear message, and
  `summarize.py`/`tasks.py` put it in `meta.warnings` on the job result — so an
  empty `business` because of quota vs. because the site genuinely had nothing
  to extract are no longer indistinguishable from the API response.
- **Graceful degradation everywhere in `tasks.py`**: a failed discovered page, a
  failed screenshot, or a failed Gemini call each fall back to an empty/partial
  value rather than failing the whole job. Only a failed *fetch of the homepage*
  fails the job outright, since there's nothing left to extract.
- **Three-tier fetch fallback**: plain `httpx` GET → local Playwright render →
  ScrapingAnt (only if `SCRAPINGANT_API_KEY` is set). Each tier only runs if the
  previous one both failed *and* looks blocked (`_looks_blocked` in `fetch.py`
  checks visible text length) — so an ordinary JS-heavy site never burns
  ScrapingAnt credits, it only kicks in when local options hit a genuine
  bot-management wall. See "ScrapingAnt fallback" below.

## Stack

Python 3.11, FastAPI, Playwright, trafilatura, selectolax, Celery + Redis,
PostgreSQL, Gemini API (`google-genai`).

## Running it

```bash
cp .env.example .env   # then fill in GEMINI_API_KEY
docker compose up --build
```

That brings up `api` (FastAPI, port 8000), `worker` (Celery), `redis`, and
`postgres`. Playwright's Chromium binary ships inside the image
(`mcr.microsoft.com/playwright/python` base) — nothing to install on the host.

## API

**Start a job:**

```bash
curl -X POST http://localhost:8000/extract \
  -H "Content-Type: application/json" \
  -d '{"url": "https://www.python.org", "include_screenshot": true}'
```

```json
{ "job_id": "0d86bae9-8333-4f3e-a0ba-cd2d7d647056", "status": "pending" }
```

**Poll for the result:**

```bash
curl http://localhost:8000/extract/0d86bae9-8333-4f3e-a0ba-cd2d7d647056
```

Actual output from a live run against `docker compose up` (trimmed for length):

```json
{
  "url": "https://www.python.org/",
  "status": "done",
  "business": {
    "industry": "Software Development & Open Source Technology",
    "products_or_services": [
      "Python programming language source code and installers",
      "Python official documentation, tutorials, and guides",
      "Community-run job board",
      "Python Package Index (PyPI) module hosting"
    ],
    "summary": "Python.org is the official home of the Python programming language, administered by the Python Software Foundation. The platform provides free open-source downloads of Python source code and installers, comprehensive technical documentation, and community resources.",
    "target_audience": "Software developers, data scientists, researchers, educators, students, and organizations building commercial or open-source applications.",
    "tone_of_voice": "Informative, technical, professional, and accessible",
    "keywords": ["Python programming language", "open source software", "Python documentation", "PyPI", "web development", "AI and machine learning"]
  },
  "visuals": {
    "logo_url": "https://www.python.org/static/img/python-logo.png",
    "hero_images": ["https://www.python.org/static/opengraph-icon-200x200.png"],
    "dominant_colors": ["#213c53", "#eaeced", "#fcfcfc", "#f9f9fa", "#93a6ad"],
    "style_description": "The website features a functional, developer-oriented design built around Python's signature visual identity, combining deep navy blue background sections with vibrant yellow callout accents and clean white content blocks."
  },
  "meta": {
    "pages_crawled": [
      "https://www.python.org/",
      "https://www.python.org/about/",
      "https://www.python.org/about/apps/",
      "https://www.python.org/about/quotes/"
    ],
    "processing_time_ms": 45765,
    "cache_hit": false,
    "warnings": []
  }
}
```

`meta.warnings` is populated when part of the pipeline degraded instead of
failing outright — most notably `"Gemini quota exhausted for both '...' and
fallback '...' -- no models with available free-tier quota left today."` when
the free tier is used up. An empty `business` with no warning means the site
genuinely had nothing extractable; an empty `business` *with* a quota warning
means try again once the daily quota resets.

Request body fields: `url` (required), `callback_url` (optional — POSTs the result
here instead of requiring polling), `include_screenshot` (default `false`),
`force_refresh` (default `false`, bypasses the 7-day domain cache).

## ScrapingAnt fallback (optional)

Sites protected by managed bot-detection (Cloudflare Bot Management and similar)
can block both the plain GET and the local Playwright render. If that happens,
`fetch_page` tries [ScrapingAnt](https://scrapingant.com) (free tier: 10k
credits/month, no card required) as a last resort before giving up:

```bash
# in .env
SCRAPINGANT_API_KEY=your_key_here
```

Leave it empty to skip this stage entirely — nothing else depends on it. It's
only ever called after both local options already failed to get real content, so
it doesn't spend credits on ordinary sites. See `app/pipeline/scrapingant.py`.

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

Covers `extract.py` (meta/OG/JSON-LD/logo/hero parsing), `discover.py`
(sitemap-vs-nav-fallback discovery), `fetch.py` (robots.txt, 4xx-vs-network-error
retry behavior), and `summarize.py` (Gemini calls mocked — no live API calls in
the test suite).

## Known limitations

- **Enterprise bot management (Cloudflare/DataDome/PerimeterX-class) is not
  guaranteed to be defeated, even with the ScrapingAnt fallback.** `rozetka.com.ua`
  was the test case: the plain GET and the local Playwright render both got
  Cloudflare's "Just a moment... / Performing security verification" managed
  challenge, and ScrapingAnt's proxy pool *did* get past it on a live retest --
  full real content, correct business summary. That's not a guarantee for every
  Cloudflare-protected site, just confirmation the fallback chain works end to end.
  The pipeline degrades gracefully either way -- if even ScrapingAnt comes back
  with a challenge page, the job still finishes as `done` with an honest partial
  result instead of hallucinated data. Going further (fingerprint-spoofing/stealth
  browsers, CAPTCHA-solving) is a deliberate infra/legal decision for whoever
  operates this service, not something built in by default here.
- **A ScrapingAnt-escalated page costs ~10-30s**, and each page discovered/fetched
  in a job pays that cost independently if the domain is protected -- a 4-page job
  against a fully Cloudflare-protected site took ~106s end to end in testing (down
  from an unbounded worst case before `scrapingant_timeout_seconds` was capped at
  30s). Pages are fetched sequentially, not in parallel; parallelizing the
  discovered-page loop in `tasks.py` would cut this further if job latency becomes
  a problem in practice.
- Detecting a "blocked" fetch isn't just a text-length check (`_looks_blocked` in
  `fetch.py`) -- Cloudflare's own interstitial text is ~260 chars, long enough to
  clear a naive threshold, so it's also matched against known challenge-page
  phrases ("just a moment", "performing security verification", etc). Sites using
  unlisted bot-management copy could still slip through undetected as "real"
  content.

- Rate limiting and robots.txt caching are per-process (see above) — fine for a
  single worker, needs a Redis-backed version before scaling out workers.
- Non-standard encodings are handled by httpx's own charset detection; genuinely
  obscure encodings on the rendered-via-Playwright path aren't specially handled
  beyond what Chromium does natively.
- The Gemini free tier has fairly low rate limits; heavy concurrent job volume
  will need paid-tier keys or client-side request throttling on `llm_client.py`.

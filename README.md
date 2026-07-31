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
- **Model: `gemini-flash-latest`**, not a pinned dated version. Google retires
  dated model snapshots for new API keys with little notice (confirmed live during
  development: a freshly issued key got a 404 on `gemini-2.5-flash` — "no longer
  available to new users" — while the `-latest` alias worked immediately). The
  alias always resolves to Google's current recommended flash model.
- **Graceful degradation everywhere in `tasks.py`**: a failed discovered page, a
  failed screenshot, or a failed Gemini call each fall back to an empty/partial
  value rather than failing the whole job. Only a failed *fetch of the homepage*
  fails the job outright, since there's nothing left to extract.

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
    "cache_hit": false
  }
}
```

Request body fields: `url` (required), `callback_url` (optional — POSTs the result
here instead of requiring polling), `include_screenshot` (default `false`),
`force_refresh` (default `false`, bypasses the 7-day domain cache).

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
  defeated.** Confirmed live against `rozetka.com.ua`: both the plain GET and the
  Playwright fallback got Cloudflare's "Just a moment... / Performing security
  verification" managed challenge instead of real content. The pipeline still
  degrades gracefully -- the job finishes as `done`, Gemini correctly reports it
  found only a bot-check page instead of hallucinating business data -- but no
  actual page content is recovered. Getting past that class of protection needs
  fingerprint-spoofing/stealth-patched browsers or a paid CAPTCHA-solving/
  residential-proxy bypass service (e.g. ScraperAPI, Bright Data), which is a
  deliberate infra/legal decision for whoever operates this service, not something
  built in by default here.

- Rate limiting and robots.txt caching are per-process (see above) — fine for a
  single worker, needs a Redis-backed version before scaling out workers.
- Non-standard encodings are handled by httpx's own charset detection; genuinely
  obscure encodings on the rendered-via-Playwright path aren't specially handled
  beyond what Chromium does natively.
- The Gemini free tier has fairly low rate limits; heavy concurrent job volume
  will need paid-tier keys or client-side request throttling on `llm_client.py`.

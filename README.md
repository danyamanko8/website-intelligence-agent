# Website Intelligence Service

[![CI](https://github.com/danyamanko8/website-intelligence-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/danyamanko8/website-intelligence-agent/actions/workflows/ci.yml)

Give it a company's website and it returns structured facts about the business:
industry, products, audience, tone of voice and keywords. It can also describe the
visual style of the site from a screenshot.

Python 3.12, FastAPI, Celery, PostgreSQL, Redis, Playwright, Gemini.

## Run it

You need Docker and a free [Gemini API key](https://aistudio.google.com/apikey).

```bash
cp .env.example .env   # put your key into GEMINI_API_KEY
docker compose up --build
```

The API is at http://localhost:8000, its interactive docs are at
http://localhost:8000/docs. If port 8000 is taken, start it with `API_PORT=8001`.

Try it from the command line:

```bash
python3 scripts/demo.py https://www.python.org --screenshot
```

Without a Gemini key the service still reads the site, and the result says in
`meta.warnings` why there is no summary.

## API

Start a job:

```bash
curl -X POST http://localhost:8000/extract \
  -H "Content-Type: application/json" \
  -d '{"url": "https://www.python.org", "include_screenshot": true}'
```

```json
{ "job_id": "0d86bae9-8333-4f3e-a0ba-cd2d7d647056", "status": "pending" }
```

| Field | Default | Meaning |
|---|---|---|
| `url` | required | the page to start from |
| `include_screenshot` | `false` | also return the main colours and a description of the style |
| `callback_url` | none | where to POST the result when the job ends (one attempt) |
| `force_refresh` | `false` | ignore the cached result |

Ask for the result with `GET /extract/{job_id}` until `status` is `done` or `failed`:

<details>
<summary>A real result for python.org (texts shortened)</summary>

```json
{
  "url": "https://www.python.org/",
  "status": "done",
  "business": {
    "industry": "Software & Open Source Technology",
    "products_or_services": [
      "Python programming language installers and source code",
      "Official Python documentation, tutorials, and guides",
      "Community job board",
      "Python Package Index (PyPI) hosting and ecosystem",
      "Conferences, workshops, and community events"
    ],
    "summary": "Python.org is the official website for the Python programming language, administered by the non-profit Python Software Foundation.",
    "target_audience": "Software developers, engineers, data scientists, students, educators, and organizations building software solutions",
    "tone_of_voice": "Technical, informative, and community-oriented",
    "keywords": [
      "Python",
      "Python programming language",
      "Python Software Foundation",
      "Python downloads",
      "Python documentation"
    ],
    "content_unavailable": false,
    "content_unavailable_reason": null
  },
  "visuals": {
    "logo_url": "https://www.python.org/static/img/python-logo.png",
    "hero_images": [
      "https://www.python.org/static/opengraph-icon-200x200.png"
    ],
    "dominant_colors": [
      "#fbfbfb",
      "#e9eae8",
      "#2f5e85",
      "#24445f",
      "#d3cdb0"
    ],
    "style_description": "The website presents a utilitarian and established developer-portal aesthetic centered around Python's signature palette of navy blue, slate blue, and warm golden yellow against clean white and light gray backgrounds."
  },
  "meta": {
    "pages_crawled": [
      "https://www.python.org/",
      "https://www.python.org/about/",
      "https://www.python.org/about/apps/",
      "https://www.python.org/about/quotes/"
    ],
    "processing_time_ms": 82428,
    "cache_hit": false,
    "warnings": []
  },
  "error": null
}
```

</details>

`postman/` has the same requests as a Postman collection.

## How it works

```
POST /extract ──> Postgres (job) ──> Redis (queue) ──> Celery worker
                                                        │
   1. fetch the homepage     plain GET, Chromium only if the page is almost empty
   2. find up to 3 pages     about, contact, products, services (sitemap or menu links)
   3. extract                title, meta tags, JSON-LD, main text, logo, images
   4. ask Gemini             an answer that must fit a Pydantic schema
   5. style (optional)       screenshot ──> main colours + Gemini vision
                                                        │
GET /extract/{id} <── Postgres (result) <───────────────┘
```

Why it is built this way:

- **A job always ends.** An unexpected error marks the job `failed`, a time limit stops
  a job that hangs, and a job whose worker was killed is reported as failed.
- **A partial result is better than none.** Only an unreadable homepage fails the job.
  Any other problem, such as a used up Gemini quota, goes to `meta.warnings`, and a
  result with warnings is not cached.
- **The service opens URLs from strangers, so it connects only to public addresses.**
  The check runs when the socket is opened, so it also covers redirects, sitemaps,
  callbacks and DNS names that change their answer (`app/http_client.py`).
- **Text from a website is data.** It goes to the model apart from the instructions, has
  a size limit, and the answer is accepted only if it fits the schema.
- **It is a polite bot.** It names itself in the user agent, follows `robots.txt` on
  every host it is redirected to, and waits a second between requests to one domain. If
  a site refuses the request or shows a bot check, the job fails with that reason; the
  service does not try to get around it.
- **The browser is the second choice.** Most sites answer a plain GET, which is much
  faster and lighter than Chromium.
- **Gemini is in one file.** To change the provider, change `app/llm_client.py`.
  A second model takes over when the first one is out of quota or overloaded.

## Tests

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
playwright install chromium
ruff check . && pytest
```

The tests need no network, database, Redis or API key. `tests/test_browser.py` drives a
real Chromium against a local server. CI also starts the whole stack with Docker Compose
and runs a job through it (`scripts/smoke_test.py`).

`requirements*.txt` are locked. To change a dependency, edit the `.in` file and run:

```bash
uv pip compile requirements.in -o requirements.txt --python-version 3.12 --universal
uv pip compile requirements-dev.in -o requirements-dev.txt --python-version 3.12 --universal
```

## Limits

- There is no authentication, so Docker Compose publishes the API on localhost only. Put
  it behind something that checks access before opening it to a network.
- Chromium follows redirects by itself. An answer from a private address is thrown away,
  but the request was made by then. In production also block private networks for the
  worker at the network level.
- The pause between requests and the `robots.txt` cache live in one worker process. Many
  workers on one domain would need to share them through Redis.
- The free Gemini quota is small. A job takes one call, or two with a screenshot.

## License

[MIT](LICENSE)

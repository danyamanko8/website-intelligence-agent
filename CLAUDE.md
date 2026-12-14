# CLAUDE.md

Guidance for Claude Code in this repository. `README.md` explains what the service does
and why; this file is for changing the code.

## Commands

```bash
docker compose up --build                  # api on :8000, worker, redis, postgres
python3 scripts/smoke_test.py              # checks a running stack, needs no Gemini key

source .venv/bin/activate                  # Python 3.12
pip install -r requirements-dev.txt && playwright install chromium
pytest                                     # all tests, no Docker or network needed
pytest tests/test_fetch.py -k robots       # some of them
ruff check . && ruff format .
```

Dependencies: edit `requirements.in` / `requirements-dev.in` and recompile the locked
`.txt` files with `uv pip compile` (commands in the README). The `playwright` version and
the image tag in `Dockerfile` must be the same.

## Where things are

`app/main.py` saves a job and queues it. `app/tasks.py::run_extraction` does the work in
the Celery worker, so start reading there.

- `app/http_client.py` is the only way to request an outside URL. It connects to public
  addresses only. Never call `httpx` directly for a URL that came from a user or a page.
- `app/pipeline/fetch.py`: one page. Plain GET first, `browser.py` for pages with almost
  no text. Redirects are followed by hand so that `robots.txt` is checked on each host.
- `app/pipeline/discover.py`: picks extra pages by whole words of the path or link text.
- `app/pipeline/extract.py`: one page of HTML to `PageExtract`. The logo is searched in the
  header and nav only; elsewhere it is usually a customer's logo.
- `app/pipeline/summarize.py`: prompts and size limits. Instructions and website text are
  separate arguments, keep them so.
- `app/llm_client.py`: the only place that knows about Gemini.
- `app/storage.py`: jobs in Postgres, cached results in Redis.

## Rules that are easy to break

- A job must end as `done` or `failed`. Anything optional that fails adds a line to
  `meta.warnings`; a result with warnings is not cached.
- `FetchError` and `LLMError` messages are shown to API clients, so no secrets in them.
- The models in `summarize.py` that Gemini fills have no defaults, so that it cannot leave
  a field out.
- Retry only what can succeed the next time: network errors and 5xx.
- The service respects refusals (401, 403, 429, bot checks). Do not add ways around them.

import logging
from datetime import datetime, timezone
from functools import lru_cache
from urllib.parse import urlparse

import redis
from sqlalchemy import Column, DateTime, MetaData, String, Table, Text, create_engine, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.config import get_settings
from app.models import ExtractResult, JobStatus

logger = logging.getLogger(__name__)

metadata = MetaData()

jobs_table = Table(
    "jobs",
    metadata,
    Column("job_id", String, primary_key=True),
    Column("url", Text, nullable=False),
    Column("status", String, nullable=False),
    Column("result_json", Text, nullable=True),
    Column("error", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)


@lru_cache
def get_engine():
    return create_engine(get_settings().database_url, pool_pre_ping=True)


@lru_cache
def get_redis() -> redis.Redis:
    return redis.Redis.from_url(get_settings().redis_url, decode_responses=True)


def init_db() -> None:
    metadata.create_all(get_engine())


def create_job(job_id: str, url: str) -> None:
    now = datetime.now(timezone.utc)
    engine = get_engine()
    with engine.begin() as conn:
        stmt = pg_insert(jobs_table).values(
            job_id=job_id,
            url=url,
            status=JobStatus.pending.value,
            created_at=now,
            updated_at=now,
        )
        conn.execute(stmt)


def update_job(job_id: str, status: JobStatus, result: ExtractResult | None = None, error: str | None = None) -> None:
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(
            jobs_table.update()
            .where(jobs_table.c.job_id == job_id)
            .values(
                status=status.value,
                result_json=result.model_dump_json() if result else None,
                error=error,
                updated_at=datetime.now(timezone.utc),
            )
        )


def get_job(job_id: str) -> ExtractResult | None:
    engine = get_engine()
    with engine.connect() as conn:
        row = conn.execute(
            select(jobs_table).where(jobs_table.c.job_id == job_id)
        ).mappings().first()

    if row is None:
        return None
    if row["result_json"]:
        return ExtractResult.model_validate_json(row["result_json"])
    return ExtractResult(url=row["url"], status=JobStatus(row["status"]), error=row["error"])


def _cache_key(url: str, include_screenshot: bool) -> str:
    """Previously keyed by bare domain, which collapsed every URL on a domain
    into one cache entry -- a request for /wiki/Dog would silently get back the
    cached result for /wiki/Cat (confirmed live), and it also ignored
    `include_screenshot` entirely, so a caller explicitly asking for a
    screenshot could get a cached result that never had one (confirmed live on
    warbyparker.com). Keyed on the full path+query now, plus the screenshot
    flag, so each is its own cache entry."""
    parsed = urlparse(url)
    netloc = parsed.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    path = parsed.path.rstrip("/") or "/"
    normalized = f"{netloc}{path}"
    if parsed.query:
        normalized += f"?{parsed.query}"
    return f"wi:cache:{normalized}:screenshot={int(include_screenshot)}"


def get_cached_result(url: str, include_screenshot: bool) -> ExtractResult | None:
    key = _cache_key(url, include_screenshot)
    raw = get_redis().get(key)
    if not raw:
        return None
    try:
        return ExtractResult.model_validate_json(raw)
    except Exception:
        logger.warning("corrupt cache entry for key %s, ignoring", key)
        return None


def set_cached_result(url: str, include_screenshot: bool, result: ExtractResult) -> None:
    settings = get_settings()
    key = _cache_key(url, include_screenshot)
    get_redis().set(key, result.model_dump_json(), ex=settings.cache_ttl_seconds)

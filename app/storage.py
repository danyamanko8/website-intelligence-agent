import logging
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from urllib.parse import urlsplit

import redis
from pydantic import ValidationError
from sqlalchemy import Column, DateTime, Engine, MetaData, String, Table, Text, create_engine, insert, select, update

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
def get_engine() -> Engine:
    return create_engine(get_settings().database_url, pool_pre_ping=True)


@lru_cache
def get_redis() -> redis.Redis:
    return redis.Redis.from_url(get_settings().redis_url, decode_responses=True)


def init_db() -> None:
    metadata.create_all(get_engine())


def create_job(job_id: str, url: str) -> None:
    now = datetime.now(UTC)
    with get_engine().begin() as conn:
        conn.execute(
            insert(jobs_table).values(
                job_id=job_id, url=url, status=JobStatus.pending.value, created_at=now, updated_at=now
            )
        )


def update_job(job_id: str, status: JobStatus, result: ExtractResult | None = None, error: str | None = None) -> None:
    with get_engine().begin() as conn:
        conn.execute(
            update(jobs_table)
            .where(jobs_table.c.job_id == job_id)
            .values(
                status=status.value,
                result_json=result.model_dump_json() if result else None,
                error=error,
                updated_at=datetime.now(UTC),
            )
        )


def get_job(job_id: str) -> ExtractResult | None:
    with get_engine().connect() as conn:
        row = conn.execute(select(jobs_table).where(jobs_table.c.job_id == job_id)).mappings().first()

    if row is None:
        return None
    if row["result_json"]:
        return ExtractResult.model_validate_json(row["result_json"])
    if row["status"] == JobStatus.processing and _is_stale(row["updated_at"]):
        return ExtractResult(url=row["url"], status=JobStatus.failed, error="the worker stopped during the job")
    return ExtractResult(url=row["url"], status=JobStatus(row["status"]), error=row["error"])


def _is_stale(updated_at: datetime) -> bool:
    """A worker that was killed could not record the failure. Past the hard limit
    no worker can still be on the job."""
    if updated_at.tzinfo is None:  # SQLite, used in the tests, drops the zone
        updated_at = updated_at.replace(tzinfo=UTC)
    return datetime.now(UTC) - updated_at > timedelta(seconds=get_settings().job_hard_timeout_seconds)


def _cache_key(url: str, include_screenshot: bool) -> str:
    parts = urlsplit(url)
    path = parts.path.rstrip("/") or "/"
    query = f"?{parts.query}" if parts.query else ""
    return f"wi:cache:{parts.netloc.lower().removeprefix('www.')}{path}{query}:screenshot={int(include_screenshot)}"


# The cache only saves work, so a problem with it must not fail a job.


def get_cached_result(url: str, include_screenshot: bool) -> ExtractResult | None:
    try:
        raw = get_redis().get(_cache_key(url, include_screenshot))
        return ExtractResult.model_validate_json(raw) if raw else None
    except (redis.RedisError, ValidationError) as exc:
        logger.warning("could not read the cache for %s: %s", url, exc)
        return None


def set_cached_result(url: str, include_screenshot: bool, result: ExtractResult) -> None:
    try:
        get_redis().set(
            _cache_key(url, include_screenshot), result.model_dump_json(), ex=get_settings().cache_ttl_seconds
        )
    except redis.RedisError as exc:
        logger.warning("could not write the cache for %s: %s", url, exc)

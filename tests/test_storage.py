from datetime import UTC, datetime, timedelta

import pytest
import redis
from sqlalchemy import update

from app import storage
from app.models import Business, ExtractResult, JobStatus

URL = "https://acme.example.com/"
RESULT = ExtractResult(url=URL, status=JobStatus.done, business=Business(industry="Software"))


def test_job_from_creation_to_result(database):
    storage.create_job("1", URL)
    assert storage.get_job("1") == ExtractResult(url=URL, status=JobStatus.pending)

    storage.update_job("1", JobStatus.done, result=RESULT)
    assert storage.get_job("1") == RESULT
    assert storage.get_job("2") is None


@pytest.mark.parametrize(("age_seconds", "status"), [(60, JobStatus.processing), (3600, JobStatus.failed)])
def test_job_of_a_killed_worker_is_reported_as_failed(database, age_seconds, status):
    storage.create_job("1", URL)
    storage.update_job("1", JobStatus.processing)
    with database.begin() as conn:
        conn.execute(update(storage.jobs_table).values(updated_at=datetime.now(UTC) - timedelta(seconds=age_seconds)))

    assert storage.get_job("1").status == status


def test_cached_result_is_found_by_the_same_page(redis_server):
    storage.set_cached_result("https://www.acme.example.com/en/", False, RESULT)

    assert storage.get_cached_result("https://acme.example.com/en", False) == RESULT


@pytest.mark.parametrize(
    ("url", "include_screenshot"),
    [
        ("https://acme.example.com/de", False),
        ("https://acme.example.com/en?x=1", False),
        ("https://acme.example.com/en", True),
    ],
)
def test_other_requests_have_their_own_cache(redis_server, url, include_screenshot):
    storage.set_cached_result("https://acme.example.com/en", False, RESULT)

    assert storage.get_cached_result(url, include_screenshot) is None


def test_cache_expires(redis_server, settings):
    storage.set_cached_result(URL, False, RESULT)

    (key,) = redis_server.keys()
    assert 0 < redis_server.ttl(key) <= settings.cache_ttl_seconds


def test_broken_cache_entry_is_ignored(redis_server):
    storage.set_cached_result(URL, False, RESULT)
    redis_server.set(redis_server.keys()[0], "{")

    assert storage.get_cached_result(URL, False) is None


def test_redis_errors_do_not_reach_the_job(monkeypatch):
    class Down:
        def get(self, *args):
            raise redis.ConnectionError("down")

        def set(self, *args, **kwargs):
            raise redis.ConnectionError("down")

    monkeypatch.setattr(storage, "get_redis", Down)

    storage.set_cached_result(URL, False, RESULT)
    assert storage.get_cached_result(URL, False) is None


def test_driver_for_the_database_url_is_installed():
    assert storage.get_engine.__wrapped__().dialect.name == "postgresql"

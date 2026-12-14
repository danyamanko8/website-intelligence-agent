import uuid

import pytest
from fastapi.testclient import TestClient
from kombu.exceptions import OperationalError

from app import main, storage
from app.http_client import UnsafeUrlError
from app.models import JobStatus

URL = "https://acme.example.com/"


@pytest.fixture
def queued(monkeypatch):
    calls = []
    monkeypatch.setattr(main.run_extraction, "delay", lambda *args: calls.append(args))
    return calls


@pytest.fixture
def api(monkeypatch, database, queued):
    def only_example_com(url):
        if "example.com" not in url:
            raise UnsafeUrlError(f"{url} is not a public address")

    monkeypatch.setattr(main, "ensure_public_url", only_example_com)
    with TestClient(main.app) as client:
        yield client


def test_job_is_created_and_queued(api, queued):
    response = api.post("/extract", json={"url": URL, "callback_url": f"{URL}hook", "include_screenshot": True})

    assert response.status_code == 202
    job_id = response.json()["job_id"]
    assert queued == [(job_id, URL, f"{URL}hook", True, False)]
    assert api.get(f"/extract/{job_id}").json()["status"] == "pending"


@pytest.mark.parametrize("field", ["url", "callback_url"])
def test_private_addresses_are_rejected(api, queued, field):
    response = api.post("/extract", json={"url": URL, field: "http://169.254.169.254/"})

    assert response.status_code == 422
    assert "not a public address" in response.json()["detail"]
    assert queued == []


def test_not_a_url(api):
    assert api.post("/extract", json={"url": "acme"}).status_code == 422


def test_queue_is_down(api, monkeypatch):
    def fail(*args):
        raise OperationalError("redis is down")

    monkeypatch.setattr(main.run_extraction, "delay", fail)

    assert api.post("/extract", json={"url": URL}).status_code == 503
    with storage.get_engine().connect() as conn:
        assert conn.execute(storage.jobs_table.select()).mappings().one()["status"] == JobStatus.failed


def test_unknown_job(api):
    assert api.get(f"/extract/{uuid.uuid4()}").status_code == 404
    assert api.get("/extract/nonsense").status_code == 422


def test_health(api):
    assert api.get("/health").json() == {"status": "ok"}

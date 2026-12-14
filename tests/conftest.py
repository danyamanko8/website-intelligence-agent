import fakeredis
import pytest
from sqlalchemy import create_engine

from app import config, llm_client, storage
from app.pipeline import fetch, ratelimit, robots


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    """Known settings, whatever the developer has in .env."""
    settings = config.Settings(_env_file=None, gemini_api_key="test-key")
    for module in ("app.config", "app.http_client", "app.llm_client", "app.storage"):
        monkeypatch.setattr(f"{module}.get_settings", lambda: settings)
    for module in ("browser", "discover", "robots"):
        monkeypatch.setattr(f"app.pipeline.{module}.get_settings", lambda: settings)
    llm_client.get_llm_client.cache_clear()
    return settings


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(ratelimit, "MIN_INTERVAL_SECONDS", 0)
    monkeypatch.setattr(fetch._http_get.retry, "sleep", lambda seconds: None)
    monkeypatch.setattr(llm_client.LLMClient._call.retry, "sleep", lambda seconds: None)
    robots._CACHE.clear()


@pytest.fixture
def database(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/jobs.db")
    monkeypatch.setattr(storage, "get_engine", lambda: engine)
    storage.init_db()
    return engine


@pytest.fixture
def redis_server(monkeypatch):
    client = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(storage, "get_redis", lambda: client)
    return client

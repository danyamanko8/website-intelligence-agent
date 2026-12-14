import base64
import json
from types import SimpleNamespace

import httpx
import pytest
import respx
from google.genai import errors
from pydantic import BaseModel
from tenacity import stop_after_delay

from app.llm_client import LLMClient, LLMError


class Answer(BaseModel):
    name: str


@pytest.fixture
def gemini():
    """An LLMClient whose Gemini answers with the given texts or errors in turn."""

    def build(*results):
        client = LLMClient()
        models = []
        results = iter(results)

        def generate_content(model, contents, config):
            models.append(model)
            result = next(results)
            if isinstance(result, Exception):
                raise result
            return SimpleNamespace(text=result)

        client._client = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
        return client, models

    return build


def client_error(code):
    return errors.ClientError(code, {"error": {"message": "no", "status": "X"}})


def server_error():
    return errors.ServerError(503, {"error": {"message": "busy", "status": "X"}})


def test_answer_is_parsed(gemini):
    client, models = gemini('{"name": "Acme"}')

    assert client.generate_structured("rules", "text", Answer) == Answer(name="Acme")
    assert models == ["gemini-flash-latest"]


@pytest.mark.parametrize("error", [server_error(), httpx.ReadError("dropped")])
def test_transient_errors_are_retried(gemini, error):
    client, models = gemini(error, error, '{"name": "Acme"}')

    assert client.generate_structured("rules", "text", Answer).name == "Acme"
    assert len(models) == 3


def test_second_model_is_used_when_the_first_is_overloaded(gemini):
    client, models = gemini(*[server_error()] * 3, '{"name": "Acme"}')

    assert client.generate_structured("rules", "text", Answer).name == "Acme"
    assert models == ["gemini-flash-latest"] * 3 + ["gemini-flash-lite-latest"]


def test_slow_failure_is_not_repeated(gemini, monkeypatch):
    monkeypatch.setattr("app.llm_client.LLMClient._call.retry.stop", stop_after_delay(0))
    client, models = gemini(server_error(), '{"name": "Acme"}')

    client.generate_structured("rules", "text", Answer)

    assert models == ["gemini-flash-latest", "gemini-flash-lite-latest"]


def test_both_models_are_overloaded(gemini):
    client, models = gemini(*[server_error()] * 6)

    with pytest.raises(LLMError, match="gemini-flash-latest: 503, gemini-flash-lite-latest: 503"):
        client.generate_structured("rules", "text", Answer)
    assert len(models) == 6


def test_bad_request_is_not_retried(gemini):
    client, models = gemini(client_error(400))

    with pytest.raises(LLMError, match="400"):
        client.generate_structured("rules", "text", Answer)
    assert len(models) == 1


@pytest.mark.parametrize("text", ['{"other": 1}', "not json", "", None])
def test_unusable_answer_is_not_retried(gemini, text):
    client, models = gemini(text)

    with pytest.raises(LLMError):
        client.generate_structured("rules", "text", Answer)
    assert len(models) == 1


def test_second_model_is_used_when_the_quota_is_used_up(gemini):
    client, models = gemini(client_error(429), '{"name": "Acme"}')

    assert client.generate_structured("rules", "text", Answer, image_png=b"png").name == "Acme"
    assert models == ["gemini-flash-latest", "gemini-flash-lite-latest"]


def test_both_quotas_used_up(gemini):
    client, _ = gemini(client_error(429), client_error(429))

    with pytest.raises(LLMError, match="gemini-flash-lite-latest: quota used up"):
        client.generate_structured("rules", "text", Answer)


@respx.mock
def test_request_that_gemini_receives():
    route = respx.post(
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-flash-latest:generateContent"
    ).mock(
        return_value=httpx.Response(
            200, json={"candidates": [{"content": {"role": "model", "parts": [{"text": '{"name": "Acme"}'}]}}]}
        )
    )

    answer = LLMClient().generate_structured("rules", "website text", Answer, image_png=b"png")

    body = json.loads(route.calls[0].request.content)
    assert answer == Answer(name="Acme")
    assert body["systemInstruction"]["parts"][0]["text"] == "rules"
    assert body["contents"][0]["parts"][0]["text"] == "website text"
    assert body["contents"][0]["parts"][1]["inlineData"]["data"] == base64.b64encode(b"png").decode()
    assert body["generationConfig"]["responseMimeType"] == "application/json"

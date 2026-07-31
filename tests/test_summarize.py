from unittest.mock import MagicMock

from app.models import Business
from app.pipeline import summarize
from app.pipeline.extract import PageExtract


def test_summarize_business_calls_llm_and_returns_business(monkeypatch):
    fake_llm_response = summarize._BusinessLLMResponse(
        industry="Software",
        products_or_services=["Widgets"],
        summary="Acme builds widgets.",
        target_audience="SMBs",
        tone_of_voice="Professional",
        keywords=["widgets"],
    )
    fake_client = MagicMock()
    fake_client.generate_structured.return_value = fake_llm_response
    monkeypatch.setattr(summarize, "get_llm_client", lambda: fake_client)

    pages = [PageExtract(url="https://acme.example.com", title="Acme", main_text="Acme sells widgets")]
    result = summarize.summarize_business(pages)

    assert result == Business(**fake_llm_response.model_dump())
    fake_client.generate_structured.assert_called_once()
    args, kwargs = fake_client.generate_structured.call_args
    assert args[1] is summarize._BusinessLLMResponse


def test_summarize_business_degrades_gracefully_on_llm_error(monkeypatch):
    fake_client = MagicMock()
    fake_client.generate_structured.side_effect = RuntimeError("quota exceeded")
    monkeypatch.setattr(summarize, "get_llm_client", lambda: fake_client)

    pages = [PageExtract(url="https://acme.example.com", main_text="text")]
    result = summarize.summarize_business(pages)

    assert result == Business()


def test_describe_style_returns_description(monkeypatch):
    fake_client = MagicMock()
    fake_client.generate_structured.return_value = summarize._StyleDescription(
        style_description="Minimalist and corporate."
    )
    monkeypatch.setattr(summarize, "get_llm_client", lambda: fake_client)

    result = summarize.describe_style(b"fake-png-bytes")

    assert result == "Minimalist and corporate."


def test_describe_style_returns_none_on_error(monkeypatch):
    fake_client = MagicMock()
    fake_client.generate_structured.side_effect = RuntimeError("boom")
    monkeypatch.setattr(summarize, "get_llm_client", lambda: fake_client)

    assert summarize.describe_style(b"fake-png-bytes") is None

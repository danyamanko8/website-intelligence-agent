from unittest.mock import MagicMock

from app.llm_client import LLMQuotaExhaustedError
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
        content_unavailable=False,
        content_unavailable_reason="",
    )
    fake_client = MagicMock()
    fake_client.generate_structured.return_value = fake_llm_response
    monkeypatch.setattr(summarize, "get_llm_client", lambda: fake_client)

    pages = [PageExtract(url="https://acme.example.com", title="Acme", main_text="Acme sells widgets")]
    business, warning = summarize.summarize_business(pages)

    expected = Business(**{**fake_llm_response.model_dump(), "content_unavailable_reason": None})
    assert business == expected
    assert warning is None
    fake_client.generate_structured.assert_called_once()
    args, kwargs = fake_client.generate_structured.call_args
    assert args[1] is summarize._BusinessLLMResponse


def test_summarize_business_degrades_gracefully_on_llm_error(monkeypatch):
    fake_client = MagicMock()
    fake_client.generate_structured.side_effect = RuntimeError("boom")
    monkeypatch.setattr(summarize, "get_llm_client", lambda: fake_client)

    pages = [PageExtract(url="https://acme.example.com", main_text="text")]
    business, warning = summarize.summarize_business(pages)

    assert business == Business()
    assert "boom" in warning


def test_summarize_business_surfaces_quota_exhaustion(monkeypatch):
    fake_client = MagicMock()
    fake_client.generate_structured.side_effect = LLMQuotaExhaustedError(
        "Gemini quota exhausted for both 'a' and fallback 'b' -- no models with available free-tier quota left today."
    )
    monkeypatch.setattr(summarize, "get_llm_client", lambda: fake_client)

    pages = [PageExtract(url="https://acme.example.com", main_text="text")]
    business, warning = summarize.summarize_business(pages)

    assert business == Business()
    assert "quota exhausted" in warning.lower()


def test_describe_style_returns_description(monkeypatch):
    fake_client = MagicMock()
    fake_client.generate_structured.return_value = summarize._StyleDescription(
        style_description="Minimalist and corporate."
    )
    monkeypatch.setattr(summarize, "get_llm_client", lambda: fake_client)

    description, warning = summarize.describe_style(b"fake-png-bytes")

    assert description == "Minimalist and corporate."
    assert warning is None


def test_describe_style_returns_none_on_error(monkeypatch):
    fake_client = MagicMock()
    fake_client.generate_structured.side_effect = RuntimeError("boom")
    monkeypatch.setattr(summarize, "get_llm_client", lambda: fake_client)

    description, warning = summarize.describe_style(b"fake-png-bytes")

    assert description is None
    assert "boom" in warning

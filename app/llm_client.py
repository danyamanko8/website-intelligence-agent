import logging
from typing import Type, TypeVar

from google import genai
from google.genai import types
from pydantic import BaseModel
from tenacity import retry, stop_after_attempt, wait_exponential

from app.config import get_settings

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)


class LLMClient:
    """Thin wrapper around the Gemini API (text + vision). Kept as the single
    integration point so a provider swap (e.g. a self-hosted Qwen2.5-VL later)
    means reimplementing this class, not touching pipeline logic."""

    def __init__(self) -> None:
        settings = get_settings()
        self._client = genai.Client(api_key=settings.gemini_api_key)
        self._text_model = settings.gemini_text_model
        self._vision_model = settings.gemini_vision_model

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=8),
        reraise=True,
    )
    def generate_structured(
        self,
        prompt: str,
        response_schema: Type[T],
        image_bytes: bytes | None = None,
    ) -> T:
        # A single dropped connection used to lose the whole summarization step
        # (caller catches broadly and returns an empty result) -- confirmed live
        # against a slow/flaky upstream ("RemoteDisconnected" mid-request) with no
        # retry at all. Transient network errors are retried here; a bad response
        # schema or a real API error still raises immediately.
        contents: list = [prompt]
        model = self._text_model
        if image_bytes is not None:
            contents.append(types.Part.from_bytes(data=image_bytes, mime_type="image/png"))
            model = self._vision_model

        response = self._client.models.generate_content(
            model=model,
            contents=contents,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=response_schema,
            ),
        )
        return response_schema.model_validate_json(response.text)


_client: LLMClient | None = None


def get_llm_client() -> LLMClient:
    global _client
    if _client is None:
        _client = LLMClient()
    return _client

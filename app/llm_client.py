import logging
from typing import Type, TypeVar

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from app.config import get_settings

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)


class LLMQuotaExhaustedError(Exception):
    """Raised when both the primary and fallback model are out of free-tier
    quota -- distinct from other failures so callers can surface a clear,
    human-readable warning instead of silently returning an empty result."""


def _is_quota_exhausted(exc: BaseException) -> bool:
    return isinstance(exc, genai_errors.ClientError) and exc.code == 429


def _is_retryable(exc: BaseException) -> bool:
    # A 429 means retrying the same model is pointless within a job's timeframe
    # (the free tier's daily quota resets in hours, not seconds) -- let it
    # through immediately so the caller can fall back to a different model
    # instead of burning 3 backed-off attempts on a call that can't succeed.
    return not _is_quota_exhausted(exc)


class LLMClient:
    """Thin wrapper around the Gemini API (text + vision). Kept as the single
    integration point so a provider swap (e.g. a self-hosted Qwen2.5-VL later)
    means reimplementing this class, not touching pipeline logic."""

    def __init__(self) -> None:
        settings = get_settings()
        self._client = genai.Client(api_key=settings.gemini_api_key)
        self._text_model = settings.gemini_text_model
        self._text_fallback_model = settings.gemini_text_fallback_model
        self._vision_model = settings.gemini_vision_model
        self._vision_fallback_model = settings.gemini_vision_fallback_model

    def generate_structured(
        self,
        prompt: str,
        response_schema: Type[T],
        image_bytes: bytes | None = None,
    ) -> T:
        is_vision = image_bytes is not None
        primary = self._vision_model if is_vision else self._text_model
        fallback = self._vision_fallback_model if is_vision else self._text_fallback_model

        try:
            return self._call(primary, prompt, response_schema, image_bytes)
        except genai_errors.ClientError as exc:
            if not _is_quota_exhausted(exc):
                raise
            if not fallback or fallback == primary:
                raise LLMQuotaExhaustedError(f"Gemini model '{primary}' has exhausted its free-tier quota for today.") from exc

            # Free-tier daily quotas are tracked per model, so a different
            # model has its own separate budget -- confirmed live: the
            # primary model hit its 20-req/day cap mid-testing while a
            # lighter fallback model kept working.
            logger.warning("Gemini quota exhausted for %s, falling back to %s", primary, fallback)
            try:
                return self._call(fallback, prompt, response_schema, image_bytes)
            except genai_errors.ClientError as fallback_exc:
                if _is_quota_exhausted(fallback_exc):
                    raise LLMQuotaExhaustedError(
                        f"Gemini quota exhausted for both '{primary}' and fallback '{fallback}' -- "
                        "no models with available free-tier quota left today."
                    ) from fallback_exc
                raise

    @retry(
        retry=retry_if_exception(_is_retryable),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=8),
        reraise=True,
    )
    def _call(
        self,
        model: str,
        prompt: str,
        response_schema: Type[T],
        image_bytes: bytes | None,
    ) -> T:
        # A single dropped connection used to lose the whole summarization step
        # (caller catches broadly and returns an empty result) -- confirmed live
        # against a slow/flaky upstream ("RemoteDisconnected" mid-request) with no
        # retry at all. Transient network errors are retried here; a bad response
        # schema or quota error still raises immediately (see _is_retryable).
        contents: list = [prompt]
        if image_bytes is not None:
            contents.append(types.Part.from_bytes(data=image_bytes, mime_type="image/png"))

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

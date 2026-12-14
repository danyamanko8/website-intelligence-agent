import logging
from functools import lru_cache

import httpx
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel, ValidationError
from tenacity import retry, retry_if_exception, stop_after_attempt, stop_after_delay, wait_exponential

from app.config import get_settings

logger = logging.getLogger(__name__)

MAX_RETRY_SECONDS = 20


class LLMError(Exception):
    """The model gave no usable answer. The message is shown to the API client."""


def _is_quota_exhausted(exc: BaseException) -> bool:
    return isinstance(exc, genai_errors.ClientError) and exc.code == 429


def _is_transient(exc: BaseException) -> bool:
    """Only failures that another attempt can fix. A bad key, a bad request, a used
    up quota or an answer that breaks the schema would fail the same way again."""
    return isinstance(exc, genai_errors.ServerError | httpx.TransportError)


class LLMClient:
    """The only place that knows about Gemini, so changing the provider means
    changing this class and nothing in the pipeline."""

    def __init__(self) -> None:
        settings = get_settings()
        if not settings.gemini_api_key:
            raise LLMError("GEMINI_API_KEY is not set")
        self._client = genai.Client(
            api_key=settings.gemini_api_key,
            http_options=types.HttpOptions(
                api_version="v1beta",  # the "-latest" model names exist only there
                timeout=settings.gemini_timeout_seconds * 1000,
                httpx_client=httpx.Client(),
            ),
        )
        self._text_models = (settings.gemini_text_model, settings.gemini_text_fallback_model)
        self._vision_models = (settings.gemini_vision_model, settings.gemini_vision_fallback_model)

    def generate_structured[T: BaseModel](
        self, instructions: str, content: str, response_schema: type[T], image_png: bytes | None = None
    ) -> T:
        contents: list = [content]
        if image_png is not None:
            contents.append(types.Part.from_bytes(data=image_png, mime_type="image/png"))
        config = types.GenerateContentConfig(
            system_instruction=instructions,
            response_mime_type="application/json",
            response_schema=response_schema,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )

        text = self._generate(self._text_models if image_png is None else self._vision_models, contents, config)
        if not text:
            raise LLMError("Gemini returned an empty answer")
        try:
            return response_schema.model_validate_json(text)
        except ValidationError as exc:
            raise LLMError("Gemini's answer does not match the schema") from exc

    def _generate(self, models: tuple[str, str], contents: list, config: types.GenerateContentConfig) -> str | None:
        """Another model has its own quota and its own load, so it may answer when
        the first one does not."""
        tried = [model for model in dict.fromkeys(models) if model]
        reasons = []
        for model in tried:
            try:
                return self._call(model, contents, config)
            except (genai_errors.APIError, httpx.HTTPError) as exc:
                logger.warning("Gemini call failed for %s: %s", model, exc)
                reason = "quota used up" if _is_quota_exhausted(exc) else str(getattr(exc, "code", type(exc).__name__))
                reasons.append(f"{model}: {reason}")
                if not (_is_quota_exhausted(exc) or _is_transient(exc)):
                    break
        raise LLMError(f"Gemini call failed ({', '.join(reasons)})")

    # A dropped connection is worth repeating at once. A call that has already run
    # into the timeout is not, the job has a time limit too.
    @retry(
        retry=retry_if_exception(_is_transient),
        stop=stop_after_attempt(3) | stop_after_delay(MAX_RETRY_SECONDS),
        wait=wait_exponential(multiplier=1, min=1, max=8),
        reraise=True,
    )
    def _call(self, model: str, contents: list, config: types.GenerateContentConfig) -> str | None:
        return self._client.models.generate_content(model=model, contents=contents, config=config).text


@lru_cache
def get_llm_client() -> LLMClient:
    return LLMClient()

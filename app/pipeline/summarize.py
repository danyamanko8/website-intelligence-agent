import logging

from pydantic import BaseModel

from app.llm_client import LLMQuotaExhaustedError, get_llm_client
from app.models import Business
from app.pipeline.extract import PageExtract

logger = logging.getLogger(__name__)

MAX_TEXT_CHARS_PER_PAGE = 6000

SUMMARY_PROMPT = """You are analyzing a company website to produce structured business \
intelligence for a B2B digital-marketing platform. Base your answer strictly on the \
provided content -- do not invent facts. If something can't be determined, use an \
empty string, an empty list, or "unknown" as appropriate.

Return JSON only, matching the schema. Fields:
- industry: the company's industry/sector
- products_or_services: concrete list of what they sell/offer
- summary: 2-4 sentence plain-language summary of what the business does
- target_audience: who they appear to sell to
- tone_of_voice: how the site communicates (e.g. formal, playful, technical, luxury)
- keywords: 5-15 SEO-relevant keywords/phrases describing the business
- content_unavailable: true if the content below is NOT real content about the \
company's business -- e.g. a bot/CAPTCHA challenge page, a "site is down for \
maintenance" page, a generic error page (404/500), a login/paywall, or otherwise \
too thin or generic to say anything real about this specific company. false otherwise.
- content_unavailable_reason: if content_unavailable is true, one short phrase \
explaining why (e.g. "Cloudflare bot challenge page", "maintenance page", "404 \
error page"). Empty string otherwise.

--- WEBSITE CONTENT ---
{content}
"""

STYLE_PROMPT = """Look at this website screenshot and describe its visual style for a \
B2B marketing platform. Cover: color scheme, typography impression, layout density, and \
overall impression (e.g. minimalist, corporate, bold, playful, luxury, dated). \
2-4 sentences. Return JSON only, matching the schema."""


class _StyleDescription(BaseModel):
    style_description: str


class _BusinessLLMResponse(BaseModel):
    # Gemini's structured-output schema rejects fields with default values, so this
    # mirrors Business but with everything required -- converted to Business after.
    industry: str
    products_or_services: list[str]
    summary: str
    target_audience: str
    tone_of_voice: str
    keywords: list[str]
    content_unavailable: bool
    content_unavailable_reason: str


def _build_content_block(pages: list[PageExtract]) -> str:
    parts = []
    for page in pages:
        json_ld_snippet = ""
        if page.json_ld:
            json_ld_snippet = f"\nJSON-LD: {page.json_ld[:3]}"

        parts.append(
            f"URL: {page.url}\n"
            f"Title: {page.title or ''}\n"
            f"Meta description: {page.meta_description or ''}\n"
            f"OG title: {page.og_title or ''}\n"
            f"OG description: {page.og_description or ''}"
            f"{json_ld_snippet}\n"
            f"Main text: {page.main_text[:MAX_TEXT_CHARS_PER_PAGE]}"
        )
    return "\n\n---PAGE---\n\n".join(parts)


def summarize_business(pages: list[PageExtract]) -> tuple[Business, str | None]:
    """Returns (business, warning). `warning` is set on any failure -- callers
    surface it in the job result instead of silently shipping an empty Business
    with no indication why (confirmed live: a quota-exhausted Gemini call used
    to look identical to "this site genuinely has no extractable content")."""
    content = _build_content_block(pages)
    prompt = SUMMARY_PROMPT.format(content=content)
    client = get_llm_client()
    try:
        llm_result = client.generate_structured(prompt, _BusinessLLMResponse)
        data = llm_result.model_dump()
        data["content_unavailable_reason"] = data["content_unavailable_reason"] or None
        return Business(**data), None
    except LLMQuotaExhaustedError as exc:
        logger.warning(str(exc))
        return Business(), str(exc)
    except Exception as exc:
        warning = f"Gemini summarization failed: {exc}"
        logger.warning(warning)
        return Business(), warning


def describe_style(screenshot_png: bytes) -> tuple[str | None, str | None]:
    """Returns (style_description, warning)."""
    client = get_llm_client()
    try:
        result = client.generate_structured(STYLE_PROMPT, _StyleDescription, image_bytes=screenshot_png)
        return result.style_description, None
    except LLMQuotaExhaustedError as exc:
        logger.warning(str(exc))
        return None, str(exc)
    except Exception as exc:
        warning = f"Gemini vision style description failed: {exc}"
        logger.warning(warning)
        return None, warning

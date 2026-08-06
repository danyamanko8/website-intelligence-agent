from enum import Enum
from typing import Optional

from pydantic import BaseModel, HttpUrl


class JobStatus(str, Enum):
    pending = "pending"
    processing = "processing"
    done = "done"
    failed = "failed"


class ExtractRequest(BaseModel):
    url: HttpUrl
    callback_url: Optional[HttpUrl] = None
    include_screenshot: bool = False
    force_refresh: bool = False


class ExtractJobResponse(BaseModel):
    job_id: str
    status: JobStatus = JobStatus.pending


class Business(BaseModel):
    industry: Optional[str] = None
    products_or_services: list[str] = []
    summary: Optional[str] = None
    target_audience: Optional[str] = None
    tone_of_voice: Optional[str] = None
    keywords: list[str] = []
    # True when the LLM determined the crawled content isn't real business
    # content at all (bot-challenge page, maintenance page, error page, paywall,
    # etc). Fetch-level bot-block detection (fetch.py's _looks_blocked) is a
    # fixed signature list and misses custom/unrecognized block pages -- this
    # is the more reliable, semantic signal, and the one tasks.py uses to skip
    # a screenshot/style analysis that would otherwise confidently describe a
    # block page's styling as if it were the site's own (confirmed live on
    # canva.com and warbyparker.com's maintenance page).
    content_unavailable: bool = False
    content_unavailable_reason: Optional[str] = None


class Visuals(BaseModel):
    logo_url: Optional[str] = None
    hero_images: list[str] = []
    dominant_colors: list[str] = []
    style_description: Optional[str] = None


class Meta(BaseModel):
    pages_crawled: list[str] = []
    processing_time_ms: int = 0
    cache_hit: bool = False
    warnings: list[str] = []


class ExtractResult(BaseModel):
    url: str
    status: JobStatus
    business: Optional[Business] = None
    visuals: Optional[Visuals] = None
    meta: Optional[Meta] = None
    error: Optional[str] = None

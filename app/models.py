from enum import StrEnum

from pydantic import BaseModel, HttpUrl


class JobStatus(StrEnum):
    pending = "pending"
    processing = "processing"
    done = "done"
    failed = "failed"


class ExtractRequest(BaseModel):
    url: HttpUrl
    callback_url: HttpUrl | None = None
    include_screenshot: bool = False
    force_refresh: bool = False


class ExtractJobResponse(BaseModel):
    job_id: str
    status: JobStatus = JobStatus.pending


class Business(BaseModel):
    industry: str | None = None
    products_or_services: list[str] = []
    summary: str | None = None
    target_audience: str | None = None
    tone_of_voice: str | None = None
    keywords: list[str] = []
    # The model's own verdict that the pages say nothing about the company: an
    # error page, a maintenance notice, a login wall.
    content_unavailable: bool = False
    content_unavailable_reason: str | None = None


class Visuals(BaseModel):
    logo_url: str | None = None
    hero_images: list[str] = []
    dominant_colors: list[str] = []
    style_description: str | None = None


class Meta(BaseModel):
    pages_crawled: list[str] = []
    processing_time_ms: int = 0
    cache_hit: bool = False
    # What went wrong in a job that still finished. A result with warnings is not cached.
    warnings: list[str] = []


class ExtractResult(BaseModel):
    url: str
    status: JobStatus
    business: Business | None = None
    visuals: Visuals | None = None
    meta: Meta | None = None
    error: str | None = None

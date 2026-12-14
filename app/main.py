import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from kombu.exceptions import OperationalError

from app.http_client import UnsafeUrlError, ensure_public_url
from app.models import ExtractJobResponse, ExtractRequest, ExtractResult, JobStatus
from app.storage import create_job, get_job, init_db, update_job
from app.tasks import run_extraction

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    init_db()
    yield


app = FastAPI(title="Website Intelligence Service", lifespan=lifespan)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/extract", status_code=202)
def create_extraction(payload: ExtractRequest) -> ExtractJobResponse:
    url = str(payload.url)
    callback_url = str(payload.callback_url) if payload.callback_url else None
    for address in filter(None, (url, callback_url)):
        try:
            ensure_public_url(address)
        except UnsafeUrlError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    job_id = str(uuid.uuid4())
    create_job(job_id, url)
    try:
        run_extraction.delay(job_id, url, callback_url, payload.include_screenshot, payload.force_refresh)
    except OperationalError as exc:
        logger.exception("could not queue job %s", job_id)
        update_job(job_id, JobStatus.failed, error="the job queue is unavailable")
        raise HTTPException(status_code=503, detail="the job queue is unavailable") from exc
    return ExtractJobResponse(job_id=job_id)


@app.get("/extract/{job_id}")
def get_extraction(job_id: uuid.UUID) -> ExtractResult:
    result = get_job(str(job_id))
    if result is None:
        raise HTTPException(status_code=404, detail="job not found")
    return result

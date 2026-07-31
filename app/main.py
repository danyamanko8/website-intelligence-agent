import logging
import uuid

from fastapi import FastAPI, HTTPException

from app.models import ExtractJobResponse, ExtractRequest, ExtractResult, JobStatus
from app.storage import create_job, get_job, init_db
from app.tasks import run_extraction

logging.basicConfig(level=logging.INFO)

app = FastAPI(title="Website Intelligence Service")


@app.on_event("startup")
def on_startup() -> None:
    init_db()


@app.post("/extract", response_model=ExtractJobResponse)
def create_extraction(payload: ExtractRequest) -> ExtractJobResponse:
    job_id = str(uuid.uuid4())
    url = str(payload.url)
    create_job(job_id, url)
    run_extraction.delay(
        job_id,
        url,
        str(payload.callback_url) if payload.callback_url else None,
        payload.include_screenshot,
        payload.force_refresh,
    )
    return ExtractJobResponse(job_id=job_id, status=JobStatus.pending)


@app.get("/extract/{job_id}", response_model=ExtractResult)
def get_extraction(job_id: str) -> ExtractResult:
    result = get_job(job_id)
    if result is None:
        raise HTTPException(status_code=404, detail="job not found")
    return result

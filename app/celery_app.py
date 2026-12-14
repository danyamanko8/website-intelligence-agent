from celery import Celery

from app.config import get_settings

settings = get_settings()

celery_app = Celery("website_intelligence", broker=settings.redis_url, include=["app.tasks"])

celery_app.conf.update(
    # Results live in Postgres.
    task_ignore_result=True,
    worker_prefetch_multiplier=1,
    # The soft limit raises inside the task, which then records the job as failed.
    task_soft_time_limit=settings.job_timeout_seconds,
    task_time_limit=settings.job_hard_timeout_seconds,
    broker_connection_retry_on_startup=True,
    # Without this an API request hangs for a long time when Redis is down.
    broker_transport_options={"socket_connect_timeout": 5},
)

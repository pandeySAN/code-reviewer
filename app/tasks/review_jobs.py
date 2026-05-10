"""
app/tasks/review_jobs.py
Celery task definitions. The webhook handler enqueues these;
they run in separate worker processes.
"""
import asyncio

from celery import Celery
from celery.utils.log import get_task_logger

from app.core.settings import get_settings
from app.models.db import SessionLocal

settings = get_settings()
log = get_task_logger(__name__)

# ── Celery App ────────────────────────────────────────────────────────────────

celery_app = Celery(
    "code_review_bot",
    broker=settings.redis_url,
    backend=settings.redis_url,
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    task_acks_late=True,                # Re-queue on worker crash
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,       # One task at a time per worker
    task_routes={
        "app.tasks.review_jobs.run_pr_review": {"queue": "review_jobs"},
    },
    task_default_queue="review_jobs",
    broker_connection_retry_on_startup=True,
)


# ── Tasks ─────────────────────────────────────────────────────────────────────


@celery_app.task(
    name="app.tasks.review_jobs.run_pr_review",
    bind=True,
    max_retries=3,
    default_retry_delay=30,
    soft_time_limit=300,     # 5 min soft limit
    time_limit=360,          # 6 min hard kill
)
def run_pr_review(
    self,
    *,
    review_id: int,
    repo_full_name: str,
    pr_number: int,
    installation_id: int,
) -> dict:
    """
    Background task that executes the full AI review pipeline for one PR.
    Automatically retried up to 3 times on failure with exponential back-off.
    """
    log.info(
        "review_task_started",
        review_id=review_id,
        repo=repo_full_name,
        pr=pr_number,
    )

    db = SessionLocal()
    try:
        # Import here to avoid circular imports at module load time
        from app.services.review_engine import run_review

        # Run the async engine inside a fresh event loop for this worker thread
        asyncio.get_event_loop().run_until_complete(
            run_review(
                db=db,
                review_id=review_id,
                repo_full_name=repo_full_name,
                pr_number=pr_number,
                installation_id=installation_id,
            )
        )
        log.info("review_task_completed", review_id=review_id)
        return {"status": "completed", "review_id": review_id}

    except Exception as exc:
        log.error("review_task_failed", review_id=review_id, error=str(exc))
        try:
            # Exponential back-off: 30s, 90s, 270s
            raise self.retry(exc=exc, countdown=30 * (3 ** self.request.retries))
        except self.MaxRetriesExceededError:
            log.error("review_task_max_retries_exceeded", review_id=review_id)
            return {"status": "failed", "review_id": review_id}
    finally:
        db.close()

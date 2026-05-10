"""
app/api/webhooks.py
Receives and validates GitHub webhook payloads.
Enqueues review jobs for pull_request events.
"""
import uuid
from datetime import datetime, timezone

import redis
from fastapi import APIRouter, BackgroundTasks, Depends, Header, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.security import verify_github_signature
from app.core.settings import get_settings
from app.models.db import AuditLog, Review, get_db

settings = get_settings()
log = get_logger(__name__)

router = APIRouter(prefix="/webhooks", tags=["webhooks"])

# Redis client for deduplication and rate limiting
_redis_client = redis.Redis.from_url(settings.redis_url, decode_responses=True)

# Events we care about and their actions
HANDLED_ACTIONS = {"opened", "synchronize", "reopened"}


def _is_duplicate(repo_id: int, head_sha: str) -> bool:
    """Return True if we've already started a review for this exact commit."""
    key = f"dedup:{repo_id}:{head_sha}"
    # SET NX (only set if not exists) with TTL
    result = _redis_client.set(key, "1", ex=settings.dedup_ttl_seconds, nx=True)
    return result is None   # None means key already existed → duplicate


def _is_rate_limited(repo_id: int) -> bool:
    """Sliding-window rate limit: max N reviews per repo per hour."""
    key = f"ratelimit:{repo_id}"
    pipe = _redis_client.pipeline()
    pipe.incr(key)
    pipe.expire(key, 3600)
    count, _ = pipe.execute()
    return int(count) > settings.max_reviews_per_hour


@router.post("/github", status_code=status.HTTP_202_ACCEPTED)
async def github_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    x_hub_signature_256: str | None = Header(default=None),
    x_github_event: str | None = Header(default=None),
    x_github_delivery: str | None = Header(default=None),
):
    """
    Entry point for all GitHub webhook deliveries.
    Validates the signature, acknowledges immediately (HTTP 202),
    and enqueues a background review job.
    """
    request_id = x_github_delivery or str(uuid.uuid4())

    # ── 1. Read and verify payload ─────────────────────────────────────────
    raw_body = await request.body()
    verify_github_signature(raw_body, x_hub_signature_256)

    payload: dict = await request.json()

    # ── 2. Audit log ───────────────────────────────────────────────────────
    action = payload.get("action", "")
    event_type = f"{x_github_event}.{action}" if action else x_github_event or "unknown"
    repo_info = payload.get("repository", {})

    db.add(AuditLog(
        event_type=event_type,
        delivery_id=request_id,
        repo_full_name=repo_info.get("full_name"),
        payload_json=payload,
    ))
    db.commit()

    # ── 3. Filter events ───────────────────────────────────────────────────
    if x_github_event != "pull_request" or action not in HANDLED_ACTIONS:
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={"message": f"Event '{event_type}' acknowledged but not processed"},
        )

    pr_payload = payload.get("pull_request", {})
    pr_number = pr_payload.get("number")
    head_sha = pr_payload.get("head", {}).get("sha", "")
    repo_full_name = repo_info.get("full_name", "")
    repo_id = repo_info.get("id", 0)
    installation_id = payload.get("installation", {}).get("id", 0)

    log.info(
        "webhook_received",
        event=event_type,
        repo=repo_full_name,
        pr=pr_number,
        sha=head_sha[:8],
    )

    # ── 4. Deduplication check ────────────────────────────────────────────
    if _is_duplicate(repo_id, head_sha):
        log.info("webhook_duplicate_skipped", sha=head_sha[:8])
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content={"message": "Duplicate event — already processing this commit"},
        )

    # ── 5. Rate limit check ───────────────────────────────────────────────
    if _is_rate_limited(repo_id):
        log.warning("webhook_rate_limited", repo=repo_full_name)
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content={"message": "Rate limit reached for this repository"},
        )

    # ── 6. Create review record ───────────────────────────────────────────
    review = Review(
        repo_id=repo_id,
        repo_full_name=repo_full_name,
        pr_number=pr_number,
        pr_title=pr_payload.get("title", ""),
        head_sha=head_sha,
        model_used=settings.primary_model,
        status="pending",
    )
    db.add(review)
    db.commit()
    db.refresh(review)

    # ── 7. Enqueue background Celery task ─────────────────────────────────
    from app.tasks.review_jobs import run_pr_review

    run_pr_review.apply_async(
        kwargs=dict(
            review_id=review.id,
            repo_full_name=repo_full_name,
            pr_number=pr_number,
            installation_id=installation_id,
        ),
        priority=5,
    )

    log.info("review_job_enqueued", review_id=review.id, pr=pr_number)

    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content={"message": "Review job enqueued", "review_id": review.id},
    )

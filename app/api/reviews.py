"""
app/api/reviews.py
REST endpoints for querying and retrying reviews.
"""
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.models.db import Review, ReviewComment, get_db

router = APIRouter(prefix="/reviews", tags=["reviews"])


# ── Response schemas ──────────────────────────────────────────────────────────


class CommentOut(BaseModel):
    id: int
    file_path: str
    line: int | None
    severity: str
    category: str
    body: str

    model_config = {"from_attributes": True}


class ReviewOut(BaseModel):
    id: int
    repo_full_name: str
    pr_number: int
    head_sha: str
    model_used: str
    status: str
    summary: str | None
    comment_count: int
    github_review_id: int | None
    comments: list[CommentOut] = []

    model_config = {"from_attributes": True}


# ── Endpoints ─────────────────────────────────────────────────────────────────


@router.get("/{review_id}", response_model=ReviewOut)
def get_review(review_id: int, db: Session = Depends(get_db)):
    """Return a stored review with all its comments."""
    review = db.get(Review, review_id)
    if not review:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Review not found")
    return review


@router.get("/pr/{repo_owner}/{repo_name}/{pr_number}", response_model=list[ReviewOut])
def get_pr_reviews(
    repo_owner: str,
    repo_name: str,
    pr_number: int,
    db: Session = Depends(get_db),
):
    """Return all reviews for a specific PR (most recent first)."""
    repo_full_name = f"{repo_owner}/{repo_name}"
    reviews = (
        db.query(Review)
        .filter_by(repo_full_name=repo_full_name, pr_number=pr_number)
        .order_by(Review.created_at.desc())
        .all()
    )
    return reviews


@router.post("/{review_id}/retry", status_code=status.HTTP_202_ACCEPTED)
def retry_review(review_id: int, db: Session = Depends(get_db)):
    """Manually trigger a re-review for an existing review record."""
    review = db.get(Review, review_id)
    if not review:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Review not found")

    if review.status == "running":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Review is already in progress",
        )

    # Reset state
    review.status = "pending"
    review.error_message = None
    review.summary = None
    review.comment_count = 0
    review.github_review_id = None

    # Delete old comments so they get regenerated
    db.query(ReviewComment).filter_by(review_id=review_id).delete()
    db.commit()

    from app.tasks.review_jobs import run_pr_review

    # We need the installation_id; for simplicity we store it in the future
    # For now, this endpoint requires a re-configuration or re-trigger from GitHub
    run_pr_review.apply_async(
        kwargs=dict(
            review_id=review.id,
            repo_full_name=review.repo_full_name,
            pr_number=review.pr_number,
            installation_id=0,   # TODO: store installation_id in Review model
        ),
    )

    return {"message": "Review re-queued", "review_id": review_id}

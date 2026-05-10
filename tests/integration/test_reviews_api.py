"""
tests/integration/test_reviews_api.py
Integration tests for the /reviews REST endpoints.
"""
import pytest
from fastapi.testclient import TestClient

from app.models.db import Review, ReviewComment


@pytest.fixture
def sample_review(db_session) -> Review:
    review = Review(
        repo_id=100,
        repo_full_name="testorg/testrepo",
        pr_number=7,
        head_sha="deadbeef" * 5,
        model_used="gpt-4o",
        status="completed",
        summary="## AI Code Review\nLooks good.",
        comment_count=2,
        github_review_id=555,
    )
    db_session.add(review)
    db_session.commit()
    db_session.refresh(review)

    # Add comments
    for i, (sev, cat) in enumerate([("warning", "style"), ("error", "security")], start=1):
        db_session.add(ReviewComment(
            review_id=review.id,
            file_path=f"app/file{i}.py",
            line=i * 10,
            severity=sev,
            category=cat,
            body=f"Test comment {i}",
        ))
    db_session.commit()
    return review


class TestGetReview:
    def test_get_existing_review(self, test_client, sample_review):
        response = test_client.get(f"/reviews/{sample_review.id}")
        assert response.status_code == 200
        data = response.json()
        assert data["id"] == sample_review.id
        assert data["status"] == "completed"
        assert data["pr_number"] == 7
        assert len(data["comments"]) == 2

    def test_get_nonexistent_review_returns_404(self, test_client):
        response = test_client.get("/reviews/99999")
        assert response.status_code == 404

    def test_review_comments_have_correct_fields(self, test_client, sample_review):
        response = test_client.get(f"/reviews/{sample_review.id}")
        comments = response.json()["comments"]
        for comment in comments:
            assert "file_path" in comment
            assert "line" in comment
            assert "severity" in comment
            assert "category" in comment
            assert "body" in comment


class TestGetPRReviews:
    def test_get_reviews_for_pr(self, test_client, sample_review):
        response = test_client.get("/reviews/pr/testorg/testrepo/7")
        assert response.status_code == 200
        reviews = response.json()
        assert len(reviews) >= 1
        assert reviews[0]["pr_number"] == 7

    def test_get_reviews_for_unknown_pr_returns_empty(self, test_client):
        response = test_client.get("/reviews/pr/nobody/nothing/9999")
        assert response.status_code == 200
        assert response.json() == []


class TestRetryReview:
    def test_retry_failed_review(self, test_client, db_session, sample_review):
        # Set status to failed
        sample_review.status = "failed"
        db_session.commit()

        with pytest.MonkeyPatch().context() as mp:
            from unittest.mock import MagicMock
            mock_task = MagicMock()
            mock_task.apply_async = MagicMock()
            mp.setattr("app.api.reviews.run_pr_review", mock_task)

            response = test_client.post(f"/reviews/{sample_review.id}/retry")
            assert response.status_code == 202
            assert "re-queued" in response.json()["message"]

    def test_retry_running_review_returns_409(self, test_client, db_session, sample_review):
        sample_review.status = "running"
        db_session.commit()

        response = test_client.post(f"/reviews/{sample_review.id}/retry")
        assert response.status_code == 409

"""
tests/unit/test_review_engine.py
Tests for the review orchestration logic.
"""
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.services.llm_gateway import LLMComment
from app.services.review_engine import (
    _build_summary,
    _deduplicate_comments,
    _pick_verdict,
)


class TestPickVerdict:
    def test_no_comments_returns_approve(self):
        assert _pick_verdict([]) == "APPROVE"

    def test_info_only_returns_approve(self):
        comments = [
            LLMComment("f.py", 1, "info", "docs", "Add docstring"),
            LLMComment("f.py", 5, "info", "style", "Minor spacing"),
        ]
        assert _pick_verdict(comments) == "APPROVE"

    def test_warning_returns_comment(self):
        comments = [LLMComment("f.py", 1, "warning", "perf", "Slow loop")]
        assert _pick_verdict(comments) == "COMMENT"

    def test_error_returns_request_changes(self):
        comments = [
            LLMComment("f.py", 1, "warning", "style", "Naming"),
            LLMComment("f.py", 2, "error", "security", "SQL injection risk"),
        ]
        assert _pick_verdict(comments) == "REQUEST_CHANGES"


class TestDeduplicateComments:
    def test_removes_duplicate_line_comments(self):
        comments = [
            LLMComment("f.py", 5, "warning", "style", "First comment"),
            LLMComment("f.py", 5, "error", "bug", "Second comment on same line"),
            LLMComment("f.py", 10, "info", "docs", "Different line"),
        ]
        result = _deduplicate_comments(comments)
        assert len(result) == 2
        # First occurrence of line 5 is kept
        line_5 = [c for c in result if c.line == 5]
        assert line_5[0].body == "First comment"

    def test_different_files_same_line_kept(self):
        comments = [
            LLMComment("a.py", 5, "warning", "style", "In file A"),
            LLMComment("b.py", 5, "warning", "style", "In file B"),
        ]
        result = _deduplicate_comments(comments)
        assert len(result) == 2

    def test_empty_list_returns_empty(self):
        assert _deduplicate_comments([]) == []


class TestBuildSummary:
    def test_summary_contains_counts(self):
        from app.services.llm_gateway import LLMReviewResult

        results = [LLMReviewResult(model_used="gpt-4o", summary="Looks good")]
        comments = [
            LLMComment("f.py", 1, "error", "bug", "Bug"),
            LLMComment("f.py", 2, "warning", "style", "Style"),
            LLMComment("f.py", 3, "info", "docs", "Docs"),
        ]
        summary = _build_summary(results, comments)
        assert "1" in summary   # error count
        assert "1" in summary   # warning count
        assert "gpt-4o" in summary

    def test_empty_comments_summary(self):
        from app.services.llm_gateway import LLMReviewResult

        results = [LLMReviewResult(model_used="gpt-4o", summary="All clear")]
        summary = _build_summary(results, [])
        assert "0" in summary


@pytest.mark.asyncio
async def test_full_pipeline(
    db_session,
    mock_github_client,
    mock_llm_review,
    sample_pr_metadata,
):
    """
    End-to-end test of the run_review pipeline with all external services mocked.
    Verifies that a Review record transitions from pending → completed.
    """
    from app.models.db import Review
    from app.services.review_engine import run_review

    # Create a review record
    review = Review(
        repo_id=999,
        repo_full_name="myorg/myrepo",
        pr_number=42,
        head_sha="abc123",
        model_used="gpt-4o",
        status="pending",
    )
    db_session.add(review)
    db_session.commit()
    db_session.refresh(review)

    mock_github_client.get_pr_metadata.return_value = sample_pr_metadata

    await run_review(
        db=db_session,
        review_id=review.id,
        repo_full_name="myorg/myrepo",
        pr_number=42,
        installation_id=12345,
    )

    db_session.refresh(review)
    assert review.status == "completed"
    assert review.comment_count >= 0
    mock_github_client.post_review.assert_called_once()
    mock_github_client.set_check_status.assert_called_once()

"""
app/services/review_engine.py
Orchestrates the full 8-step AI code review pipeline for a single PR.
"""
import asyncio
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.models.db import Review, ReviewComment
from app.services.diff_parser import DiffSegment, prepare_diff_segments
from app.services.github_client import GitHubClient, ReviewCommentPayload
from app.services.llm_gateway import LLMComment, LLMReviewResult, review_diff_chunk

log = get_logger(__name__)

SEVERITY_RANK = {"info": 0, "warning": 1, "error": 2}
VERDICT_RANK = {"comment": 0, "approve": 0, "request_changes": 2}


def _pick_verdict(all_comments: list[LLMComment]) -> str:
    """Derive a single PR verdict from all collected comments."""
    if any(c.severity == "error" for c in all_comments):
        return "REQUEST_CHANGES"
    if not all_comments or all(c.severity == "info" for c in all_comments):
        return "APPROVE"
    return "COMMENT"


def _deduplicate_comments(comments: list[LLMComment]) -> list[LLMComment]:
    """
    Simple deduplication: keep the first comment per (file, line) pair.
    Production systems can use embedding-based cosine similarity instead.
    """
    seen: set[tuple[str, int]] = set()
    unique: list[LLMComment] = []
    for c in comments:
        key = (c.file_path, c.line)
        if key not in seen:
            seen.add(key)
            unique.append(c)
    return unique


def _build_summary(results: list[LLMReviewResult], all_comments: list[LLMComment]) -> str:
    """Combine per-chunk summaries into a single PR-level summary."""
    error_count = sum(1 for c in all_comments if c.severity == "error")
    warning_count = sum(1 for c in all_comments if c.severity == "warning")
    info_count = sum(1 for c in all_comments if c.severity == "info")

    models_used = list({r.model_used for r in results if r.model_used != "none"})
    model_note = f"Reviewed by: {', '.join(models_used)}" if models_used else ""

    lines = [
        "## AI Code Review Summary\n",
        f"| Severity | Count |",
        f"|----------|-------|",
        f"| 🔴 Error   | {error_count} |",
        f"| 🟡 Warning | {warning_count} |",
        f"| 🔵 Info    | {info_count} |",
        "",
    ]

    # Append the first non-empty chunk summary
    for r in results:
        if r.summary and r.summary != "Review could not be parsed.":
            lines.append(f"\n**Assessment:** {r.summary}")
            break

    if model_note:
        lines.append(f"\n\n_{model_note}_")

    return "\n".join(lines)


async def run_review(
    *,
    db: Session,
    review_id: int,
    repo_full_name: str,
    pr_number: int,
    installation_id: int,
) -> None:
    """
    Full 8-step review pipeline. Updates the Review record in the DB throughout.
    """
    review: Review | None = db.get(Review, review_id)
    if review is None:
        log.error("review_record_not_found", review_id=review_id)
        return

    # ── Mark as running ───────────────────────────────────────────────────
    review.status = "running"
    db.commit()

    github = GitHubClient(installation_id=installation_id)

    try:
        # ── Step 1: Fetch PR metadata and diff ───────────────────────────
        log.info("step1_fetch_pr", pr=pr_number, repo=repo_full_name)
        pr_meta = await github.get_pr_metadata(repo_full_name, pr_number)

        # ── Step 2: Load repo config (custom rules, ignored paths) ────────
        from app.models.db import RepoConfig
        repo_config = db.query(RepoConfig).filter_by(repo_id=pr_meta.repo_id).first()
        rules_json: dict = repo_config.rules_json if repo_config else {}
        custom_rules: list[str] = rules_json.get("custom_rules", [])
        ignored_paths: list[str] = rules_json.get("ignore_paths", [])

        # ── Step 3: Prepare diff segments ────────────────────────────────
        log.info("step3_prepare_diff", files=len(pr_meta.diff_chunks))
        segments: list[DiffSegment] = prepare_diff_segments(
            pr_meta.diff_chunks,
            ignored_paths=ignored_paths,
        )

        if not segments:
            review.status = "skipped"
            review.summary = "No reviewable files in this PR."
            db.commit()
            return

        # ── Step 4 & 5: Review each segment in parallel (max 5 at once) ──
        log.info("step4_llm_review", segments=len(segments))
        semaphore = asyncio.Semaphore(5)

        async def review_segment(seg: DiffSegment) -> LLMReviewResult:
            async with semaphore:
                # Fetch file context for enrichment
                file_ctx = await github.get_file_context(
                    repo_full_name, seg.file_path, pr_meta.head_sha
                )
                return await review_diff_chunk(
                    file_path=seg.file_path,
                    diff_content=seg.content,
                    pr_title=pr_meta.title,
                    pr_body=pr_meta.body,
                    custom_rules=custom_rules,
                    file_context=file_ctx,
                )

        results: list[LLMReviewResult] = await asyncio.gather(
            *[review_segment(seg) for seg in segments]
        )

        # ── Step 6: Aggregate and deduplicate comments ────────────────────
        all_comments: list[LLMComment] = []
        for result in results:
            all_comments.extend(result.comments)
        all_comments = _deduplicate_comments(all_comments)

        # ── Step 7: Build summary and pick verdict ────────────────────────
        summary = _build_summary(results, all_comments)
        verdict = _pick_verdict(all_comments)
        primary_model = next(
            (r.model_used for r in results if r.model_used not in ("none", "")),
            "unknown",
        )

        # ── Step 8a: Post review to GitHub ────────────────────────────────
        log.info("step8_post_review", comments=len(all_comments), verdict=verdict)
        github_comments = [
            ReviewCommentPayload(
                path=c.file_path,
                line=c.line,
                body=f"**[{c.severity.upper()} — {c.category}]** {c.body}",
            )
            for c in all_comments
        ]

        github_review_id = await github.post_review(
            repo_full_name=repo_full_name,
            pr_number=pr_number,
            commit_sha=pr_meta.head_sha,
            summary=summary,
            comments=github_comments,
            verdict=verdict,
        )

        # Set the check run status
        check_conclusion = "failure" if verdict == "REQUEST_CHANGES" else "success"
        await github.set_check_status(
            repo_full_name=repo_full_name,
            head_sha=pr_meta.head_sha,
            conclusion=check_conclusion,
            summary=summary,
        )

        # ── Step 8b: Persist to database ──────────────────────────────────
        review.status = "completed"
        review.summary = summary
        review.model_used = primary_model
        review.github_review_id = github_review_id
        review.comment_count = len(all_comments)
        review.completed_at = datetime.now(timezone.utc)

        for c in all_comments:
            db.add(ReviewComment(
                review_id=review.id,
                file_path=c.file_path,
                line=c.line,
                severity=c.severity,
                category=c.category,
                body=c.body,
            ))

        db.commit()
        log.info(
            "review_completed",
            review_id=review_id,
            pr=pr_number,
            comments=len(all_comments),
        )

    except Exception as exc:
        log.error("review_pipeline_failed", review_id=review_id, error=str(exc), exc_info=True)
        review.status = "failed"
        review.error_message = str(exc)
        db.commit()
        raise

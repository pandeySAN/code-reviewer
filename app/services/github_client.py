"""
app/services/github_client.py
All GitHub API interactions: fetching diffs, posting comments, creating reviews.
Uses PyGitHub (with httpx for raw REST calls where needed).
"""
import base64
from dataclasses import dataclass
from typing import Optional

import httpx
from github import Auth, Github, GithubException
from github.PullRequest import PullRequest
from github.Repository import Repository

from app.core.logging import get_logger
from app.core.security import create_github_app_jwt
from app.core.settings import get_settings

settings = get_settings()
log = get_logger(__name__)


@dataclass
class DiffChunk:
    file_path: str
    patch: str          # unified diff patch for this file
    additions: int
    deletions: int
    status: str         # added | modified | removed | renamed


@dataclass
class PRMetadata:
    number: int
    title: str
    body: str
    head_sha: str
    base_sha: str
    author: str
    repo_full_name: str
    repo_id: int
    diff_chunks: list[DiffChunk]


@dataclass
class ReviewCommentPayload:
    path: str
    line: int
    body: str
    side: str = "RIGHT"


class GitHubClient:
    """
    Authenticates as a GitHub App installation and provides high-level
    methods for fetching PR data and posting review comments.
    """

    def __init__(self, installation_id: int):
        self.installation_id = installation_id
        self._token: Optional[str] = None
        self._gh: Optional[Github] = None

    # ── Authentication ────────────────────────────────────────────────────

    async def _get_installation_token(self) -> str:
        """
        Exchange the GitHub App JWT for an installation access token.
        Tokens are valid for 1 hour; production code should cache them.
        """
        app_jwt = create_github_app_jwt()
        url = f"{settings.github_api_base_url}/app/installations/{self.installation_id}/access_tokens"

        async with httpx.AsyncClient() as client:
            response = await client.post(
                url,
                headers={
                    "Authorization": f"Bearer {app_jwt}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )
            response.raise_for_status()
            return response.json()["token"]

    async def _get_github(self) -> Github:
        if self._gh is None:
            self._token = await self._get_installation_token()
            self._gh = Github(
                auth=Auth.Token(self._token),
                base_url=settings.github_api_base_url,
            )
        return self._gh

    # ── PR Data ───────────────────────────────────────────────────────────

    async def get_pr_metadata(self, repo_full_name: str, pr_number: int) -> PRMetadata:
        """Fetch PR metadata and all file diffs."""
        gh = await self._get_github()
        repo: Repository = gh.get_repo(repo_full_name)
        pr: PullRequest = repo.get_pull(pr_number)

        diff_chunks: list[DiffChunk] = []
        for f in pr.get_files():
            if f.patch is None:
                # Binary file or too large — skip
                continue
            diff_chunks.append(DiffChunk(
                file_path=f.filename,
                patch=f.patch,
                additions=f.additions,
                deletions=f.deletions,
                status=f.status,
            ))

        log.info(
            "fetched_pr_metadata",
            repo=repo_full_name,
            pr=pr_number,
            files=len(diff_chunks),
        )

        return PRMetadata(
            number=pr.number,
            title=pr.title,
            body=pr.body or "",
            head_sha=pr.head.sha,
            base_sha=pr.base.sha,
            author=pr.user.login,
            repo_full_name=repo_full_name,
            repo_id=repo.id,
            diff_chunks=diff_chunks,
        )

    async def get_file_context(
        self,
        repo_full_name: str,
        file_path: str,
        ref: str,
    ) -> str:
        """Fetch the full file content at a given ref for context enrichment."""
        gh = await self._get_github()
        repo: Repository = gh.get_repo(repo_full_name)
        try:
            content_file = repo.get_contents(file_path, ref=ref)
            raw = base64.b64decode(content_file.content).decode("utf-8", errors="replace")
            # Limit to 200 lines to keep prompt size manageable
            lines = raw.splitlines()[:200]
            return "\n".join(lines)
        except GithubException as exc:
            log.warning("file_context_fetch_failed", path=file_path, error=str(exc))
            return ""

    # ── Review Posting ────────────────────────────────────────────────────

    async def post_review(
        self,
        repo_full_name: str,
        pr_number: int,
        commit_sha: str,
        summary: str,
        comments: list[ReviewCommentPayload],
        verdict: str = "COMMENT",  # APPROVE | REQUEST_CHANGES | COMMENT
    ) -> int:
        """
        Create a GitHub Pull Request Review with inline comments.
        Returns the GitHub review ID.
        """
        token = self._token or await self._get_installation_token()
        url = f"{settings.github_api_base_url}/repos/{repo_full_name}/pulls/{pr_number}/reviews"

        payload = {
            "commit_id": commit_sha,
            "body": summary,
            "event": verdict,
            "comments": [
                {
                    "path": c.path,
                    "line": c.line,
                    "side": c.side,
                    "body": c.body,
                }
                for c in comments
            ],
        }

        async with httpx.AsyncClient() as client:
            response = await client.post(
                url,
                json=payload,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )

        if response.status_code not in (200, 201):
            log.error(
                "github_review_post_failed",
                status=response.status_code,
                body=response.text[:500],
            )
            response.raise_for_status()

        review_id = response.json()["id"]
        log.info(
            "posted_github_review",
            repo=repo_full_name,
            pr=pr_number,
            review_id=review_id,
            comments=len(comments),
        )
        return review_id

    async def set_check_status(
        self,
        repo_full_name: str,
        head_sha: str,
        conclusion: str,       # success | failure | neutral
        summary: str,
    ) -> None:
        """Create a GitHub Check Run to mark the PR review status."""
        token = self._token or await self._get_installation_token()
        url = f"{settings.github_api_base_url}/repos/{repo_full_name}/check-runs"

        payload = {
            "name": "AI Code Review",
            "head_sha": head_sha,
            "status": "completed",
            "conclusion": conclusion,
            "output": {
                "title": "AI Code Review Complete",
                "summary": summary,
            },
        }

        async with httpx.AsyncClient() as client:
            response = await client.post(
                url,
                json=payload,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )
        response.raise_for_status()

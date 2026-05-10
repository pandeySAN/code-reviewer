"""
tests/conftest.py
Shared pytest fixtures used across unit and integration tests.
"""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from unittest.mock import AsyncMock, MagicMock, patch

from app.models.db import Base, get_db
from app.main import app

# ── In-memory SQLite DB for unit tests ───────────────────────────────────────
# (integration tests use the real Postgres instance from CI env vars)

SQLITE_URL = "sqlite:///./test.db"

test_engine = create_engine(SQLITE_URL, connect_args={"check_same_thread": False})
TestSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)


@pytest.fixture(scope="session", autouse=True)
def create_test_tables():
    """Create all tables in the test database once per test session."""
    Base.metadata.create_all(bind=test_engine)
    yield
    Base.metadata.drop_all(bind=test_engine)


@pytest.fixture
def db_session():
    """Yields a clean DB session that is rolled back after each test."""
    connection = test_engine.connect()
    transaction = connection.begin()
    session = TestSessionLocal(bind=connection)

    yield session

    session.close()
    transaction.rollback()
    connection.close()


@pytest.fixture
def test_client(db_session):
    """FastAPI TestClient with DB dependency overridden to use test session."""
    def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


# ── Mock fixtures ─────────────────────────────────────────────────────────────


@pytest.fixture
def mock_github_client():
    """Returns a fully mocked GitHubClient."""
    with patch("app.services.review_engine.GitHubClient") as MockClient:
        instance = MagicMock()
        instance.get_pr_metadata = AsyncMock()
        instance.get_file_context = AsyncMock(return_value="def main(): pass")
        instance.post_review = AsyncMock(return_value=99999)
        instance.set_check_status = AsyncMock()
        MockClient.return_value = instance
        yield instance


@pytest.fixture
def mock_llm_review():
    """Patches review_diff_chunk to return a deterministic result."""
    from app.services.llm_gateway import LLMComment, LLMReviewResult

    result = LLMReviewResult(
        model_used="gpt-4o",
        summary="Code looks good overall.",
        comments=[
            LLMComment(
                file_path="app/main.py",
                line=10,
                severity="warning",
                category="style",
                body="Consider adding a docstring here.",
            )
        ],
    )
    with patch("app.services.review_engine.review_diff_chunk", return_value=result) as mock:
        yield mock


@pytest.fixture
def sample_pr_metadata():
    """Returns a realistic PRMetadata object for tests."""
    from app.services.github_client import DiffChunk, PRMetadata

    return PRMetadata(
        number=42,
        title="Add user authentication",
        body="This PR implements JWT-based authentication.",
        head_sha="abc123def456abc123def456abc123def456abc1",
        base_sha="000111aaa000111aaa000111aaa000111aaa0001",
        author="developer",
        repo_full_name="myorg/myrepo",
        repo_id=999,
        diff_chunks=[
            DiffChunk(
                file_path="app/auth.py",
                patch="@@ -0,0 +1,10 @@\n+import jwt\n+\n+def create_token(user_id: int) -> str:\n+    return jwt.encode({'sub': user_id}, 'secret')\n",
                additions=4,
                deletions=0,
                status="added",
            )
        ],
    )

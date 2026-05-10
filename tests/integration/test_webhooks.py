"""
tests/integration/test_webhooks.py
Integration tests for the webhook endpoint using TestClient.
"""
import hashlib
import hmac
import json
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)

WEBHOOK_SECRET = "test-webhook-secret"

# Sample pull_request.opened payload
SAMPLE_PR_PAYLOAD = {
    "action": "opened",
    "number": 42,
    "pull_request": {
        "number": 42,
        "title": "Add feature X",
        "body": "This PR adds feature X",
        "head": {"sha": "abc123def456abc123def456abc123def456abc1"},
        "user": {"login": "dev-user"},
    },
    "repository": {
        "id": 999,
        "full_name": "myorg/myrepo",
    },
    "installation": {"id": 12345},
}


def sign_payload(payload: dict, secret: str = WEBHOOK_SECRET) -> str:
    body = json.dumps(payload).encode()
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


@pytest.fixture(autouse=True)
def mock_settings():
    """Override settings so tests don't need real credentials."""
    with patch("app.api.webhooks.settings") as mock_s:
        mock_s.github_webhook_secret = WEBHOOK_SECRET
        mock_s.primary_model = "gpt-4o"
        mock_s.max_reviews_per_hour = 100
        mock_s.dedup_ttl_seconds = 60
        yield mock_s


@pytest.fixture(autouse=True)
def mock_redis():
    with patch("app.api.webhooks._redis_client") as mock_r:
        mock_r.set.return_value = True   # Not a duplicate
        mock_r.pipeline.return_value.__enter__ = MagicMock(return_value=MagicMock())
        mock_r.pipeline.return_value.execute.return_value = [1, True]
        yield mock_r


@pytest.fixture(autouse=True)
def mock_db():
    with patch("app.api.webhooks.get_db") as mock_get_db:
        mock_session = MagicMock()
        mock_review = MagicMock()
        mock_review.id = 1
        mock_session.add.return_value = None
        mock_session.commit.return_value = None
        mock_session.refresh.return_value = None
        mock_get_db.return_value = iter([mock_session])
        yield mock_session


class TestGithubWebhook:
    def test_missing_signature_returns_401(self):
        response = client.post(
            "/webhooks/github",
            json=SAMPLE_PR_PAYLOAD,
            headers={"X-GitHub-Event": "pull_request"},
        )
        assert response.status_code == 401

    def test_invalid_signature_returns_401(self):
        response = client.post(
            "/webhooks/github",
            json=SAMPLE_PR_PAYLOAD,
            headers={
                "X-GitHub-Event": "pull_request",
                "X-Hub-Signature-256": "sha256=invalid",
            },
        )
        assert response.status_code == 401

    def test_ping_event_acknowledged(self):
        payload = {"zen": "Keep it logically awesome."}
        sig = sign_payload(payload)
        response = client.post(
            "/webhooks/github",
            json=payload,
            headers={
                "X-GitHub-Event": "ping",
                "X-Hub-Signature-256": sig,
            },
        )
        assert response.status_code == 200

    def test_health_endpoint(self):
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json()["status"] == "ok"

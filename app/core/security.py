"""
app/core/security.py
HMAC-SHA256 webhook signature verification and JWT token utilities.
"""
import hashlib
import hmac
import time
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import HTTPException, Request, status

from app.core.settings import get_settings

settings = get_settings()


# ── Webhook Signature ────────────────────────────────────────────────────────


def verify_github_signature(payload_body: bytes, signature_header: str | None) -> None:
    """
    Raise HTTP 401 if the X-Hub-Signature-256 header does not match.
    GitHub signs every webhook payload with HMAC-SHA256 using the webhook secret.
    """
    if not signature_header:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing X-Hub-Signature-256 header",
        )

    if not signature_header.startswith("sha256="):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid signature format",
        )

    expected = hmac.new(
        settings.github_webhook_secret.encode(),
        payload_body,
        hashlib.sha256,
    ).hexdigest()

    received = signature_header[len("sha256="):]

    if not hmac.compare_digest(expected, received):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Webhook signature verification failed",
        )


async def get_raw_body(request: Request) -> bytes:
    """Read and return the raw request body (consumed once, cached)."""
    return await request.body()


# ── GitHub App JWT ───────────────────────────────────────────────────────────


def create_github_app_jwt() -> str:
    """
    Create a signed JWT for authenticating as the GitHub App.
    The token is valid for 10 minutes (GitHub maximum is 10 min).
    """
    import base64

    now = int(time.time())
    payload = {
        "iat": now - 60,       # issued 60 s ago to allow for clock drift
        "exp": now + (10 * 60),
        "iss": str(settings.github_app_id),
    }

    # Decode the base64-encoded PEM key
    private_key_pem = base64.b64decode(settings.github_private_key).decode()
    return jwt.encode(payload, private_key_pem, algorithm="RS256")


# ── Internal API JWT ─────────────────────────────────────────────────────────


def create_access_token(subject: str, expires_minutes: int = 30) -> str:
    expire = datetime.now(timezone.utc) + timedelta(minutes=expires_minutes)
    payload = {"sub": subject, "exp": expire}
    return jwt.encode(payload, settings.secret_key, algorithm="HS256")


def decode_access_token(token: str) -> dict:
    try:
        return jwt.decode(token, settings.secret_key, algorithms=["HS256"])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")

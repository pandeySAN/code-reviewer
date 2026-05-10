"""
app/core/settings.py
All configuration loaded from environment variables via Pydantic Settings.
"""
from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # ── App ──────────────────────────────────────────────────────────────
    environment: str = "development"
    log_level: str = "INFO"
    secret_key: str = "change-me-in-production"

    # ── GitHub App ───────────────────────────────────────────────────────
    github_app_id: int = 0
    github_private_key: str = ""          # base64-encoded PEM
    github_webhook_secret: str = ""
    github_api_base_url: str = "https://api.github.com"

    # ── AI Models ────────────────────────────────────────────────────────
    openai_api_key: str = ""
    anthropic_api_key: str = ""
    primary_model: str = "gpt-4o"
    fallback_model: str = "claude-3-5-sonnet-20241022"
    max_tokens_per_chunk: int = 2048
    diff_chunk_size: int = 150            # lines per diff chunk

    # ── Database ─────────────────────────────────────────────────────────
    database_url: str = "postgresql://user:password@localhost:5432/code_review_bot"

    # ── Redis / Celery ───────────────────────────────────────────────────
    redis_url: str = "redis://localhost:6379/0"

    # ── Rate Limiting ────────────────────────────────────────────────────
    max_reviews_per_hour: int = 20
    dedup_ttl_seconds: int = 60

    @property
    def is_production(self) -> bool:
        return self.environment == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()

"""
app/models/db.py
SQLAlchemy ORM models for PostgreSQL.
"""
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Session, relationship, sessionmaker

from app.core.settings import get_settings

settings = get_settings()

engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    pool_size=10,
    max_overflow=20,
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def get_db():
    """FastAPI dependency that yields a DB session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


# ── Reviews ──────────────────────────────────────────────────────────────────


class Review(Base):
    """One record per review run (per PR commit SHA)."""
    __tablename__ = "reviews"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    repo_id = Column(BigInteger, nullable=False, index=True)
    repo_full_name = Column(String(255), nullable=False)   # "owner/repo"
    pr_number = Column(Integer, nullable=False)
    pr_title = Column(Text, nullable=True)
    head_sha = Column(String(40), nullable=False)
    model_used = Column(String(100), nullable=False)
    status = Column(String(20), nullable=False, default="pending")
    # pending | running | completed | failed | skipped
    summary = Column(Text, nullable=True)
    comment_count = Column(Integer, default=0)
    github_review_id = Column(BigInteger, nullable=True)
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)
    completed_at = Column(DateTime(timezone=True), nullable=True)

    comments = relationship("ReviewComment", back_populates="review", cascade="all, delete-orphan")

    __table_args__ = (
        UniqueConstraint("repo_id", "pr_number", "head_sha", name="uq_review_sha"),
    )


class ReviewComment(Base):
    """Individual AI-generated comment on a specific file/line."""
    __tablename__ = "review_comments"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    review_id = Column(BigInteger, ForeignKey("reviews.id", ondelete="CASCADE"), nullable=False, index=True)
    file_path = Column(Text, nullable=False)
    line = Column(Integer, nullable=True)      # None = file-level comment
    side = Column(String(5), default="RIGHT")  # RIGHT | LEFT (diff side)
    severity = Column(String(20), nullable=False)  # info | warning | error
    category = Column(String(50), nullable=False)  # bug | security | perf | style | docs
    body = Column(Text, nullable=False)
    github_comment_id = Column(BigInteger, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow)

    review = relationship("Review", back_populates="comments")


# ── Repository Configuration ──────────────────────────────────────────────────


class RepoConfig(Base):
    """Per-repository bot configuration (mirrors .ai-review.yml)."""
    __tablename__ = "repo_configs"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    repo_id = Column(BigInteger, nullable=False, unique=True, index=True)
    owner = Column(String(255), nullable=False)
    name = Column(String(255), nullable=False)
    enabled = Column(Boolean, default=True)
    rules_json = Column(JSONB, default=dict)   # custom rules, ignore_paths, etc.
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


# ── Audit Logs ───────────────────────────────────────────────────────────────


class AuditLog(Base):
    """Full record of every incoming webhook event."""
    __tablename__ = "audit_logs"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    event_type = Column(String(100), nullable=False)    # e.g. "pull_request.opened"
    delivery_id = Column(String(100), nullable=True)    # X-GitHub-Delivery header
    repo_full_name = Column(String(255), nullable=True)
    payload_json = Column(JSONB, nullable=False)
    processed_at = Column(DateTime(timezone=True), default=utcnow)


# ── Rate Limits ───────────────────────────────────────────────────────────────


class RateLimit(Base):
    """Sliding-window review count per repository per hour."""
    __tablename__ = "rate_limits"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    repo_id = Column(BigInteger, nullable=False, index=True)
    window_start = Column(DateTime(timezone=True), nullable=False)
    count = Column(Integer, default=1)

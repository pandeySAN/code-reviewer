"""
app/api/config.py
Per-repository bot configuration endpoints.
"""
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.models.db import RepoConfig, get_db

router = APIRouter(prefix="/repos", tags=["config"])


class RepoConfigIn(BaseModel):
    enabled: bool = True
    custom_rules: list[str] = []
    ignore_paths: list[str] = []
    review_level: str = "standard"        # minimal | standard | detailed
    severity_threshold: str = "warning"   # info | warning | error
    block_merge_on: str = "error"         # never | error | warning
    post_summary: bool = True


class RepoConfigOut(RepoConfigIn):
    repo_id: int
    owner: str
    name: str
    model_config = {"from_attributes": True}


@router.get("/{owner}/{repo}/config", response_model=RepoConfigOut)
def get_repo_config(owner: str, repo: str, db: Session = Depends(get_db)):
    config = db.query(RepoConfig).filter_by(owner=owner, name=repo).first()
    if not config:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Config not found")
    rules = config.rules_json or {}
    return RepoConfigOut(
        repo_id=config.repo_id,
        owner=config.owner,
        name=config.name,
        enabled=config.enabled,
        **rules,
    )


@router.put("/{owner}/{repo}/config", response_model=RepoConfigOut)
def upsert_repo_config(
    owner: str,
    repo: str,
    body: RepoConfigIn,
    db: Session = Depends(get_db),
):
    config = db.query(RepoConfig).filter_by(owner=owner, name=repo).first()
    if config is None:
        config = RepoConfig(repo_id=0, owner=owner, name=repo)
        db.add(config)

    config.enabled = body.enabled
    config.rules_json = body.model_dump(exclude={"enabled"})
    db.commit()
    db.refresh(config)

    return RepoConfigOut(
        repo_id=config.repo_id,
        owner=config.owner,
        name=config.name,
        enabled=config.enabled,
        **(config.rules_json or {}),
    )

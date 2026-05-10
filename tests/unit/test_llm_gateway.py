"""
tests/unit/test_llm_gateway.py
Unit tests for prompt building and response parsing.
"""
import json
import pytest
from unittest.mock import AsyncMock, patch

from app.services.llm_gateway import (
    LLMComment,
    LLMReviewResult,
    _parse_llm_response,
    build_prompt,
)


class TestBuildPrompt:
    def test_includes_file_path(self):
        prompt = build_prompt(
            file_path="app/models.py",
            diff_content="+ foo = 1",
            pr_title="Add foo",
            pr_body="",
            custom_rules=[],
        )
        assert "app/models.py" in prompt

    def test_includes_custom_rules(self):
        rules = ["Never use print()", "All queries must be parameterised"]
        prompt = build_prompt(
            file_path="app/db.py",
            diff_content="+ print('debug')",
            pr_title="Fix DB",
            pr_body="",
            custom_rules=rules,
        )
        assert "Never use print()" in prompt
        assert "All queries must be parameterised" in prompt

    def test_no_custom_rules_section_when_empty(self):
        prompt = build_prompt("f.py", "+ x = 1", "title", "", [])
        assert "CUSTOM REPOSITORY RULES" not in prompt

    def test_includes_file_context_when_provided(self):
        prompt = build_prompt("f.py", "+ x = 1", "t", "", [], file_context="def main(): pass")
        assert "FULL FILE CONTEXT" in prompt
        assert "def main(): pass" in prompt


class TestParseResponse:
    def _make_raw(self, comments: list[dict], summary: str = "Looks good") -> str:
        return json.dumps({
            "summary": summary,
            "verdict": "comment",
            "comments": comments,
        })

    def test_valid_response_parsed(self):
        raw = self._make_raw([{
            "file_path": "app/main.py",
            "line": 42,
            "severity": "error",
            "category": "bug",
            "body": "Potential null dereference",
        }])
        summary, verdict, comments = _parse_llm_response(raw, "app/main.py")
        assert summary == "Looks good"
        assert len(comments) == 1
        assert comments[0].severity == "error"
        assert comments[0].line == 42

    def test_invalid_json_returns_empty(self):
        summary, verdict, comments = _parse_llm_response("not json!!", "f.py")
        assert comments == []
        assert summary != ""

    def test_malformed_comment_skipped(self):
        raw = json.dumps({
            "summary": "ok",
            "verdict": "comment",
            "comments": [
                {"file_path": "f.py", "line": "not-a-number", "severity": "info", "body": "x"},
                {"file_path": "f.py", "line": 5, "severity": "warning", "category": "style", "body": "y"},
            ],
        })
        summary, verdict, comments = _parse_llm_response(raw, "f.py")
        # The first comment has a non-integer line → should be skipped
        assert all(isinstance(c.line, int) for c in comments)

"""
app/services/llm_gateway.py
Abstraction layer over OpenAI (GPT-4) and Anthropic (Claude).
Handles automatic fallback, retries, and response normalisation.
"""
import json
from dataclasses import dataclass, field

import anthropic
import openai
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.core.logging import get_logger
from app.core.settings import get_settings

settings = get_settings()
log = get_logger(__name__)


# ── Response Schema ───────────────────────────────────────────────────────────


@dataclass
class LLMComment:
    file_path: str
    line: int
    severity: str        # info | warning | error
    category: str        # bug | security | performance | style | docs
    body: str


@dataclass
class LLMReviewResult:
    model_used: str
    summary: str
    comments: list[LLMComment] = field(default_factory=list)
    raw_response: str = ""


# ── Prompt Builder ────────────────────────────────────────────────────────────


SYSTEM_PROMPT = """You are an expert software engineer performing a code review.
Analyse the provided diff and return a JSON object with exactly this shape:

{
  "summary": "2-3 sentence overall assessment",
  "verdict": "approve" | "request_changes" | "comment",
  "comments": [
    {
      "file_path": "path/to/file.py",
      "line": <integer — the NEW file line number from the diff>,
      "severity": "info" | "warning" | "error",
      "category": "bug" | "security" | "performance" | "style" | "docs",
      "body": "Concise, actionable comment. Suggest the fix."
    }
  ]
}

Rules:
- Return ONLY the JSON — no markdown fences, no preamble.
- Only comment on lines visible in the diff (lines starting with '+' or context).
- Do not comment on deleted lines (starting with '-').
- Set verdict to "request_changes" only if there is at least one "error" severity comment.
- Set verdict to "approve" only if there are zero comments or only "info" comments.
- Maximum 15 comments per chunk to avoid noise.
- Be concise: body should be < 120 words.
"""


def build_prompt(
    file_path: str,
    diff_content: str,
    pr_title: str,
    pr_body: str,
    custom_rules: list[str],
    file_context: str = "",
) -> str:
    rules_section = ""
    if custom_rules:
        rules_section = "\n\nCUSTOM REPOSITORY RULES (enforce strictly):\n" + "\n".join(
            f"- {r}" for r in custom_rules
        )

    context_section = ""
    if file_context:
        context_section = f"\n\nFULL FILE CONTEXT (for reference):\n```\n{file_context}\n```"

    return f"""PR TITLE: {pr_title}
PR DESCRIPTION: {pr_body or 'No description provided.'}
{rules_section}

FILE: {file_path}
{context_section}

DIFF:
```diff
{diff_content}
```

Review the diff and return JSON."""


# ── OpenAI (Primary) ──────────────────────────────────────────────────────────


@retry(
    retry=retry_if_exception_type((openai.RateLimitError, openai.APIConnectionError)),
    stop=stop_after_attempt(2),
    wait=wait_exponential(min=2, max=10),
)
async def _call_openai(prompt: str) -> str:
    client = openai.AsyncOpenAI(api_key=settings.openai_api_key)
    response = await client.chat.completions.create(
        model=settings.primary_model,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        max_tokens=settings.max_tokens_per_chunk,
        temperature=0.2,
        response_format={"type": "json_object"},
    )
    return response.choices[0].message.content or ""


# ── Anthropic (Fallback) ──────────────────────────────────────────────────────


@retry(
    retry=retry_if_exception_type(anthropic.RateLimitError),
    stop=stop_after_attempt(2),
    wait=wait_exponential(min=2, max=10),
)
async def _call_anthropic(prompt: str) -> str:
    client = anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key)
    message = await client.messages.create(
        model=settings.fallback_model,
        max_tokens=settings.max_tokens_per_chunk,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": prompt}],
    )
    return message.content[0].text if message.content else ""


# ── Gateway ───────────────────────────────────────────────────────────────────


def _parse_llm_response(raw: str, file_path: str) -> tuple[str, str, list[LLMComment]]:
    """Parse JSON from the LLM into typed objects. Returns (summary, verdict, comments)."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        log.warning("llm_json_parse_failed", raw=raw[:300])
        return "Review could not be parsed.", "comment", []

    summary = data.get("summary", "")
    verdict = data.get("verdict", "comment")
    raw_comments = data.get("comments", [])

    comments: list[LLMComment] = []
    for c in raw_comments:
        try:
            comments.append(LLMComment(
                file_path=c.get("file_path", file_path),
                line=int(c.get("line", 1)),
                severity=c.get("severity", "info"),
                category=c.get("category", "style"),
                body=c.get("body", ""),
            ))
        except (TypeError, ValueError):
            continue

    return summary, verdict, comments


async def review_diff_chunk(
    *,
    file_path: str,
    diff_content: str,
    pr_title: str,
    pr_body: str,
    custom_rules: list[str],
    file_context: str = "",
) -> LLMReviewResult:
    """
    Review a single diff chunk. Tries GPT-4 first; falls back to Claude
    on connection errors, rate limits, or timeouts.
    """
    prompt = build_prompt(
        file_path=file_path,
        diff_content=diff_content,
        pr_title=pr_title,
        pr_body=pr_body,
        custom_rules=custom_rules,
        file_context=file_context,
    )

    raw = ""
    model_used = settings.primary_model

    # ── Primary: OpenAI ───────────────────────────────────────────────────
    try:
        raw = await _call_openai(prompt)
        log.info("llm_call_success", model=model_used, file=file_path)
    except Exception as primary_exc:
        log.warning(
            "primary_llm_failed_falling_back",
            error=str(primary_exc),
            file=file_path,
        )
        # ── Fallback: Anthropic ───────────────────────────────────────────
        try:
            model_used = settings.fallback_model
            raw = await _call_anthropic(prompt)
            log.info("llm_fallback_success", model=model_used, file=file_path)
        except Exception as fallback_exc:
            log.error(
                "both_llms_failed",
                primary_error=str(primary_exc),
                fallback_error=str(fallback_exc),
                file=file_path,
            )
            return LLMReviewResult(
                model_used="none",
                summary="Review failed: LLM APIs unavailable.",
                raw_response="",
            )

    summary, _verdict, comments = _parse_llm_response(raw, file_path)
    return LLMReviewResult(
        model_used=model_used,
        summary=summary,
        comments=comments,
        raw_response=raw,
    )

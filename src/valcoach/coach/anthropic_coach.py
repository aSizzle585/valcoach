"""Coaching via the Claude API (ANTHROPIC_API_KEY). Used when [coach] provider = "anthropic"."""

from __future__ import annotations

import base64
from pathlib import Path

import anthropic

from ..config import CoachConfig
from .client import CoachError, CoachResult, Part, parse_report, rough_estimate
from .prompts import REPORT_SCHEMA, build_system

FALLBACK_BETA = "server-side-fallback-2026-07-01"


def _messages(parts: list[Part]) -> list[dict]:
    content = []
    for kind, value in parts:
        if kind == "text":
            content.append({"type": "text", "text": value})
        else:
            data = base64.standard_b64encode(Path(value).read_bytes()).decode("ascii")
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}})
    return [{"role": "user", "content": content}]


def _system(benchmarks: dict | None) -> list[dict]:
    # 1h cache: back-to-back matches reuse the same system prompt.
    return [{"type": "text", "text": build_system(benchmarks), "cache_control": {"type": "ephemeral", "ttl": "1h"}}]


def coach(parts: list[Part], model: str, cfg: CoachConfig, benchmarks: dict | None) -> CoachResult:
    client = anthropic.Anthropic()
    kwargs: dict = dict(
        model=model,
        max_tokens=cfg.max_tokens,
        system=_system(benchmarks),
        messages=_messages(parts),
        output_config={"effort": cfg.effort or "high", "format": {"type": "json_schema", "schema": REPORT_SCHEMA}},
    )
    if cfg.use_fallbacks:
        # If the model declines, the API re-runs the request on a fallback model in the same call.
        kwargs.update(betas=[FALLBACK_BETA], fallbacks="default")
    try:
        with client.beta.messages.stream(**kwargs) as stream:
            msg = stream.get_final_message()
    except anthropic.AuthenticationError as e:
        raise CoachError(f"Claude API rejected the key (is ANTHROPIC_API_KEY an Anthropic key?): {e}") from e
    except anthropic.AnthropicError as e:
        raise CoachError(f"Claude API error: {e}") from e
    except TypeError as e:
        if "authentication" not in str(e).lower():
            raise
        raise CoachError("No Claude API credentials found; set ANTHROPIC_API_KEY. Clips and report still saved.") from e

    if msg.stop_reason == "refusal":
        raise CoachError("The model declined to answer this request.")
    if msg.stop_reason == "max_tokens":
        raise CoachError(f"Report hit max_tokens ({cfg.max_tokens}); raise [coach] max_tokens.")
    u = msg.usage
    in_tokens = (u.input_tokens or 0) + (u.cache_read_input_tokens or 0) + (u.cache_creation_input_tokens or 0)
    text = next((b.text for b in msg.content if b.type == "text"), None)
    return CoachResult(report=parse_report(text), model=msg.model, input_tokens=in_tokens, output_tokens=u.output_tokens or 0)


def count_tokens(parts: list[Part], model: str, cfg: CoachConfig, benchmarks: dict | None) -> tuple[int, str]:
    try:
        n = anthropic.Anthropic().messages.count_tokens(
            model=model, system=_system(benchmarks), messages=_messages(parts)
        ).input_tokens
        return n, "exact (Claude count_tokens)"
    except Exception:
        return rough_estimate(build_system(benchmarks), parts), "rough estimate (no Claude credentials found)"

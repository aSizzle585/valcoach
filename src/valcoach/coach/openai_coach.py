"""Coaching via the OpenAI Responses API (OPENAI_API_KEY)."""

from __future__ import annotations

import base64
from pathlib import Path

import openai

from ..config import CoachConfig
from .client import CoachError, CoachResult, Part, parse_report, rough_estimate
from .prompts import REPORT_SCHEMA, build_system

TEXT_FORMAT = {"format": {"type": "json_schema", "name": "coach_report", "schema": REPORT_SCHEMA, "strict": True}}


def _input(parts: list[Part]) -> list[dict]:
    content = []
    for kind, value in parts:
        if kind == "text":
            content.append({"type": "input_text", "text": value})
        else:
            b64 = base64.standard_b64encode(Path(value).read_bytes()).decode("ascii")
            # "high" detail: crosshair placement and enemy positions need full resolution.
            content.append({"type": "input_image", "image_url": f"data:image/jpeg;base64,{b64}", "detail": "high"})
    return [{"role": "user", "content": content}]


def _request(parts: list[Part], model: str, cfg: CoachConfig, benchmarks: dict | None) -> dict:
    req = dict(model=model, instructions=build_system(benchmarks), input=_input(parts), text=TEXT_FORMAT)
    if cfg.effort:
        req["reasoning"] = {"effort": cfg.effort}
    return req


def _client() -> openai.OpenAI:
    try:
        # Reasoning over ~20 images can take a few minutes.
        return openai.OpenAI(timeout=900)
    except openai.OpenAIError as e:
        raise CoachError("No OpenAI API key found; set OPENAI_API_KEY. Clips and report still saved.") from e


def coach(parts: list[Part], model: str, cfg: CoachConfig, benchmarks: dict | None) -> CoachResult:
    client = _client()
    try:
        # store=False: don't keep this response on OpenAI's servers.
        resp = client.responses.create(**_request(parts, model, cfg, benchmarks), max_output_tokens=cfg.max_tokens, store=False)
    except openai.AuthenticationError as e:
        raise CoachError(f"OpenAI rejected the API key: {e}") from e
    except openai.OpenAIError as e:
        raise CoachError(f"OpenAI API error: {e}") from e

    if resp.status == "incomplete":
        reason = resp.incomplete_details.reason if resp.incomplete_details else "unknown"
        if reason == "max_output_tokens":
            raise CoachError(f"Report hit max_output_tokens ({cfg.max_tokens}); raise [coach] max_tokens.")
        raise CoachError(f"Response incomplete ({reason}).")
    for item in resp.output or []:
        for c in getattr(item, "content", None) or []:
            if getattr(c, "type", "") == "refusal":
                raise CoachError(f"The model declined: {c.refusal}")

    u = resp.usage
    return CoachResult(
        report=parse_report(resp.output_text),
        model=resp.model or model,
        input_tokens=u.input_tokens if u else 0,
        output_tokens=u.output_tokens if u else 0,
    )


def count_tokens(parts: list[Part], model: str, cfg: CoachConfig, benchmarks: dict | None) -> tuple[int, str]:
    try:
        n = openai.OpenAI().responses.input_tokens.count(**_request(parts, model, cfg, benchmarks)).input_tokens
        return n, "exact (OpenAI input_tokens.count)"
    except Exception:
        return rough_estimate(build_system(benchmarks), parts), "rough estimate (no OpenAI key found)"

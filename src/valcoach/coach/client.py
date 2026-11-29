"""Provider-neutral coaching entry points. The provider is set by [coach] provider."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from ..config import CoachConfig
from .packet import RoundMedia
from .prompts import CoachReport

DEFAULT_MODEL = {"openai": "gpt-6.2-sol", "anthropic": "claude-opus-5-5"}

# Standard per-1M-token (input, output) prices, for estimates only. Check the
# provider's pricing page for current numbers.
PRICE_PER_MTOK = {
    "gpt-6.2-astra": (8.0, 40.0),
    "gpt-6.2-sol": (2.0, 10.0),
    "gpt-6.1-terra": (1.0, 5.0),
    "gpt-6-luna": (0.10, 0.50),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}


class CoachError(RuntimeError):
    pass


@dataclass
class CoachResult:
    report: CoachReport
    model: str
    input_tokens: int
    output_tokens: int


# A provider-neutral message: ("text", str) and ("image", Path) parts, in order.
Part = tuple[str, object]


def model_for(cfg: CoachConfig) -> str:
    return cfg.model or DEFAULT_MODEL.get(cfg.provider, "")


def build_parts(packet: dict, media: dict[int, RoundMedia], send_frames: bool) -> list[Part]:
    parts: list[Part] = [("text", "Match packet:\n" + json.dumps(packet, indent=1, ensure_ascii=False))]
    if send_frames:
        for fr in packet["flagged_rounds"]:
            rm = media.get(fr["round"] - 1)
            if not rm or not rm.frames:
                continue
            offsets = ", ".join(f"{f.offset_s:+g}s" for f in rm.frames)
            parts.append(("text", f"Round {fr['round']} keyframes, in order ({offsets}):"))
            parts.extend(("image", f.path) for f in rm.frames)
    parts.append(("text", "Coach this match using the report schema."))
    return parts


def parse_report(text: str | None) -> CoachReport:
    if not text:
        raise CoachError("The model returned no report text.")
    try:
        return CoachReport.model_validate_json(text)
    except ValueError as e:
        raise CoachError(f"Report didn't match the schema: {e}") from e


def rough_estimate(system: str, parts: list[Part]) -> int:
    n = (len(system) + sum(len(p) for k, p in parts if k == "text")) // 3
    for kind, p in parts:
        if kind == "image":
            with Image.open(Path(p)) as im:
                n += im.width * im.height // 750
    return n


def _provider(cfg: CoachConfig):
    if cfg.provider == "openai":
        from . import openai_coach

        return openai_coach
    if cfg.provider == "anthropic":
        from . import anthropic_coach

        return anthropic_coach
    raise CoachError(f"Unknown [coach] provider {cfg.provider!r}; use 'openai' or 'anthropic'.")


def coach_match(packet: dict, media: dict[int, RoundMedia], cfg: CoachConfig, benchmarks: dict | None) -> CoachResult:
    parts = build_parts(packet, media, cfg.send_frames)
    return _provider(cfg).coach(parts, model_for(cfg), cfg, benchmarks)


def estimate_tokens(packet: dict, media: dict[int, RoundMedia], cfg: CoachConfig, benchmarks: dict | None) -> tuple[int, str]:
    """Exact count from the provider's token-count endpoint when a key is set; else a rough estimate."""
    parts = build_parts(packet, media, cfg.send_frames)
    return _provider(cfg).count_tokens(parts, model_for(cfg), cfg, benchmarks)


def estimate_cost(input_tokens: int, model: str, output_tokens: int = 8000) -> float | None:
    p = PRICE_PER_MTOK.get(model)
    if not p:
        return None
    return input_tokens / 1e6 * p[0] + output_tokens / 1e6 * p[1]

"""Claude Messages API provider (ANTHROPIC_API_KEY)."""

from __future__ import annotations

import base64
from pathlib import Path

import anthropic

from ...core.logs import redact
from ..errors import CoachError
from ..pricing import usage_anthropic
from ..types import Msg, Part, Request, Response, ToolCall

FALLBACK_BETA = "server-side-fallback-2026-07-01"


def _image(path) -> dict:
    data = base64.standard_b64encode(Path(path).read_bytes()).decode("ascii")
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}}


def _blocks(parts: list[Part]) -> list[dict]:
    return [{"type": "text", "text": v} if k == "text" else _image(v) for k, v in parts]


def _messages(messages: list[Msg], ttl: str) -> list[dict]:
    out: list[dict] = []
    for m in messages:
        if m.role == "user":
            blocks = _blocks(m.parts)
            if m.cache_after and blocks:
                blocks[-1]["cache_control"] = {"type": "ephemeral", "ttl": ttl}
            out.append({"role": "user", "content": blocks})
        elif m.role == "assistant":
            out.append({"role": "assistant", "content": m.raw})
        else:
            content = []
            for r in m.results:
                content.append({"type": "tool_result", "tool_use_id": r.call_id,
                                "content": _blocks([("text", r.text), *[("image", p) for p in r.images]])})
            out.append({"role": "user", "content": content})
    return out


def build_request(req: Request) -> dict:
    """The exact kwargs for `messages.stream` (pure, so tests can check the shape)."""
    # Two breakpoints: the system prompt (1h, shared across matches) and the match context (5m, or 1h).
    system = [{"type": "text", "text": req.system, "cache_control": {"type": "ephemeral", "ttl": "1h"}}]
    out: dict = dict(
        model=req.model,
        max_tokens=req.max_tokens,
        system=system,
        messages=_messages(req.messages, "1h" if req.cache.long_ttl else "5m"),
        output_config={"effort": req.effort or "high", "format": {"type": "json_schema", "schema": req.schema}},
    )
    if req.tools:
        out["tools"] = [{"name": t.name, "description": t.description, "input_schema": t.parameters} for t in req.tools]
    return out


def _dump(obj):
    if hasattr(obj, "model_dump"):
        return obj.model_dump(exclude_none=True)
    return dict(vars(obj))


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, api_key: str, timeout: float = 900):
        self.client = anthropic.Anthropic(api_key=api_key, timeout=timeout)

    def complete(self, req: Request) -> Response:
        kwargs = build_request(req)
        if req.use_fallbacks:
            # If the model declines, the API re-runs the request on a fallback model in the same call.
            kwargs.update(betas=[FALLBACK_BETA], fallbacks="default")
        try:
            with self.client.beta.messages.stream(**kwargs) as stream:
                msg = stream.get_final_message()
        except anthropic.AuthenticationError as e:
            raise CoachError(f"Claude API rejected the key (is ANTHROPIC_API_KEY an Anthropic key?): {redact(str(e))}") from e
        except anthropic.AnthropicError as e:
            raise CoachError(f"Claude API error: {redact(str(e))}") from e

        text = next((b.text for b in msg.content if b.type == "text"), None)
        calls = [ToolCall(id=b.id, name=b.name, arguments=dict(b.input or {})) for b in msg.content if b.type == "tool_use"]
        out = Response(
            text=text, tool_calls=calls, usage=usage_anthropic(msg.usage), raw_usage=_dump(msg.usage),
            model=msg.model, request_id=getattr(msg, "id", "") or "", stop_reason=msg.stop_reason or "",
            raw=[_dump(b) for b in msg.content],
        )
        if msg.stop_reason == "refusal":
            raise CoachError("The model declined to answer this request.", out)
        if msg.stop_reason == "max_tokens":
            raise CoachError(f"Report hit max_tokens ({req.max_tokens}); raise [coach] max_tokens.", out)
        return out

    def count_tokens(self, req: Request) -> int:
        kw = build_request(req)
        kw.pop("max_tokens"), kw.pop("output_config")
        return self.client.messages.count_tokens(**kw).input_tokens

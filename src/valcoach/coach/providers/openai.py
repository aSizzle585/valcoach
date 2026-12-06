"""OpenAI Responses API provider (OPENAI_API_KEY)."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import openai

from ...core.logs import redact
from ..errors import CoachError
from ..pricing import usage_openai
from ..types import Msg, Part, Request, Response, ToolCall


def _content(parts: list[Part]) -> list[dict]:
    out = []
    for kind, value in parts:
        if kind == "text":
            out.append({"type": "input_text", "text": value})
        else:
            b64 = base64.standard_b64encode(Path(value).read_bytes()).decode("ascii")
            # "high" detail: crosshair placement and enemy positions need full resolution.
            out.append({"type": "input_image", "image_url": f"data:image/jpeg;base64,{b64}", "detail": "high"})
    return out


def _input(messages: list[Msg]) -> list[dict]:
    items: list[dict] = []
    for m in messages:
        if m.role == "user":
            items.append({"role": "user", "content": _content(m.parts)})
        elif m.role == "assistant":
            items.extend(m.raw)  # output items (reasoning, function_call, message) replayed as-is
        else:  # tool results: function_call_output carries text; frames follow as a user message
            images: list[Part] = []
            for r in m.results:
                items.append({"type": "function_call_output", "call_id": r.call_id, "output": r.text})
                images += [("image", p) for p in r.images]
            if images:
                items.append({"role": "user", "content": _content([("text", "Frames you asked for, in order:"), *images])})
    return items


def build_request(req: Request) -> dict:
    """The exact kwargs for `responses.create` (pure, so tests can check the shape)."""
    out: dict = dict(
        model=req.model,
        instructions=req.system,
        input=_input(req.messages),
        text={"format": {"type": "json_schema", "name": req.schema_name, "schema": req.schema, "strict": True}},
    )
    if req.effort:
        out["reasoning"] = {"effort": req.effort}
    if req.tools:
        out["tools"] = [{"type": "function", "name": t.name, "description": t.description,
                         "parameters": t.parameters, "strict": True} for t in req.tools]
        # store=False: reasoning items must be replayed with their encrypted content.
        out["include"] = ["reasoning.encrypted_content"]
    # Caching is automatic. prompt_cache_key keeps requests with the same prefix on one cache;
    # a long TTL is the only thing worth asking for explicitly.
    if req.cache.key:
        out["prompt_cache_key"] = req.cache.key
    if req.cache.long_ttl:
        out["prompt_cache_options"] = {"ttl": "12h"}
    return out


def _dump(obj):
    if hasattr(obj, "model_dump"):
        return obj.model_dump(exclude_none=True)
    return dict(vars(obj))


class OpenAIProvider:
    name = "openai"

    def __init__(self, api_key: str, timeout: float = 900):
        # Reasoning over ~20 images can take a few minutes.
        self.client = openai.OpenAI(api_key=api_key, timeout=timeout)

    def complete(self, req: Request) -> Response:
        try:
            # store=False: don't keep this response on OpenAI's servers.
            resp = self.client.responses.create(**build_request(req), max_output_tokens=req.max_tokens, store=False)
        except openai.AuthenticationError as e:
            raise CoachError(f"OpenAI rejected the API key: {redact(str(e))}") from e
        except openai.OpenAIError as e:
            raise CoachError(f"OpenAI API error: {redact(str(e))}") from e

        calls = []
        for item in resp.output or []:
            if getattr(item, "type", "") == "function_call":
                try:
                    args = json.loads(item.arguments or "{}")
                except ValueError:
                    args = {}
                calls.append(ToolCall(id=item.call_id, name=item.name, arguments=args))
        u = resp.usage
        reason = ""
        if resp.status == "incomplete":
            reason = resp.incomplete_details.reason if resp.incomplete_details else "unknown"
        out = Response(
            text=resp.output_text or None, tool_calls=calls, usage=usage_openai(u),
            raw_usage=_dump(u) if u else {}, model=resp.model or req.model,
            request_id=getattr(resp, "id", "") or "", stop_reason=reason or resp.status or "",
            raw=[_dump(i) for i in resp.output or []],
        )
        if resp.status == "incomplete":
            if reason == "max_output_tokens":
                raise CoachError(f"Report hit max_output_tokens ({req.max_tokens}); raise [coach] max_tokens.", out)
            raise CoachError(f"Response incomplete ({reason}).", out)
        for item in resp.output or []:
            for c in getattr(item, "content", None) or []:
                if getattr(c, "type", "") == "refusal":
                    raise CoachError(f"The model declined: {c.refusal}", out)
        return out

    def count_tokens(self, req: Request) -> int:
        kw = build_request(req)
        return self.client.responses.input_tokens.count(**kw).input_tokens

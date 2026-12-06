"""One coaching interface over both providers: `report()` and `followup()`.

Everything provider-specific lives in providers/. This file owns the parts that must behave the
same on both: the gate, the get_frames tool loop, usage normalization, cost, and the call log.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image

from ..config import CoachConfig
from ..core.gate import gate
from ..core.logs import redact
from . import keys
from .calllog import ApiCallLog, CallRecord
from .errors import CoachError
from .frames import GET_FRAMES, FrameSource, MediaFrameSource, clip_id
from .packet import RoundMedia
from .pricing import Usage, cost_usd
from .prompts import REPORT_SCHEMA, CoachReport, build_system
from .providers import Provider, make_provider
from .types import CacheSettings, Msg, Part, Request, Response, ToolResult

__all__ = ["CoachClient", "CoachError", "CoachResult", "Conversation", "FollowupResult", "model_for", "estimate_cost"]

DEFAULT_MODEL = {"openai": "gpt-6.2-sol", "anthropic": "claude-opus-5-5"}
MAX_TOOL_TURNS = 4  # model turns that may ask for frames before it has to answer

FOLLOWUP_SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "clip_id": {"type": "string"},  # "" when the answer isn't about one moment
        "t_s": {"type": "number"},
    },
    "required": ["answer", "clip_id", "t_s"],
    "additionalProperties": False,
}


@dataclass
class Conversation:
    """The request prefix plus every message so far: report() returns one, followup() extends it."""

    system: str
    messages: list[Msg]
    model: str
    provider: str


@dataclass
class CoachResult:
    report: CoachReport
    model: str
    input_tokens: int  # total input: uncached + cache read + cache written
    output_tokens: int
    usage: Usage = field(default_factory=Usage)  # summed over every call of this report
    cost_usd: float | None = None
    calls: int = 1
    conversation: Conversation | None = None


@dataclass
class FollowupResult:
    answer: str
    clip_id: str  # "" if the answer isn't about one moment
    t_s: float
    usage: Usage
    cost_usd: float | None
    conversation: Conversation


def model_for(cfg: CoachConfig, provider: str | None = None) -> str:
    return cfg.model or DEFAULT_MODEL.get(provider or cfg.provider, "")


def estimate_cost(input_tokens: int, model: str, output_tokens: int = 8000) -> float | None:
    """Rough pre-call estimate: every input token at the plain input price, no caching."""
    return cost_usd(Usage(input_tokens=input_tokens, output_tokens=output_tokens), model)


def build_parts(packet: dict, media: dict[int, RoundMedia], send_frames: bool, tool_mode: bool = False) -> list[Part]:
    parts: list[Part] = [("text", "Match packet:\n" + json.dumps(packet, indent=1, ensure_ascii=False))]
    if tool_mode:
        ids = ", ".join(clip_id(fr["round"]) for fr in packet["flagged_rounds"])
        parts.append(("text", f"No frames are attached. Use the get_frames tool for the moments you need (clip ids: {ids})."))
    elif send_frames:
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


def _add(a: Usage, b: Usage) -> Usage:
    return Usage(*(x + y for x, y in zip(
        (a.input_tokens, a.cache_read_tokens, a.cache_write_short_tokens, a.cache_write_long_tokens, a.output_tokens, a.reasoning_tokens),
        (b.input_tokens, b.cache_read_tokens, b.cache_write_short_tokens, b.cache_write_long_tokens, b.output_tokens, b.reasoning_tokens))))


class CoachClient:
    def __init__(self, cfg: CoachConfig, log: ApiCallLog | None = None, provider: Provider | None = None):
        self.cfg, self.log = cfg, log
        self._provider = provider  # injected in tests; otherwise built from the environment on first use
        self._name = provider.name if provider else ""

    # -- provider ---------------------------------------------------------------------
    def provider(self) -> Provider:
        if self._provider is None:
            creds = keys.resolve(self.cfg.provider)
            self._provider, self._name = make_provider(creds), creds.provider
        return self._provider

    @property
    def provider_name(self) -> str:
        if self._name:
            return self._name
        try:  # resolve the key without building the SDK client
            self._name = keys.resolve(self.cfg.provider).provider
        except CoachError:
            if self.cfg.provider not in keys.ENV_VARS:
                raise
            return self.cfg.provider  # no key at all: a dry run still needs a model name; the call itself will fail
        return self._name

    @property
    def model(self) -> str:
        return model_for(self.cfg, self.provider_name)

    def _request(self, system: str, messages: list[Msg], schema: dict, schema_name: str, tools=()) -> Request:
        key = "valcoach-" + hashlib.sha256(system.encode()).hexdigest()[:16]
        return Request(
            system=system, messages=messages, schema=schema, schema_name=schema_name, model=self.model,
            effort=self.cfg.effort, max_tokens=self.cfg.max_tokens, tools=list(tools),
            cache=CacheSettings(long_ttl=self.cfg.cache_ttl == "long", key=key), use_fallbacks=self.cfg.use_fallbacks,
        )

    # -- one logged call ----------------------------------------------------------------
    def _call(self, req: Request, purpose: str, match_id: str = "") -> Response:
        gate.require_post_match()  # R3: no API calls while a match is live
        provider = self.provider()
        rec = CallRecord(provider=self._name, model=req.model, purpose=purpose, match_id=match_id)
        t0 = time.monotonic()
        try:
            resp = provider.complete(req)
        except CoachError as e:
            rec.status, rec.error = "error", redact(str(e))
            if e.response is not None:  # a response arrived but was unusable; it still cost tokens
                self._fill(rec, e.response)
            raise
        except Exception as e:  # SDK/network surprises: log, then surface as a CoachError without the key
            rec.status, rec.error = "error", redact(f"{type(e).__name__}: {e}")
            raise CoachError(f"{self._name} call failed: {redact(str(e))}") from e
        else:
            self._fill(rec, resp)
            return resp
        finally:
            rec.duration_ms = int((time.monotonic() - t0) * 1000)
            if self.log:
                self.log.record(rec)

    @staticmethod
    def _fill(rec: CallRecord, resp: Response) -> None:
        rec.usage, rec.raw_usage = resp.usage, resp.raw_usage
        rec.request_id, rec.stop_reason = resp.request_id, resp.stop_reason
        rec.model = resp.model or rec.model
        rec.cost_usd = cost_usd(resp.usage, rec.model)

    # -- report -------------------------------------------------------------------------
    def report(self, packet: dict, media: dict[int, RoundMedia], benchmarks: dict | None = None, *,
               frames: FrameSource | None = None, match_id: str = "") -> CoachResult:
        """Coach one match. With `frames_mode = "tool"` (or an explicit `frames` source) the first
        request is text only and the model fetches frames through get_frames."""
        tool_mode = frames is not None or self.cfg.frames_mode == "tool"
        if tool_mode and frames is None:
            frames = MediaFrameSource(media)
        system = build_system(benchmarks)
        parts = build_parts(packet, media, self.cfg.send_frames, tool_mode)
        conv = Conversation(system, [Msg("user", parts=parts, cache_after=True)], self.model, self.provider_name)
        req_tools = [GET_FRAMES] if tool_mode else []

        total, calls, left = Usage(), 0, self.cfg.max_tool_frames
        for _ in range(MAX_TOOL_TURNS + 1):
            req = self._request(system, conv.messages, REPORT_SCHEMA, "coach_report", req_tools)
            try:
                resp = self._call(req, "report", match_id)
            except CoachError as e:
                if e.response is not None:
                    total, calls = _add(total, e.response.usage), calls + 1
                raise
            total, calls = _add(total, resp.usage), calls + 1
            if not resp.tool_calls:
                result = CoachResult(parse_report(resp.text), resp.model or req.model, total.total_input, total.output_tokens,
                                     total, cost_usd(total, resp.model or req.model), calls, conv)
                return result
            conv.messages.append(Msg("assistant", raw=resp.raw))
            results = []
            for call in resp.tool_calls:
                got, left = self._run_tool(frames, call, left)
                results.append(got)
            conv.messages.append(Msg("tool", results=results))
        raise CoachError(f"The model kept asking for frames after {MAX_TOOL_TURNS} turns.")

    def _run_tool(self, frames: FrameSource | None, call, left: int) -> tuple[ToolResult, int]:
        if call.name != "get_frames" or frames is None:
            return ToolResult(call.id, f"Unknown tool {call.name!r}."), left
        times = [float(t) for t in call.arguments.get("t_s", []) if isinstance(t, (int, float))]
        if left <= 0:
            return ToolResult(call.id, "Frame budget for this match is used up. Answer with what you have."), left
        got = frames.get_frames(str(call.arguments.get("clip_id", "")), times)[:left]
        if not got:
            return ToolResult(call.id, "No frames available for that clip_id or time."), left
        label = ", ".join(f"{t:+g}s" for t, _ in got)
        return ToolResult(call.id, f"{len(got)} frame(s) attached for {call.arguments.get('clip_id')} at {label}.",
                          [p for _, p in got]), left - len(got)

    # -- follow-up (voice, Phase 6) -----------------------------------------------------
    def followup(self, conversation: Conversation, text: str, *, match_id: str = "") -> FollowupResult:
        """Answer a question about the match on top of the cached conversation. The reply uses a small
        answer schema (not the report schema), so whether the report's cache still hits is measured live."""
        msgs = [*conversation.messages, Msg("user", parts=[("text", text)])]
        req = self._request(conversation.system, msgs, FOLLOWUP_SCHEMA, "coach_followup")
        resp = self._call(req, "followup", match_id)
        try:
            data = json.loads(resp.text or "")
            answer, clip, t = str(data["answer"]), str(data["clip_id"]), float(data["t_s"])
        except (ValueError, KeyError, TypeError) as e:
            raise CoachError(f"Follow-up didn't match the schema: {e}") from e
        msgs.append(Msg("assistant", raw=resp.raw))
        new = Conversation(conversation.system, msgs, conversation.model, conversation.provider)
        return FollowupResult(answer, clip, t, resp.usage, cost_usd(resp.usage, resp.model or req.model), new)

    # -- dry run ------------------------------------------------------------------------
    def count_input_tokens(self, packet: dict, media: dict[int, RoundMedia], benchmarks: dict | None) -> tuple[int, str]:
        """Exact count from the provider's endpoint when a key is set; else a rough estimate."""
        tool_mode = self.cfg.frames_mode == "tool"
        system = build_system(benchmarks)
        parts = build_parts(packet, media, self.cfg.send_frames, tool_mode)
        try:
            gate.require_post_match()
            req = self._request(system, [Msg("user", parts=parts, cache_after=True)], REPORT_SCHEMA, "coach_report",
                                [GET_FRAMES] if tool_mode else [])
            n = self.provider().count_tokens(req)
            return n, f"exact ({self._name} token count)"
        except Exception:
            return rough_estimate(system, parts), "rough estimate (no API key or no count endpoint)"

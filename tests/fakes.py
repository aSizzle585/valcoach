"""Fake OpenAI / Anthropic SDK clients and responses. Usage objects are the real SDK types."""

from __future__ import annotations

import json
from types import SimpleNamespace as NS

from anthropic.types import Usage as AnthropicUsage
from openai.types.responses import ResponseUsage
from PIL import Image

REPORT = {
    "match_summary": "s", "focus_for_next_match": "f", "economy_review": "e", "positives": ["p"],
    "top_habits": [{"habit": "h", "evidence_rounds": [2], "fix": "x", "drill": "d"}],
    "rounds": [{"round": 2, "what_happened": "w", "key_mistake": "k", "why_it_matters": "y",
                "do_instead": "i", "drill": "d", "confidence": "high"}],
}


def openai_usage(inp=1234, out=567, cached=0, written=0, w12=0, reasoning=0):
    return ResponseUsage.model_validate({
        "input_tokens": inp, "output_tokens": out, "total_tokens": inp + out,
        "input_tokens_details": {"cached_tokens": cached, "cache_write_tokens": written,
                                 "cache_write_tokens_details": {"ttl_30m_tokens": written - w12, "ttl_12h_tokens": w12}},
        "output_tokens_details": {"reasoning_tokens": reasoning},
    })


def openai_response(text=json.dumps(REPORT), status="completed", output=None, reason=None, usage=None, rid="resp_test"):
    return NS(id=rid, status=status, incomplete_details=NS(reason=reason) if reason else None,
              output=output or [], output_text=text, usage=usage or openai_usage(), model="gpt-6.2-sol")


def openai_tool_call(call_id="call_1", clip="round_02", t=(-2.0,)):
    return NS(type="function_call", call_id=call_id, name="get_frames", arguments=json.dumps({"clip_id": clip, "t_s": list(t)}))


class FakeOpenAI:
    """Scripted: `responses` is a list consumed one per create() call (the last one repeats)."""

    calls: list = []
    responses: list = []
    error: Exception | None = None
    inits: list = []

    def __init__(self, *a, **k):
        FakeOpenAI.inits.append(k)
        self.responses = self
        self.input_tokens = self

    def create(self, **kwargs):
        FakeOpenAI.calls.append(kwargs)
        if FakeOpenAI.error:
            raise FakeOpenAI.error
        r = FakeOpenAI.responses
        return r.pop(0) if len(r) > 1 else r[0]

    def count(self, **kwargs):
        return NS(input_tokens=4321)

    @classmethod
    def reset(cls, *responses):
        cls.calls, cls.responses, cls.error, cls.inits = [], list(responses) or [openai_response()], None, []


def anthropic_message(text=json.dumps(REPORT), stop="end_turn", blocks=None, usage=None, mid="msg_test"):
    content = blocks if blocks is not None else [NS(type="text", text=text)]
    return NS(id=mid, content=content, stop_reason=stop, model="claude-opus-5-5",
              usage=usage or AnthropicUsage(input_tokens=300, output_tokens=50, cache_read_input_tokens=0,
                                            cache_creation_input_tokens=0))


def anthropic_tool_use(call_id="toolu_1", clip="round_02", t=(-2.0,)):
    return NS(type="tool_use", id=call_id, name="get_frames", input={"clip_id": clip, "t_s": list(t)})


class FakeAnthropic:
    calls: list = []
    messages_list: list = []
    error: Exception | None = None
    inits: list = []

    def __init__(self, *a, **k):
        FakeAnthropic.inits.append(k)
        self.beta = self
        self.messages = self

    def stream(self, **kwargs):
        FakeAnthropic.calls.append(kwargs)
        if FakeAnthropic.error:
            raise FakeAnthropic.error
        r = FakeAnthropic.messages_list
        msg = r.pop(0) if len(r) > 1 else r[0]

        class Ctx:
            def __enter__(s):
                return s

            def __exit__(s, *e):
                return False

            def get_final_message(s):
                return msg

        return Ctx()

    def count_tokens(self, **kwargs):
        FakeAnthropic.count_kwargs = kwargs
        return NS(input_tokens=2222)

    @classmethod
    def reset(cls, *messages):
        cls.calls, cls.messages_list, cls.error, cls.inits = [], list(messages) or [anthropic_message()], None, []


def packet_and_media(tmp_path, n_frames=2):
    from valcoach.coach.packet import FrameRef, RoundMedia

    packet = {"match": {}, "rounds_overview": [], "highlights": [], "flagged_rounds": [{"round": 2}]}
    frames = []
    for o in [-2.0, 0.0][:n_frames]:
        img = tmp_path / f"f_{o:+g}.jpg"
        Image.new("RGB", (1280, 720)).save(img)
        frames.append(FrameRef(img, o))
    return packet, {1: RoundMedia(frames=frames)}

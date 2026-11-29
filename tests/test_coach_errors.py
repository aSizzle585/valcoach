"""Coaching providers with fake SDK clients: request shape, success, and every failure path."""

import json
from types import SimpleNamespace as NS

import anthropic
import openai
import pytest
from PIL import Image

from valcoach.coach import openai_coach
from valcoach.coach.client import CoachError, coach_match, estimate_tokens, model_for
from valcoach.coach.packet import FrameRef, RoundMedia
from valcoach.config import CoachConfig

REPORT = {
    "match_summary": "s", "focus_for_next_match": "f", "economy_review": "e", "positives": ["p"],
    "top_habits": [{"habit": "h", "evidence_rounds": [2], "fix": "x", "drill": "d"}],
    "rounds": [{"round": 2, "what_happened": "w", "key_mistake": "k", "why_it_matters": "y",
                "do_instead": "i", "drill": "d", "confidence": "high"}],
}


def packet_and_media(tmp_path):
    img = tmp_path / "f.jpg"
    Image.new("RGB", (1280, 720)).save(img)
    packet = {"match": {}, "rounds_overview": [], "highlights": [], "flagged_rounds": [{"round": 2}]}
    return packet, {1: RoundMedia(frames=[FrameRef(img, -2.0), FrameRef(img, 0.0)])}


def ok_response(text=json.dumps(REPORT), status="completed", output=None, reason=None):
    return NS(status=status, incomplete_details=NS(reason=reason) if reason else None, output=output or [],
              output_text=text, usage=NS(input_tokens=1234, output_tokens=567), model="gpt-6.2-sol")


class FakeOpenAI:
    calls: list = []
    response = None
    error: Exception | None = None

    def __init__(self, *a, **k):
        self.responses = self

    def create(self, **kwargs):
        FakeOpenAI.calls.append(kwargs)
        if FakeOpenAI.error:
            raise FakeOpenAI.error
        return FakeOpenAI.response


@pytest.fixture
def fake_openai(monkeypatch):
    FakeOpenAI.calls, FakeOpenAI.response, FakeOpenAI.error = [], ok_response(), None
    monkeypatch.setattr(openai, "OpenAI", FakeOpenAI)
    return FakeOpenAI


def test_openai_is_the_default_provider():
    cfg = CoachConfig()
    assert cfg.provider == "openai" and model_for(cfg) == "gpt-6.2-sol"
    assert model_for(CoachConfig(model="gpt-6.2-astra")) == "gpt-6.2-astra"


def test_openai_request_shape_and_success(fake_openai, tmp_path):
    packet, media = packet_and_media(tmp_path)
    res = coach_match(packet, media, CoachConfig(), None)
    assert res.report.rounds[0].round == 2 and res.input_tokens == 1234 and res.output_tokens == 567

    req = fake_openai.calls[0]
    assert req["model"] == "gpt-6.2-sol" and req["store"] is False
    assert req["reasoning"] == {"effort": "high"}
    assert "Valorant coach" in req["instructions"]
    fmt = req["text"]["format"]
    assert fmt["type"] == "json_schema" and fmt["strict"] is True and fmt["schema"]["additionalProperties"] is False
    content = req["input"][0]["content"]
    images = [c for c in content if c["type"] == "input_image"]
    assert len(images) == 2 and images[0]["image_url"].startswith("data:image/jpeg;base64,")
    assert content[0]["type"] == "input_text" and "Match packet" in content[0]["text"]


def test_openai_empty_effort_omits_reasoning(fake_openai, tmp_path):
    packet, media = packet_and_media(tmp_path)
    coach_match(packet, media, CoachConfig(effort=""), None)
    assert "reasoning" not in fake_openai.calls[0]


@pytest.mark.parametrize(
    "response,error,match",
    [
        (ok_response(status="incomplete", reason="max_output_tokens"), None, "max_output_tokens"),
        (ok_response(status="incomplete", reason="content_filter"), None, "incomplete"),
        (ok_response(output=[NS(content=[NS(type="refusal", refusal="no")])]), None, "declined"),
        (ok_response(text="not json"), None, "schema"),
        (ok_response(text=""), None, "no report text"),
        (None, openai.OpenAIError("connection reset"), "OpenAI API error"),
    ],
)
def test_openai_failures_become_coach_errors(fake_openai, tmp_path, response, error, match):
    fake_openai.response, fake_openai.error = response, error
    packet, media = packet_and_media(tmp_path)
    with pytest.raises(CoachError, match=match):
        coach_match(packet, media, CoachConfig(), None)


def test_openai_missing_key_becomes_coach_error(monkeypatch, tmp_path):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    packet, media = packet_and_media(tmp_path)
    with pytest.raises(CoachError, match="OPENAI_API_KEY"):
        coach_match(packet, media, CoachConfig(), None)


def test_dry_run_estimate_without_key(monkeypatch, tmp_path):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    packet, media = packet_and_media(tmp_path)
    n, how = estimate_tokens(packet, media, CoachConfig(), None)
    assert "rough estimate" in how and n > 2 * (1280 * 720 // 750)


def test_unknown_provider():
    with pytest.raises(CoachError, match="Unknown"):
        coach_match({"flagged_rounds": []}, {}, CoachConfig(provider="gemini"), None)


def test_anthropic_missing_credentials_becomes_coach_error(monkeypatch, tmp_path):
    class NoAuth:
        def __init__(self, *a, **k):
            self.beta = self
            self.messages = self

        def stream(self, **k):
            raise TypeError("Could not resolve authentication method. Expected one of api_key...")

    monkeypatch.setattr(anthropic, "Anthropic", NoAuth)
    packet, media = packet_and_media(tmp_path)
    with pytest.raises(CoachError, match="No Claude API credentials"):
        coach_match(packet, media, CoachConfig(provider="anthropic"), None)


def test_openai_module_has_no_anthropic_dependency():
    assert "anthropic" not in openai_coach.__dict__

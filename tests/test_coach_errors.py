"""Both providers behind CoachClient, with fake SDK clients: request shape, cache settings and every failure path.

(Ported from the v0.1 per-provider tests; the cases are the same, now through the one interface.)
"""

import anthropic
import openai
import pytest

from fakes import (FakeAnthropic, FakeOpenAI, REPORT, anthropic_message, openai_response, openai_usage,
                         packet_and_media)
from valcoach.coach import providers
from valcoach.coach.client import CoachClient, CoachError, model_for
from valcoach.config import CoachConfig


@pytest.fixture
def fake_openai(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-openai-0123456789")
    FakeOpenAI.reset()
    monkeypatch.setattr(openai, "OpenAI", FakeOpenAI)
    return FakeOpenAI


@pytest.fixture
def fake_anthropic(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-0123456789")
    FakeAnthropic.reset()
    monkeypatch.setattr(anthropic, "Anthropic", FakeAnthropic)
    return FakeAnthropic


def run(cfg, tmp_path, **kw):
    packet, media = packet_and_media(tmp_path)
    return CoachClient(cfg).report(packet, media, None, **kw)


def test_openai_is_the_default_provider():
    cfg = CoachConfig()
    assert cfg.provider == "openai" and model_for(cfg) == "gpt-6.2-sol"
    assert model_for(CoachConfig(model="gpt-6.2-astra")) == "gpt-6.2-astra"
    assert model_for(CoachConfig(), "anthropic") == "claude-opus-5-5"


def test_openai_request_shape_and_success(fake_openai, tmp_path):
    res = run(CoachConfig(), tmp_path)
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
    assert "tools" not in req and "prompt_cache_options" not in req  # default: automatic caching, no tools
    assert req["prompt_cache_key"].startswith("valcoach-")
    assert fake_openai.inits[0]["api_key"] == "sk-test-openai-0123456789"


def test_openai_long_ttl_asks_for_12h_and_key_is_stable(fake_openai, tmp_path):
    run(CoachConfig(cache_ttl="long"), tmp_path)
    run(CoachConfig(cache_ttl="long"), tmp_path)
    a, b = fake_openai.calls
    assert a["prompt_cache_options"] == {"ttl": "12h"} and a["prompt_cache_key"] == b["prompt_cache_key"]


def test_openai_empty_effort_omits_reasoning(fake_openai, tmp_path):
    run(CoachConfig(effort=""), tmp_path)
    assert "reasoning" not in fake_openai.calls[0]


def test_anthropic_request_shape_and_cache_breakpoints(fake_anthropic, tmp_path):
    res = run(CoachConfig(provider="anthropic"), tmp_path)
    assert res.report.rounds[0].round == 2 and res.input_tokens == 300 and res.output_tokens == 50

    kw = fake_anthropic.calls[0]
    assert kw["model"] == "claude-opus-5-5" and kw["max_tokens"] == 32000
    assert kw["system"][0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
    last = kw["messages"][0]["content"][-1]
    assert last["cache_control"] == {"type": "ephemeral", "ttl": "5m"}  # the match context, short TTL by default
    breakpoints = [b for m in kw["messages"] for b in m["content"] if "cache_control" in b] + kw["system"]
    assert len([b for b in breakpoints if "cache_control" in b]) <= 4
    assert kw["output_config"]["format"]["type"] == "json_schema" and kw["output_config"]["effort"] == "high"
    assert [b["type"] for b in kw["messages"][0]["content"]].count("image") == 2
    assert kw["betas"] and kw["fallbacks"] == "default"  # use_fallbacks default
    assert fake_anthropic.inits[0]["api_key"] == "sk-ant-test-0123456789"


def test_anthropic_long_ttl_and_no_fallbacks(fake_anthropic, tmp_path):
    run(CoachConfig(provider="anthropic", cache_ttl="long", use_fallbacks=False), tmp_path)
    kw = fake_anthropic.calls[0]
    assert kw["messages"][0]["content"][-1]["cache_control"]["ttl"] == "1h" and "betas" not in kw


def test_whichever_key_is_set_is_used(monkeypatch, fake_anthropic, tmp_path):
    # Only ANTHROPIC_API_KEY is set (the fixture), but [coach] provider says openai: use what's set.
    res = run(CoachConfig(provider="openai"), tmp_path)
    assert res.model == "claude-opus-5-5" and fake_anthropic.calls


def test_both_keys_set_the_config_provider_picks(monkeypatch, fake_openai, fake_anthropic, tmp_path):
    run(CoachConfig(provider="anthropic"), tmp_path)
    assert fake_anthropic.calls and not fake_openai.calls
    run(CoachConfig(provider="openai"), tmp_path)
    assert fake_openai.calls


OPENAI_FAILURES = [
    (openai_response(status="incomplete", reason="max_output_tokens"), None, "max_output_tokens"),
    (openai_response(status="incomplete", reason="content_filter"), None, "incomplete"),
    (openai_response(output=[type("O", (), {"content": [type("C", (), {"type": "refusal", "refusal": "no"})()]})()]), None, "declined"),
    (openai_response(text="not json"), None, "schema"),
    (openai_response(text=""), None, "no report text"),
    (None, openai.OpenAIError("connection reset"), "OpenAI API error"),
]


@pytest.mark.parametrize("response,error,match", OPENAI_FAILURES)
def test_openai_failures_become_coach_errors(fake_openai, tmp_path, response, error, match):
    fake_openai.responses, fake_openai.error = [response], error
    with pytest.raises(CoachError, match=match):
        run(CoachConfig(), tmp_path)


@pytest.mark.parametrize("message,match", [
    (anthropic_message(stop="refusal"), "declined"),
    (anthropic_message(stop="max_tokens"), "max_tokens"),
    (anthropic_message(text="not json"), "schema"),
    (anthropic_message(text=""), "no report text"),
])
def test_anthropic_failures_become_coach_errors(fake_anthropic, tmp_path, message, match):
    fake_anthropic.messages_list = [message]
    with pytest.raises(CoachError, match=match):
        run(CoachConfig(provider="anthropic"), tmp_path)


def test_anthropic_api_error_becomes_coach_error(fake_anthropic, tmp_path):
    fake_anthropic.error = anthropic.AnthropicError("overloaded")
    with pytest.raises(CoachError, match="Claude API error"):
        run(CoachConfig(provider="anthropic"), tmp_path)


def test_missing_key_names_both_variables(tmp_path):
    with pytest.raises(CoachError, match="OPENAI_API_KEY or ANTHROPIC_API_KEY"):
        run(CoachConfig(), tmp_path)


def test_dry_run_estimate_without_key(tmp_path):
    packet, media = packet_and_media(tmp_path)
    n, how = CoachClient(CoachConfig()).count_input_tokens(packet, media, None)
    assert "rough estimate" in how and n > 2 * (1280 * 720 // 750)


def test_dry_run_exact_count_when_a_key_is_set(fake_openai, fake_anthropic, tmp_path):
    packet, media = packet_and_media(tmp_path)
    n, how = CoachClient(CoachConfig()).count_input_tokens(packet, media, None)
    assert n == 4321 and "exact" in how
    n, how = CoachClient(CoachConfig(provider="anthropic")).count_input_tokens(packet, media, None)
    assert n == 2222 and "output_config" not in FakeAnthropic.count_kwargs


def test_unknown_provider():
    with pytest.raises(CoachError, match="Unknown"):
        CoachClient(CoachConfig(provider="gemini")).report({"flagged_rounds": []}, {})


def test_make_provider_builds_the_right_adapter(fake_openai, fake_anthropic):
    from valcoach.coach.keys import Credentials

    assert providers.make_provider(Credentials("openai", "OPENAI_API_KEY", "k")).name == "openai"
    assert providers.make_provider(Credentials("anthropic", "ANTHROPIC_API_KEY", "k")).name == "anthropic"


def test_openai_module_has_no_anthropic_dependency():
    from valcoach.coach.providers import openai as mod

    assert "anthropic" not in mod.__dict__

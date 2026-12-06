"""CoachClient behaviour: call logging, the LIVE gate, the get_frames loop, caching, follow-ups, key hygiene."""

import json
import logging
import sqlite3
from types import SimpleNamespace as NS

import anthropic
import openai
import pytest
from anthropic.types import Usage as AnthropicUsage

from fakes import (FakeAnthropic, FakeOpenAI, REPORT, anthropic_message, anthropic_tool_use, openai_response,
                         openai_tool_call, openai_usage, packet_and_media)
from valcoach.coach.calllog import ApiCallLog
from valcoach.coach.client import CoachClient, CoachError
from valcoach.coach.frames import MediaFrameSource
from valcoach.coach.keys import Credentials, resolve
from valcoach.config import CoachConfig
from valcoach.core import logs
from valcoach.core.gate import LiveMatchError, State, gate

OPENAI_KEY = "sk-proj-AbCdEf0123456789SECRETSECRET"
ANTHROPIC_KEY = "sk-ant-api03-ZyXwVu9876543210SECRETSECRET"


@pytest.fixture
def oa(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", OPENAI_KEY)
    FakeOpenAI.reset()
    monkeypatch.setattr(openai, "OpenAI", FakeOpenAI)
    return FakeOpenAI


@pytest.fixture
def an(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTHROPIC_KEY)
    FakeAnthropic.reset()
    monkeypatch.setattr(anthropic, "Anthropic", FakeAnthropic)
    return FakeAnthropic


@pytest.fixture
def log(tmp_path):
    return ApiCallLog(tmp_path / "v.db", tmp_path / "logs" / "api_calls.jsonl")


def jsonl(log):
    return [json.loads(line) for line in log.jsonl_path.read_text(encoding="utf-8").splitlines()]


def rows(log):
    db = sqlite3.connect(log.db_path)
    db.row_factory = sqlite3.Row
    return [dict(r) for r in db.execute("select * from api_calls")]


# -- logging and cost ------------------------------------------------------------------


def test_openai_call_is_logged_with_cache_split_and_cost(oa, tmp_path, log):
    oa.responses = [openai_response(usage=openai_usage(10_000, 300, cached=6_000, written=1_000, reasoning=120))]
    packet, media = packet_and_media(tmp_path)
    res = CoachClient(CoachConfig(), log).report(packet, media, None, match_id="m1")

    (row,) = jsonl(log)
    assert row["provider"] == "openai" and row["model"] == "gpt-6.2-sol" and row["purpose"] == "report"
    assert (row["input_tokens"], row["cache_read_tokens"], row["cache_write_short_tokens"]) == (3_000, 6_000, 1_000)
    assert (row["output_tokens"], row["reasoning_tokens"], row["total_input_tokens"]) == (300, 120, 10_000)
    expect = (3_000 * 2.0 + 6_000 * 0.10 + 1_000 * 2.5 + 300 * 10.0) / 1e6
    assert row["cost_usd"] == pytest.approx(expect) and res.cost_usd == pytest.approx(expect)
    assert row["request_id"] == "resp_test" and row["status"] == "ok" and row["match_id"] == "m1"
    assert row["stop_reason"] == "completed" and row["raw_usage"]["input_tokens"] == 10_000
    assert row["duration_ms"] >= 0
    (db,) = rows(log)
    assert db["cache_read_tokens"] == 6_000 and json.loads(db["raw_usage"])["output_tokens"] == 300
    assert res.input_tokens == 10_000  # the report's "input" is the total, as before


def test_anthropic_call_is_logged_with_cache_split_and_cost(an, tmp_path, log):
    an.messages_list = [anthropic_message(usage=AnthropicUsage.model_validate({
        "input_tokens": 500, "output_tokens": 200, "cache_read_input_tokens": 8_000, "cache_creation_input_tokens": 1_500,
        "cache_creation": {"ephemeral_5m_input_tokens": 1_000, "ephemeral_1h_input_tokens": 500}}))]
    packet, media = packet_and_media(tmp_path)
    CoachClient(CoachConfig(provider="anthropic"), log).report(packet, media, None)
    (row,) = jsonl(log)
    assert row["provider"] == "anthropic" and row["input_tokens"] == 500 and row["total_input_tokens"] == 10_000
    expect = (500 * 4.0 + 8_000 * 0.20 + 1_000 * 5.0 + 500 * 8.0 + 200 * 20.0) / 1e6
    assert row["cost_usd"] == pytest.approx(expect) and row["request_id"] == "msg_test"


def test_failed_calls_are_logged_too(oa, tmp_path, log):
    oa.error = openai.OpenAIError("connection reset")
    packet, media = packet_and_media(tmp_path)
    with pytest.raises(CoachError):
        CoachClient(CoachConfig(), log).report(packet, media, None)
    (row,) = jsonl(log)
    assert row["status"] == "error" and "connection reset" in row["error"] and row["cost_usd"] is None


def test_unusable_responses_still_log_their_tokens(oa, tmp_path, log):
    oa.responses = [openai_response(status="incomplete", reason="max_output_tokens", usage=openai_usage(2_000, 32_000))]
    packet, media = packet_and_media(tmp_path)
    with pytest.raises(CoachError, match="max_output_tokens"):
        CoachClient(CoachConfig(), log).report(packet, media, None)
    (row,) = jsonl(log)
    assert row["status"] == "error" and row["output_tokens"] == 32_000 and row["cost_usd"] > 0.3


# -- the gate ------------------------------------------------------------------------------


def test_no_api_call_while_live(oa, tmp_path, log):
    gate.set(State.LIVE)
    packet, media = packet_and_media(tmp_path)
    client = CoachClient(CoachConfig(), log)
    with pytest.raises(LiveMatchError):
        client.report(packet, media, None)
    with pytest.raises(LiveMatchError):
        client.followup(NS(system="", messages=[], model="m", provider="openai"), "hi")
    assert oa.calls == [] and not log.jsonl_path.exists()
    n, how = client.count_input_tokens(packet, media, None)  # dry run must not call out either
    assert "rough" in how and oa.calls == []
    gate.set(State.POST_MATCH)
    client.report(packet, media, None)
    assert len(oa.calls) == 1


# -- get_frames tool loop (both providers) ----------------------------------------------------


def test_openai_get_frames_loop(oa, tmp_path, log):
    packet, media = packet_and_media(tmp_path)
    oa.responses = [openai_response(text="", output=[openai_tool_call()]), openai_response()]
    res = CoachClient(CoachConfig(frames_mode="tool"), log).report(packet, media, None)

    first, second = oa.calls
    assert first["tools"][0]["name"] == "get_frames" and first["tools"][0]["strict"] is True
    assert first["tools"][0]["parameters"]["additionalProperties"] is False
    assert first["text"]["format"]["strict"] is True  # strict structured output and the tool in ONE request
    assert first["include"] == ["reasoning.encrypted_content"]
    assert not [c for c in first["input"][0]["content"] if c["type"] == "input_image"]  # text first
    kinds = [i.get("type") or i["role"] for i in second["input"]]
    assert kinds == ["user", "function_call", "function_call_output", "user"]
    assert second["input"][2]["call_id"] == "call_1"
    assert [c["type"] for c in second["input"][3]["content"]] == ["input_text", "input_image"]
    assert res.calls == 2 and len(jsonl(log)) == 2
    assert res.usage.input_tokens == 2 * 1234 and res.cost_usd > 0


def test_anthropic_get_frames_loop(an, tmp_path, log):
    packet, media = packet_and_media(tmp_path)
    an.messages_list = [anthropic_message(stop="tool_use", blocks=[NS(type="text", text="let me look"), anthropic_tool_use()]),
                        anthropic_message()]
    res = CoachClient(CoachConfig(provider="anthropic", frames_mode="tool"), log).report(packet, media, None)

    first, second = an.calls
    assert first["tools"][0]["name"] == "get_frames" and "input_schema" in first["tools"][0]
    assert first["output_config"]["format"]["type"] == "json_schema"  # schema and the tool in ONE request
    assert not [b for b in first["messages"][0]["content"] if b["type"] == "image"]
    assert [m["role"] for m in second["messages"]] == ["user", "assistant", "user"]
    assert second["messages"][1]["content"][1]["type"] == "tool_use"
    result = second["messages"][2]["content"][0]
    assert result["type"] == "tool_result" and result["tool_use_id"] == "toolu_1"
    assert [b["type"] for b in result["content"]] == ["text", "image"]
    assert second["messages"][0] == first["messages"][0]  # same cached prefix on the second turn
    assert res.calls == 2


def test_frame_budget_and_unknown_clips_do_not_break_the_loop(oa, tmp_path):
    packet, media = packet_and_media(tmp_path)
    oa.responses = [openai_response(text="", output=[openai_tool_call("c1", "nope", (0.0,)),
                                                      openai_tool_call("c2", "round_02", (-2.0, 0.0)),
                                                      openai_tool_call("c3", "round_02", (0.0,))]), openai_response()]
    CoachClient(CoachConfig(frames_mode="tool", max_tool_frames=1), None).report(packet, media, None)
    outs = [i["output"] for i in oa.calls[1]["input"] if i.get("type") == "function_call_output"]
    assert "No frames available" in outs[0]  # unknown clip
    assert "1 frame(s)" in outs[1]  # asked for 2, the cap allows 1
    assert "budget" in outs[2]  # nothing left


def test_a_model_that_never_stops_asking_for_frames_gives_up(oa, tmp_path):
    packet, media = packet_and_media(tmp_path)
    oa.responses = [openai_response(text="", output=[openai_tool_call()])]
    with pytest.raises(CoachError, match="kept asking"):
        CoachClient(CoachConfig(frames_mode="tool"), None).report(packet, media, None)
    assert len(oa.calls) == 5


def test_media_frame_source_picks_the_nearest_keyframe(tmp_path):
    packet, media = packet_and_media(tmp_path)
    src = MediaFrameSource(media)
    got = src.get_frames("round_02", [-1.9, -0.1, 5.0])
    assert [t for t, _ in got] == [-2.0, 0.0]  # 5.0 snaps to 0.0 again: no duplicates
    assert src.get_frames("round_09", [0.0]) == []


# -- caching ---------------------------------------------------------------------------------


def test_a_repeated_identical_request_reports_cache_reads(oa, tmp_path, log):
    packet, media = packet_and_media(tmp_path)
    oa.responses = [openai_response(usage=openai_usage(5_000, 100, written=4_096)),
                    openai_response(usage=openai_usage(5_000, 100, cached=4_096))]
    c = CoachClient(CoachConfig(), log)
    c.report(packet, media, None)
    c.report(packet, media, None)
    a, b = oa.calls
    assert a == b  # byte-identical request: the precondition for a cache hit
    first, second = jsonl(log)
    assert first["cache_read_tokens"] == 0 and first["cache_write_short_tokens"] == 4_096
    assert second["cache_read_tokens"] == 4_096 and second["cost_usd"] < first["cost_usd"]


def test_anthropic_prefix_is_identical_between_turns(an, tmp_path):
    packet, media = packet_and_media(tmp_path)
    c = CoachClient(CoachConfig(provider="anthropic"), None)
    c.report(packet, media, None)
    c.report(packet, media, None)
    assert an.calls[0]["system"] == an.calls[1]["system"] and an.calls[0]["messages"] == an.calls[1]["messages"]


# -- follow-up ---------------------------------------------------------------------------------


def test_followup_extends_the_conversation_without_resending_the_schema_of_the_report(oa, tmp_path, log):
    packet, media = packet_and_media(tmp_path)
    c = CoachClient(CoachConfig(), log)
    res = c.report(packet, media, None)
    oa.responses = [openai_response(text=json.dumps({"answer": "Hold the angle.", "clip_id": "round_02", "t_s": -2.0}),
                                    output=[NS(type="message", role="assistant", content=[])])]
    fu = c.followup(res.conversation, "What should I do on that peek?")
    req = oa.calls[-1]
    assert req["text"]["format"]["name"] == "coach_followup"
    assert req["input"][0] == oa.calls[0]["input"][0]  # the report's first message is replayed untouched
    assert req["input"][-1]["content"][0]["text"] == "What should I do on that peek?"
    assert (fu.answer, fu.clip_id, fu.t_s) == ("Hold the angle.", "round_02", -2.0)
    assert [r["purpose"] for r in jsonl(log)] == ["report", "followup"]
    assert len(fu.conversation.messages) == len(res.conversation.messages) + 2


# -- keys never leak ---------------------------------------------------------------------------


def test_keys_come_from_the_environment_and_are_not_in_repr(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", OPENAI_KEY)
    c = resolve("openai")
    assert c.api_key == OPENAI_KEY and OPENAI_KEY not in repr(c) and c.env_var == "OPENAI_API_KEY"
    monkeypatch.setenv("OPENAI_API_KEY", "   ")
    with pytest.raises(CoachError):
        resolve("openai")


def test_no_key_appears_in_logs_rows_or_errors(oa, an, tmp_path, log, caplog):
    import httpx

    resp = httpx.Response(401, request=httpx.Request("POST", "https://api.openai.com/v1/responses"))
    oa.error = openai.AuthenticationError(f"Incorrect API key provided: {OPENAI_KEY}", response=resp, body=None)
    packet, media = packet_and_media(tmp_path)
    caplog.set_level(logging.DEBUG)
    logs.install("valcoach")
    with pytest.raises(CoachError) as e:
        CoachClient(CoachConfig(), log).report(packet, media, None)
    logging.getLogger("valcoach").warning("failing with %s", OPENAI_KEY)
    blob = str(e.value) + log.jsonl_path.read_text(encoding="utf-8") + json.dumps(rows(log)) + caplog.text
    assert "SECRETSECRET" not in blob and OPENAI_KEY not in blob and logs.REDACTED in blob
    oa.error = None
    oa.responses = [openai_response()]
    CoachClient(CoachConfig(), log).report(packet, media, None)
    an.messages_list = [anthropic_message()]
    CoachClient(CoachConfig(provider="anthropic"), log).report(packet, media, None)
    everything = log.jsonl_path.read_text(encoding="utf-8") + json.dumps(rows(log))
    assert "SECRETSECRET" not in everything


def test_redact_patterns():
    assert logs.redact(f"x {OPENAI_KEY} y {ANTHROPIC_KEY} Bearer abcdefghijklmnopqrstuv") == \
        f"x {logs.REDACTED} y {logs.REDACTED} {logs.REDACTED}"
    assert logs.redact("skeleton sk-short") == "skeleton sk-short"


def test_the_source_never_writes_or_hardcodes_a_key():
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "src" / "valcoach" / "coach"
    for f in src.rglob("*.py"):
        text = f.read_text(encoding="utf-8")
        assert "sk-" not in text.replace("sk-ant", "") or f.name == "keys.py", f

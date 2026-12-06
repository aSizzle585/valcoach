"""The dev-only spend ledger and the Phase 1 live script, exercised offline with fake SDK clients.

Nothing here calls the network. It proves the budget caps hold, that the script records fixtures once
(and skips them next time), and that a recorded fixture replays through CoachClient with the real SDK types.
"""

import json
import sys
from pathlib import Path

import anthropic
import openai
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import api_ledger as ledger  # noqa: E402
import live_fixtures as fx  # noqa: E402
import live_phase1 as live  # noqa: E402

from fakes import FakeAnthropic, FakeOpenAI, REPORT  # noqa: E402
from valcoach.coach.client import CoachClient  # noqa: E402
from valcoach.config import CoachConfig  # noqa: E402


@pytest.fixture
def led(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "LEDGER", tmp_path / "api_spend.csv")
    return ledger


def test_caps_phase_total_and_release_reserve(led):
    led.add("1", "openai", "m", 0.45)
    led.check("1", 0.05)  # exactly at the cap is fine
    with pytest.raises(led.LedgerLimit, match="Phase 1"):
        led.check("1", 0.06)
    led.check("2", 0.50)
    led.add("2", "openai", "m", 0.50)
    led.add("3", "openai", "m", 0.50)
    led.add("4", "openai", "m", 0.50)
    led.add("5", "openai", "m", 0.50)
    led.add("6", "openai", "m", 0.50)  # dev total is now 2.95
    with pytest.raises(led.LedgerLimit, match="3.00"):
        led.check("7", 0.10)
    led.check("8", 1.90)  # the reserve is separate from the $3 development cap...
    led.add("8", "openai", "m", 1.90)
    with pytest.raises(led.LedgerLimit, match="release"):
        led.check("8", 0.20)
    assert led.dev_total() == pytest.approx(2.95) and "phase 8" in led.summary()


def test_ledger_rows_hold_numbers_not_prompts(led):
    led.add("1", "openai", "gpt-6-luna", 0.001234, "x" * 500, input_tokens=10, output_tokens=2)
    r = led.rows()[0]
    assert r["cost_usd"] == "0.001234" and len(r["note"]) == 120 and r["input_tokens"] == "10"
    assert list(r) == ledger.FIELDS


def _fake_match(tmp_path):
    m = tmp_path / "match"
    (m / "frames").mkdir(parents=True)
    media = {"1": {"frames": []}}
    for o in (-2.0, 0.0):
        Image.new("RGB", (1280, 720), "gray").save(m / "frames" / f"f{o:+g}.jpg")
        media["1"]["frames"].append({"path": f"frames/f{o:+g}.jpg", "offset_s": o})
    (m / "media.json").write_text(json.dumps(media))
    (m / "packet.json").write_text(json.dumps({"match": {}, "rounds_overview": [], "highlights": [],
                                               "flagged_rounds": [{"round": 2}]}))
    return m


def _real_openai_response(text=json.dumps(REPORT), cached=0, written=0, calls=None):
    from openai.types.responses import Response

    out = calls or [{"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
                     "content": [{"type": "output_text", "text": text, "annotations": []}]}]
    return Response.model_validate({
        "id": "resp_real", "created_at": 0, "model": "gpt-6-luna", "object": "response", "output": out,
        "parallel_tool_calls": True, "tool_choice": "auto", "tools": [], "status": "completed",
        "text": {"format": {"type": "json_schema", "name": "coach_report", "schema": {"type": "object"}, "strict": True}},
        "usage": {"input_tokens": 3000, "output_tokens": 400, "total_tokens": 3400,
                  "input_tokens_details": {"cached_tokens": cached, "cache_write_tokens": written},
                  "output_tokens_details": {"reasoning_tokens": 100}}})


@pytest.fixture
def sandbox(tmp_path, monkeypatch, led):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-0123456789abcdef")
    monkeypatch.setattr(fx, "FIXTURE_DIR", tmp_path / "fixtures")
    monkeypatch.setattr(live, "MATCH", _fake_match(tmp_path))
    monkeypatch.setattr(live, "DB_PATH", tmp_path / "v.db")
    monkeypatch.setattr(live, "JSONL_PATH", tmp_path / "logs" / "api_calls.jsonl")
    monkeypatch.setattr(sys, "argv", ["live_phase1.py"])
    FakeOpenAI.reset()
    monkeypatch.setattr(openai, "OpenAI", FakeOpenAI)
    return tmp_path


def test_live_script_end_to_end_records_fixtures_once_and_ledgers_every_call(sandbox, led, capsys):
    tool = {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "get_frames", "status": "completed",
            "arguments": json.dumps({"clip_id": "round_02", "t_s": [-2.0]})}
    FakeOpenAI.responses = [
        _real_openai_response(calls=[tool]), _real_openai_response(),            # strict_plus_tool
        _real_openai_response(calls=[tool]), _real_openai_response(),            # tool_reasoning
        _real_openai_response(written=2048), _real_openai_response(cached=2048),  # cache_repeat
        _real_openai_response(written=2048),                                      # cache_long
        _real_openai_response(written=2048), _real_openai_response(cached=2048),  # v01_postgame
    ]
    assert live.main() == 0
    names = sorted(p.name for p in fx.FIXTURE_DIR.glob("*.json"))
    assert names == ["cache_long.openai.json", "cache_repeat.openai.json", "image_tokens.openai.json", "strict_plus_tool.openai.json",
                     "tool_reasoning.openai.json", "v01_postgame.openai.json"]
    rows = led.rows()
    assert len(rows) == 2 + 9  # two free image-count rows, then one row per report call (tool round trip = 2)
    assert all(float(r["cost_usd"]) < 0.01 for r in rows)  # cheapest model, tiny inputs
    assert all(r["model"] in ("gpt-6.2-sol", "gpt-6-luna") for r in rows)
    # smallest inputs: the frames the script sends are 640x360
    sent = [c for c in FakeOpenAI.calls if c.get("input")]
    assert sent and all("model" in c and c["model"] == "gpt-6-luna" for c in sent)

    n_calls = len(FakeOpenAI.calls)
    assert live.main() == 0  # second run: everything is already recorded, so nothing is called or charged
    assert len(FakeOpenAI.calls) == n_calls and len(led.rows()) == len(rows)
    assert "already recorded" in capsys.readouterr().out


def test_live_script_stops_at_the_phase_cap_before_calling(sandbox, led, capsys):
    led.add("1", "openai", "m", 0.499)
    FakeOpenAI.responses = [_real_openai_response()]
    assert live.main() == 3  # image_tokens is free (count endpoints) so it runs, then the first priced one stops
    assert [c for c in FakeOpenAI.calls if c.get("input")] == []
    assert "STOP (budget)" in capsys.readouterr().out


def test_live_script_refuses_without_the_right_key(sandbox, monkeypatch, capsys):
    monkeypatch.delenv("OPENAI_API_KEY")
    assert live.main() == 2 and FakeOpenAI.calls == []


def test_recorded_fixtures_replay_through_the_client_with_real_sdk_types(sandbox):
    """A fixture is the raw SDK response: loading it gives the real type, and the client reads it."""
    resp = _real_openai_response(cached=1024, written=512)
    dumped = fx.dump_openai(resp)
    assert dumped["id"] == "resp_FIXTURE"
    fx.save("sample", "openai", "gpt-6-luna", "unit", [dumped])
    (rec,) = [f for f in fx.load_all() if f["note"] == "unit"]
    FakeOpenAI.reset(fx.load_openai(rec["responses"][0]))
    packet = json.loads((live.MATCH / "packet.json").read_text())
    res = CoachClient(CoachConfig(model=rec["model"]), None).report(packet, {}, None)
    u = res.usage
    assert (u.cache_read_tokens, u.cache_write_short_tokens, u.input_tokens) == (1024, 512, 3000 - 1024 - 512)
    assert u.reasoning_tokens == 100 and res.cost_usd == pytest.approx(
        (1464 * 0.10 + 1024 * 0.01 + 512 * 0.125 + 400 * 0.5) / 1e6)


def test_anthropic_fixture_roundtrip():
    from anthropic.types.beta import BetaMessage

    msg = BetaMessage.model_validate({
        "id": "msg_real", "type": "message", "role": "assistant", "model": "claude-haiku-5-5", "stop_reason": "end_turn",
        "stop_sequence": None, "content": [{"type": "text", "text": json.dumps(REPORT)}],
        "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 3, "cache_creation_input_tokens": 0}})
    d = fx.dump_anthropic(msg)
    assert d["id"] == "msg_FIXTURE" and fx.load_anthropic(d).usage.cache_read_input_tokens == 3


def _recorded_live_fixtures():
    real = ROOT / "tests" / "fixtures" / "live"
    return sorted(real.glob("*.json")) if real.exists() else []


@pytest.mark.skipif(not _recorded_live_fixtures(), reason="no live responses recorded yet (tools/live_phase1.py)")
@pytest.mark.parametrize("path", _recorded_live_fixtures(), ids=lambda p: p.name)
def test_every_recorded_live_response_normalizes_consistently(path):
    from valcoach.coach.pricing import usage_anthropic, usage_openai

    data = json.loads(path.read_text(encoding="utf-8"))
    for d in data["responses"]:
        if data["provider"] == "openai":
            r = fx.load_openai(d)
            u = usage_openai(r.usage)
            assert u.total_input == r.usage.input_tokens
        else:
            r = fx.load_anthropic(d)
            u = usage_anthropic(r.usage)
            assert u.total_input == r.usage.input_tokens + (r.usage.cache_read_input_tokens or 0) + (r.usage.cache_creation_input_tokens or 0)
        assert u.output_tokens == r.usage.output_tokens


@pytest.mark.parametrize("name", ["strict_plus_tool", "tool_reasoning"])
def test_the_recorded_tool_round_trip_replays_through_the_client(name, tmp_path, monkeypatch):
    """The real OpenAI function_call (+ reasoning) items go through our loop and come back as a report."""
    from fakes import packet_and_media

    path = ROOT / f"tests/fixtures/live/{name}.openai.json"
    if not path.exists():
        pytest.skip("not recorded")
    rec = json.loads(path.read_text(encoding="utf-8"))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-0123456789abcdef")
    monkeypatch.setattr(openai, "OpenAI", FakeOpenAI)
    FakeOpenAI.reset(*[fx.load_openai(d) for d in rec["responses"]])
    packet, media = packet_and_media(tmp_path)
    res = CoachClient(CoachConfig(model=rec["model"], frames_mode="tool"), None).report(packet, media, None)
    assert res.calls == len(rec["responses"]) == rec["tool_round_trips"] + 1
    second_input = FakeOpenAI.calls[1]["input"]
    assert [i.get("type") for i in second_input if i.get("type") == "function_call_output"] == ["function_call_output"]
    if "reasoning" in rec.get("first_turn_items", []):  # replayed with store=False: encrypted content goes back
        reasoning = [i for i in second_input if i.get("type") == "reasoning"]
        assert reasoning and reasoning[0].get("encrypted_content")
    assert res.report.match_summary and res.usage.output_tokens > 0

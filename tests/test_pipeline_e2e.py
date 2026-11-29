"""End-to-end: synthetic match + synthetic video -> clips, frames, packet, HTML. No network, no AI."""

import json
import subprocess

import pytest
from conftest import GAME_START, ME, kill, make_match, round_

from valcoach.media.clips import FFmpegMissing, find_ffmpeg
from valcoach.pipeline import Pipeline
from valcoach.riot.assets import Assets


@pytest.fixture
def ffmpeg():
    try:
        return find_ffmpeg()
    except FFmpegMissing:
        pytest.skip("ffmpeg not installed")


def test_pipeline_cuts_clips_and_renders_report(cfg, ffmpeg, tmp_path, monkeypatch, capsys):
    ff, _ = ffmpeg
    video = tmp_path / "rec.mp4"
    subprocess.run(
        [ff, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=30", "-t", "120",
         "-c:v", "libx264", "-g", "30", "-pix_fmt", "yuv420p", str(video)],
        check=True,
    )
    # Two bad rounds; your deaths at game time 40s and 85s. Video starts 5s before the game.
    rounds = [
        round_(0, "Red", [kill(10_000, "e1", ME, game_ms=40_000), kill(20_000, "e2", "a1", game_ms=50_000)]),
        round_(1, "Red", [kill(8_000, "e3", ME, game_ms=85_000), kill(15_000, "e2", "a2", game_ms=92_000)]),
        round_(2, "Blue", [kill(30_000, ME, "e1", game_ms=110_000)], damage={ME: [("e1", 150)]}),
    ]
    mdir = cfg.match_dir("match-1")
    mdir.mkdir(parents=True)
    (mdir / "match.json").write_text(json.dumps(make_match(rounds)))
    (mdir / "meta.json").write_text(json.dumps({"puuid": ME}))
    monkeypatch.setattr(Assets, "load", classmethod(lambda cls, *a, **k: cls.empty()))

    import anthropic
    import openai

    def no_api(*a, **k):
        raise RuntimeError("no network in tests")

    monkeypatch.setattr(anthropic, "Anthropic", no_api)
    monkeypatch.setattr(openai, "OpenAI", no_api)

    html = Pipeline(cfg).analyze("match-1", video=video, video_start_ms=GAME_START - 5_000, offset_ms=0, dry_run=True)

    media = json.loads((mdir / "media.json").read_text())
    assert set(media) == {"0", "1"}
    for n, rm in media.items():
        assert (mdir / rm["clip"]).stat().st_size > 0
        assert len(rm["frames"]) == len(cfg.media.keyframe_offsets)
        for f in rm["frames"]:
            assert (mdir / f["path"]).stat().st_size > 0

    packet = json.loads((mdir / "packet.json").read_text())
    assert [fr["round"] for fr in packet["flagged_rounds"]] == [1, 2]
    page = html.read_text(encoding="utf-8")
    assert "clips/round_01.mp4" in page and "frames/round_02_-8.0s.jpg" in page
    assert "RealName" not in page
    assert video.exists()  # user-provided videos are never deleted
    out = capsys.readouterr().out
    assert "Dry run:" in out and "rough estimate" in out


def test_report_escapes_model_text(cfg, tmp_path):
    from valcoach.report.html import render_report

    mdir = tmp_path / "m"
    mdir.mkdir()
    packet = {
        "match": {"map": "Ascent", "result": "Loss 5-13", "your_agent": "Jett", "mode": "competitive",
                  "your_kda": "10/15/3", "your_adr": 120},
        "flagged_rounds": [{"round": 3, "side": "attack", "result": "Lost", "detector_reasons": ["<b>x</b>"],
                            "timeline": []}],
        "rounds_overview": ["R1"], "highlights": [],
    }
    report = {"match_summary": "<script>alert(1)</script>", "focus_for_next_match": "f", "top_habits": [],
              "economy_review": "e", "positives": [], "rounds": []}
    (mdir / "packet.json").write_text(json.dumps(packet))
    (mdir / "report.json").write_text(json.dumps(report))
    page = render_report(mdir).read_text(encoding="utf-8")
    assert "<script>" not in page and "&lt;script&gt;" in page and "&lt;b&gt;" in page

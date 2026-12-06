"""hud/sources.py and `valcoach replay` on small synthetic recordings (ffmpeg, no game)."""

from __future__ import annotations

import json
import subprocess

import pytest

from valcoach.core import ffmpeg as ffm
from valcoach.events.replay import replay
from valcoach.hud.layout import Layout
from valcoach.hud.sources import archive_views, session_recordings, video_views
from valcoach.recorder.settings import HUD_REGIONS
from valcoach.recorder.tap import crop_box

SCREEN = (640, 360)


@pytest.fixture(scope="module")
def ff():
    try:
        f = ffm.resolve()
    except ffm.FFmpegMissing:
        pytest.skip("ffmpeg not installed")
    if f.ffprobe is None:
        pytest.skip("ffprobe not installed")
    return f


@pytest.fixture(scope="module")
def session(ff, tmp_path_factory):
    """A record_matches-style session: 4 titled native crops at 4 fps, 3 s in two segments."""
    d = tmp_path_factory.mktemp("session")
    W, H = SCREEN
    boxes = {n: crop_box(n, f, W, H) for n, f in HUD_REGIONS.items()}
    parts = [f"testsrc2=s={W}x{H}:r=4,split={len(boxes)}" + "".join(f"[s{k}]" for k in range(len(boxes)))]
    for k, b in enumerate(boxes.values()):
        parts.append(f"[s{k}]crop={b.w}:{b.h}:{b.x}:{b.y},format=yuv420p[c{k}]")
    cmd = [str(ff.ffmpeg), "-hide_banner", "-loglevel", "error", "-filter_complex", ";".join(parts)]
    for k, name in enumerate(boxes):
        cmd += ["-map", f"[c{k}]", f"-c:v:{k}", "libx264", f"-g:v:{k}", "4", f"-metadata:s:v:{k}", f"title={name}"]
    cmd += ["-t", "3", "-f", "segment", "-segment_time", "2", "-reset_timestamps", "1", str(d / "hud_00_%03d.mkv")]
    subprocess.run(cmd, check=True)
    (d / "session.json").write_text(json.dumps({
        "started_epoch_ms": 1_000_000, "screen": list(SCREEN), "hud_fps": 4, "regions": HUD_REGIONS,
        "recordings": [{"index": 0, "started_epoch_ms": 1_000_000}]}))
    return d, boxes


def test_session_archive_decodes_every_region_in_lockstep(ff, session):
    d, boxes = session
    recs = session_recordings(d)
    assert len(recs) == 1 and len(recs[0].files) == 2 and recs[0].screen == SCREEN
    views = list(archive_views(recs[0], ff=ff))
    assert len(views) == 12                                   # 3 s at 4 fps across both segments
    assert [v.t for v in views] == [i / 4 for i in range(12)]
    for name, b in boxes.items():
        assert views[0].crops[name].shape == (b.h, b.w, 3)
        assert views[0].origins[name] == (b.x, b.y)
    only_top = list(archive_views(recs[0], regions=["top"], ff=ff, start_s=1.0))
    assert set(only_top[0].crops) == {"top"} and only_top[0].index == 4 and len(only_top) == 8


def test_video_source_samples_at_the_hud_rate_and_cuts_the_regions(ff, tmp_path):
    video = tmp_path / "v.mp4"
    subprocess.run([str(ff.ffmpeg), "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc2=s=640x360:r=30", "-t", "2", "-pix_fmt", "yuv420p", str(video)], check=True)
    views = list(video_views(video, ff=ff))
    assert len(views) == 8 and views[1].t == 0.25
    lay = Layout.default(SCREEN)
    b = crop_box("bottom", lay.capture_regions()["bottom"], *SCREEN)
    assert views[0].crops["bottom"].shape == (b.h, b.w, 3) and b.w == 640 and views[0].layout == lay
    assert views[0].origins["bottom"] == (b.x, b.y)


def test_replay_writes_events_for_a_session(ff, session, tmp_path):
    d, _ = session
    res = replay(d, tmp_path / "out", ff=ff)
    data = json.loads((tmp_path / "out" / "events.json").read_text())
    assert res["frames"] == 12 and data["recordings"][0]["frames"] == 12
    assert data["recordings"][0]["layout"]["screen"] == list(SCREEN)
    assert data["recordings"][0]["counts"] == {}              # a test pattern has no rounds
    assert len(data["recordings"][0]["ticks"]) == 3


def test_replay_refuses_what_it_cannot_read(tmp_path, ff):
    with pytest.raises(FileNotFoundError):
        replay(tmp_path / "missing", tmp_path / "out", ff=ff)

"""The recorder end to end on synthetic video (ffmpeg testsrc/geq + libx264): no screen, GPU or game.

The "coords" pattern makes pixel (x, y) of source frame N equal to (R, G, B) = (x, y, N) mod 256,
so the tests can check that HUD crops are cut from the right place at native size, and that tap
frame n is exactly source frame n * fps / 4 (the shared clock).
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from valcoach.core import ffmpeg as ffm
from valcoach.core.gate import LiveMatchError, State, gate
from valcoach.recorder import Recorder, RecorderSettings, encoders, export_window, read_manifest
from valcoach.recorder.tap import crop_boxes

FPS = 20
SETTINGS = RecorderSettings(backend="synthetic", fps=FPS, segment_seconds=1, buffer_seconds=3,
                            archive_segment_seconds=2, synthetic_pattern="coords", synthetic_size=(256, 144))


@pytest.fixture(scope="module")
def ff():
    try:
        f = ffm.resolve()
    except ffm.FFmpegMissing:
        pytest.skip("ffmpeg not installed")
    if f.ffprobe is None:
        pytest.skip("ffprobe not installed")
    return f


@pytest.fixture(scope="module", params=["full", "crop"])
def session(ff, tmp_path_factory, request):
    """One 8 s recording per HUD capture mode; a kill at ~4.5 s protects [kill-1.5, kill+1.5] while
    recording continues."""
    root = tmp_path_factory.mktemp("rec")
    rec = Recorder(SETTINGS.with_(hud_capture=request.param), root=root / "buffer", log_dir=root / "logs", ffmpeg=ff,
                   encoders_available=["libx264"], hud_queue_size=1000)
    spans, oldest_lag = [], []
    rec.start()
    deadline = time.monotonic() + 8.0
    kill_t, prot = None, None
    while time.monotonic() < deadline:
        time.sleep(0.25)
        snap = rec.ring.snapshot()
        spans.append(snap["span_s"])
        if rec.ring.segments:
            oldest = min(s.start for s in rec.ring.segments.values())
            oldest_lag.append(rec.ring.newest_end - oldest)
        if prot is None and rec.now() - rec.started_at > 4.5:
            kill_t = rec.now()
            prot = rec.protect(kill_t - 1.5, kill_t + 1.5, root / "match" / "retained", label="kill")
    rec.stop()
    frames = list(rec.hud.queue)
    return {"rec": rec, "root": root, "spans": spans, "lag": oldest_lag, "kill_t": kill_t, "prot": prot,
            "frames": frames, "ff": ff}


def test_segments_are_monotonic_and_pruned_on_time(session):
    rec = session["rec"]
    st = rec.status()
    assert st["encoder"] == "libx264" and st["runs"] == 1 and not st["video"]["gaps"]
    assert st["video"]["pruned"] >= 1
    # The ring never held more than buffer + one segment of complete video.
    assert max(session["spans"]) <= SETTINGS.buffer_seconds + SETTINGS.segment_seconds + 0.01
    assert max(session["lag"]) <= SETTINGS.buffer_seconds + SETTINGS.segment_seconds + 0.01
    names = sorted(f.name for f in (session["root"] / "buffer" / "video").glob("seg_*.ts"))
    idx = [int(n[4:13]) for n in names]
    assert idx == list(range(idx[0], idx[0] + len(idx)))
    durations = [s.duration for s in rec.ring.segments.values()]
    assert all(abs(d - 1.0) < 0.06 for d in durations[:-1])  # the last one may be cut short by stop
    assert not list((session["root"] / "buffer" / "video").glob("*.csv"))  # run lists cleaned up


def test_protected_segments_are_moved_out_and_playable(session):
    prot, root, ff = session["prot"], session["root"], session["ff"]
    assert prot.done and not prot.missing and len(prot.taken) >= 3
    retained = root / "match" / "retained"
    rows = read_manifest(retained)
    assert [r["index"] for r in rows] == sorted(prot.taken)
    for r in rows:
        f = retained / r["file"]
        assert f.stat().st_nlink == 1                                   # moved/copied, never linked
        assert not (root / "buffer" / "video" / r["file"]).exists()      # out of the ring
        info = ffm.probe_streams(ff.ffprobe, f)
        assert info and info[0]["codec_name"] == "h264" and int(info[0]["nb_read_frames"]) > 0
    assert rows[0]["start"] <= session["kill_t"] - 1.5 and rows[-1]["end"] >= session["kill_t"] + 1.5


def test_hud_tap_is_native_and_on_the_shared_clock(session):
    frames = session["frames"]
    assert len(frames) >= 20 and session["rec"].status()["tap_dropped"] == 0
    boxes = {b.name: b for b in crop_boxes(SETTINGS.regions, SETTINGS.tap_regions, 256, 144)}
    for f in frames:
        for name, crop in f.crops.items():
            b = boxes[name]
            assert crop.shape == (b.h, b.w, 3)
            blue, green, red = (int(v) for v in crop[0, 0])
            assert (red, green) == (b.x, b.y)                    # cut from the right place
            assert blue == (f.index * FPS // SETTINGS.hud_fps) % 256  # frame n is source frame 5n
    # Once the clock offset has settled (start-up latency, a few seconds), tap frames are exactly
    # 1/4 s apart and video segment k starts at the same instant as tap frame 4k (one clock).
    settled = [f for f in frames if f.index >= 20]
    last = settled[-1]
    assert all(abs((last.t - f.t) - (last.index - f.index) / 4) < 0.01 for f in settled)
    by_index = {f.index: f for f in frames}
    segs = [s for s in session["rec"].ring.segments.values() if 4 * s.index in by_index and s.index >= 5]
    assert segs
    for s in segs:
        assert abs(s.start - by_index[4 * s.index].t) < 0.05


def test_hud_archive_holds_every_region_at_4fps(session):
    ff, root = session["ff"], session["root"]
    mkv = sorted((root / "buffer" / "hud").glob("hud_*.mkv"))
    assert mkv
    info = ffm.probe_streams(ff.ffprobe, mkv[0])
    assert [s["tags"]["title"] for s in info] == list(SETTINGS.archive_regions)
    boxes = crop_boxes(SETTINGS.regions, SETTINGS.archive_regions, 256, 144)
    assert [(s["width"], s["height"]) for s in info] == [(b.w, b.h) for b in boxes]
    assert all(abs(int(s["nb_read_frames"]) - 8) <= 1 for s in info)  # 2 s segments at 4 fps


def test_export_cuts_a_clip_by_stream_copy(session, tmp_path):
    ff, kill_t = session["ff"], session["kill_t"]
    retained = session["root"] / "match" / "retained"
    out = tmp_path / "clips" / "kill.mp4"
    res = export_window(retained, kill_t - 1.2, kill_t + 1.2, out, ff=ff)
    assert res["t0"] <= kill_t - 1.2 < res["t0"] + 1.0         # starts on the keyframe before
    info = ffm.probe_streams(ff.ffprobe, out)
    assert info[0]["codec_name"] == "h264"
    assert info[0]["duration"] == pytest.approx(res["duration"], abs=0.12)
    assert abs(int(info[0]["nb_read_frames"]) - res["duration"] * FPS) <= 3
    assert not list(out.parent.glob("*.concat.txt"))


def test_export_waits_for_the_match_to_end(session, tmp_path):
    gate.set(State.LIVE)
    with pytest.raises(LiveMatchError):
        export_window(session["root"] / "match" / "retained", 0, 1, tmp_path / "x.mp4", ff=session["ff"])
    assert not (tmp_path / "x.mp4").exists()


def test_supervisor_restarts_ffmpeg_and_records_the_gap(ff, tmp_path):
    s = SETTINGS.with_(hud_archive=False)
    rec = Recorder(s, root=tmp_path / "buffer", log_dir=tmp_path / "logs", ffmpeg=ff, encoders_available=["libx264"])
    rec.start()
    time.sleep(2.6)
    rec._run.proc.kill()  # simulate a crash after a couple of segments
    time.sleep(4.0)
    rec.stop()
    st = rec.status()
    assert st["runs"] == 2 and st["restarts"] == 1
    gaps = st["video"]["gaps"]
    assert len(gaps) == 1 and gaps[0]["end"] > gaps[0]["start"] and "run 2" in gaps[0]["reason"]
    runs = {seg.run for seg in rec.ring.segments.values()}
    assert 2 in runs
    idx = sorted([*rec.ring.segments, *range(0)])
    assert len(idx) == len(set(idx))
    second = [i for i, seg in rec.ring.segments.items() if seg.run == 2]
    first_run_max = rec.runs[0]["segments"]
    assert min(second) >= first_run_max  # names keep increasing across the restart


def test_encoder_that_fails_at_start_falls_back(ff, tmp_path, monkeypatch):
    real = encoders.video_args

    def args(enc, cq, gop):
        return ["-c:v", "no_such_encoder"] if enc == "h264_broken" else real(enc, cq, gop)

    monkeypatch.setattr(encoders, "video_args", args)
    s = SETTINGS.with_(hud_archive=False, hud_tap=False)
    rec = Recorder(s, root=tmp_path / "buffer", log_dir=tmp_path / "logs", ffmpeg=ff,
                   encoders_available=["h264_broken", "libx264"])
    rec.start()
    time.sleep(3.5)
    rec.stop()
    st = rec.status()
    assert rec.runs[0]["encoder"] == "h264_broken" and rec.runs[0]["exit_code"] != 0
    assert st["encoder"] == "libx264" and st["video"]["segments"] >= 1
    assert "no_such_encoder" in (tmp_path / "logs" / "recorder_ffmpeg.log").read_text(errors="replace")


def test_real_probe_finds_the_software_encoder(ff):
    assert "libx264" in encoders.probe(ff.ffmpeg, order=("libx264",))


def test_recorder_never_prints():
    """R2: nothing appears on screen during a match; the recorder only logs to files."""
    src = Path(__file__).resolve().parents[1] / "src" / "valcoach" / "recorder"
    for f in src.glob("*.py"):
        assert "print(" not in f.read_text(encoding="utf-8"), f.name

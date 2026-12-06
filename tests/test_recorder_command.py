"""The ffmpeg command builder, encoder probe/fallback order and HUD tap packing (pure, no processes)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from valcoach.recorder import PRESETS, RecorderSettings, command, encoders
from valcoach.recorder.tap import Box, crop_box, pack, split

FF = Path("ffmpeg.exe")
SCREEN = (2560, 1440)


def build(s: RecorderSettings, enc: str | None = "h264_nvenc", tmp=Path("buf"), **kw):
    return command.build(FF, s, SCREEN, enc if s.encode else None, tmp / "video", tmp / "hud", **kw)


def graph(plan) -> str:
    return plan.argv[plan.argv.index("-filter_complex") + 1]


def test_dda_nvenc_records_native_and_taps_native_hud_crops():
    plan = build(PRESETS["dda-1440p60-cq23"], video_start=42, archive_start=7, list_suffix="_r0003")
    g, a = graph(plan), plan.argv
    assert g.startswith("ddagrab=output_idx=0:framerate=60:draw_mouse=0,split=2[rec0][hud0]")
    assert "[rec0]null[rec]" in g                        # GPU frames go straight to NVENC
    assert "[hud0]fps=4:round=up,hwdownload,format=bgra,split=6" in g
    assert "crop=1520:146:520:0" in g and "crop=720:826:1840:106" in g   # native-size crops
    assert plan.out_size == SCREEN and plan.fps == 60
    assert a[a.index("-c:v") + 1] == "h264_nvenc" and a[a.index("-cq") + 1] == "23"
    assert a[a.index("-segment_start_number") + 1] == "42" and "-forced-idr" in a
    assert str(plan.video_list).endswith("video_r0003.csv") and str(Path("buf/video/seg_%09d.ts")) in a
    assert a[a.index("-segment_time") + 1] == "2"
    assert ["-map", "[tap]", "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1"] == a[a.index("[tap]") - 1:a.index("pipe:1") + 1]
    titles = [a[i + 1] for i, x in enumerate(a) if x.startswith("-metadata:s:v:")]
    assert titles == ["title=top", "title=killfeed", "title=minimap", "title=bottom"]
    assert a[a.index(str(Path("buf/hud/hud_%06d.mkv"))) - 1] == "0"   # reset_timestamps 0: one clock
    assert a[a.index("-filter_threads") + 1] == "1" and "-nostdin" not in a  # 'q' on stdin stops it


def test_wgc_downscale_happens_inside_the_capture_with_a_native_hud_capture():
    plan = build(PRESETS["wgc-1080p30-cq28"])
    g = graph(plan)
    assert g.count("gfxcapture=monitor_idx=0:capture_cursor=0") == 2
    assert "max_framerate=30:width=1920:height=1080:resize_mode=scale,fps=30[rec0]" in g
    assert "gfxcapture=monitor_idx=0:capture_cursor=0:max_framerate=4,fps=4[hud0]" in g
    assert "crop=1520:146:520:0" in g  # HUD crops still from the native 2560x1440 capture
    assert plan.out_size == (1920, 1080) and plan.fps == 30


def test_in_capture_hud_crops_copy_only_the_hud_and_archive_from_gpu_textures():
    plan = build(PRESETS["wgc-1080p30-cq28-hudcrop"])
    g = graph(plan)
    # The main capture plus one per HUD region; none of them copies the whole native screen.
    assert g.count("gfxcapture=") == 5 and "[hud0]" not in g
    assert ("gfxcapture=monitor_idx=0:capture_cursor=0:max_framerate=4:crop_left=1840:crop_top=106"
            ":crop_right=0:crop_bottom=508,fps=4,fps=4:round=up,split=2[c1t][c1a]") in g
    assert "crop_left=520:crop_top=0:crop_right=520:crop_bottom=1294" in g       # top, 1520x146
    assert "crop_left=0:crop_top=1252:crop_right=0:crop_bottom=0" in g           # bottom, 2560x188
    assert g.count("hwdownload") == 2                       # only the two tap crops leave the GPU
    assert "[c0t]hwdownload,format=bgra,format=bgr24[t0]" in g and "[c0a]null[a0]" in g
    assert "fps=4:round=up,null[a2]" in g                   # minimap: archive only, straight to NVENC
    assert "xstack=inputs=2" in g and plan.tap.width * plan.tap.height > 0
    assert [b.name for b in plan.archive_boxes] == ["top", "killfeed", "minimap", "bottom"]


def test_in_capture_hud_crops_download_for_encoders_that_cannot_take_gpu_frames():
    g = graph(build(PRESETS["wgc-1080p30-cq28-hudcrop"], enc="libx264"))
    assert g.count("hwdownload") == 1 + 2 + 4               # video + tap + archive
    g = graph(build(PRESETS["wgc-1080p30-cq28-hudcrop-taponly"]))
    assert g.count("gfxcapture=") == 3 and "[a0]" not in g
    g = graph(build(PRESETS["wgc-1080p30-cq28-hudcrop-2fps"]))
    assert "max_framerate=2:crop_left" in g and "fps=2:round=up" in g


def test_dda_cannot_downscale_on_the_gpu():
    with pytest.raises(ValueError, match="wgc"):
        build(RecorderSettings(backend="dda", height=1080))


def test_software_fallback_downloads_and_caps_at_1080p30():
    plan = build(RecorderSettings(backend="dda"), enc="libx264")
    g, a = graph(plan), plan.argv
    assert "framerate=30" in g and "[rec0]hwdownload,format=bgra,scale=1920:1080:flags=bilinear,format=yuv420p[rec]" in g
    assert plan.fps == 30 and plan.out_size == (1920, 1080)
    assert a[a.index("-threads") + 1] == str(encoders.SOFTWARE_THREADS)


def test_qsv_maps_gpu_frames_and_amf_takes_them_directly():
    assert "[rec0]hwmap=derive_device=qsv,format=qsv[rec]" in graph(build(RecorderSettings(), enc="h264_qsv"))
    assert "[rec0]null[rec]" in graph(build(RecorderSettings(), enc="h264_amf"))


def test_capture_only_discards_frames_without_encoding():
    plan = build(PRESETS["dda-capture-only"])
    assert plan.argv[-7:] == ["-c:v", "wrapped_avframe", "-fps_mode", "passthrough", "-f", "null", "-"]
    assert plan.tap is None and not plan.archive_boxes and plan.encoder is None
    assert "hwdownload" not in graph(plan)


def test_synthetic_source_is_paced_like_a_live_capture():
    s = RecorderSettings(backend="synthetic", fps=20, synthetic_pattern="coords")
    g = graph(command.build(FF, s, s.synthetic_size, "libx264", Path("v"), None))
    assert g.startswith("nullsrc=s=256x144:r=20,format=gbrp,geq=") and ",realtime,split=2" in g
    assert "hwdownload" not in g


def test_every_preset_builds():
    for name, s in PRESETS.items():
        plan = build(s)
        assert plan.argv[0] == str(FF), name


def test_settings_validation_of_the_hud_capture_mode():
    with pytest.raises(ValueError, match="wgc"):
        RecorderSettings(backend="dda", hud_capture="crop")
    with pytest.raises(ValueError, match="HUD capture"):
        RecorderSettings(hud_capture="window")


def test_settings_validation():
    with pytest.raises(ValueError):
        RecorderSettings(backend="obs")
    with pytest.raises(ValueError):
        RecorderSettings(fps=2)  # below the HUD rate
    with pytest.raises(ValueError):
        RecorderSettings(tap_regions=("scoreboard",))
    assert RecorderSettings().buffer_seconds == 240 and RecorderSettings().hud_fps == 4


# -- encoders ------------------------------------------------------------------------------------
def test_probe_keeps_working_encoders_in_fallback_order():
    seen = []

    def runner(args):
        enc = args[args.index("-c:v") + 1]
        seen.append(enc)
        return 0 if enc in ("h264_qsv", "libx264") else 1

    assert encoders.probe(FF, runner=runner) == ["h264_qsv", "libx264"]
    assert seen == ["h264_nvenc", "h264_amf", "h264_qsv", "libx264"]


def test_candidates_put_an_explicit_choice_first():
    avail = ["h264_nvenc", "h264_qsv", "libx264"]
    assert encoders.candidates("auto", avail) == avail
    assert encoders.candidates("libx264", avail) == ["libx264", "h264_nvenc", "h264_qsv"]


def test_quality_arguments_per_encoder():
    assert encoders.video_args("h264_amf", 25, 60)[:2] == ["-c:v", "h264_amf"]
    assert "-qp_p" in encoders.video_args("h264_amf", 25, 60)
    assert "-global_quality" in encoders.video_args("h264_qsv", 25, 60)
    assert encoders.archive_args("h264_nvenc", 2, 4)[:2] == ["-c:v:2", "h264_nvenc"]
    with pytest.raises(ValueError):
        encoders.video_args("vp9_whatever", 23, 60)


# -- tap packing ---------------------------------------------------------------------------------
def test_crop_boxes_are_even_and_scale_with_resolution():
    assert crop_box("top", (390 / 1920, 0.0, 1530 / 1920, 110 / 1080), 2560, 1440) == Box("top", 1520, 146, 520, 0)
    b = crop_box("top", (390 / 1920, 0.0, 1530 / 1920, 110 / 1080), 1920, 1080)
    assert (b.w, b.h, b.x, b.y) == (1140, 110, 390, 0)
    assert all(v % 2 == 0 for v in (b.w, b.h, b.x, b.y))


def test_pack_picks_the_smaller_frame_and_split_recovers_each_crop():
    boxes = [Box("top", 1520, 146, 520, 0), Box("killfeed", 720, 826, 1840, 106)]
    lay = pack(boxes)
    assert (lay.width, lay.height) == (1520, 972)  # a column (1.48 Mpx) beats a row (1.85 Mpx)
    assert lay.xstack_layout() == "0_0|0_146"
    frame = np.zeros((lay.height, lay.width, 3), np.uint8)
    frame[0:146, 0:1520] = (1, 2, 3)
    frame[146:972, 0:720] = (4, 5, 6)
    crops = split(frame.tobytes(), lay)
    assert crops["top"].shape == (146, 1520, 3) and (crops["top"] == (1, 2, 3)).all()
    assert crops["killfeed"].shape == (826, 720, 3) and (crops["killfeed"] == (4, 5, 6)).all()
    row = pack([Box("a", 10, 400, 0, 0), Box("b", 30, 300, 0, 0)])  # row 40x400 < column 30x700
    assert (row.width, row.height) == (40, 400) and row.xstack_layout() == "0_0|10_0"


def test_config_overrides_only_what_is_set():
    from valcoach.config import RecorderConfig
    from valcoach.recorder import DEFAULT

    assert RecorderConfig().to_settings() == DEFAULT
    s = RecorderConfig(backend="wgc", height=1080, cq=28).to_settings()
    assert (s.backend, s.height, s.cq, s.fps, s.buffer_seconds) == ("wgc", 1080, 28, DEFAULT.fps, DEFAULT.buffer_seconds)
    assert DEFAULT.hud_capture == "crop"
    # Desktop Duplication has no in-capture crop: choosing it falls back to the full HUD capture.
    d = RecorderConfig(backend="dda", height=0).to_settings()
    assert (d.backend, d.hud_capture) == ("dda", "full")


def test_a_failing_hud_consumer_never_stops_the_tap(caplog):
    import io
    import queue

    from valcoach.recorder.tap import TapReader

    lay = pack([Box("top", 4, 2, 0, 0)])
    stream = io.BytesIO(bytes(lay.frame_bytes) * 5)
    calls = []

    def bad(frame):
        calls.append(frame.index)
        raise RuntimeError("reader bug")

    r = TapReader(stream, lay, 1, 4, lambda i, rel: rel, queue.Queue(), on_frame=bad)
    r.run()
    assert calls == [0, 1, 2, 3, 4] and r.frames == 5 and r.errors == 5

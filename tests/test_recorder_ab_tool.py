"""tools/recorder_ab.py, offline: AFK-safe blocks, PresentMon parsing (QPC clock), out-of-Range checks,
HUD kick detection, and block-based phase comparison that skips discarded phases."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import recorder_ab as ab  # noqa: E402

FREQ = 10_000_000
HEADER = ("Application,ProcessID,SwapChainAddress,PresentRuntime,SyncInterval,PresentFlags,AllowsTearing,"
          "PresentMode,TimeInQPC,MsBetweenPresents,MsUntilDisplayed,MsCPUBusy,MsGPUBusy")
FLIP = "Hardware: Independent Flip"
REC = {"video_mb_min": 12.0, "archive_mb_min": 30.0, "tap_fps": 4.0, "tap_dropped": 0, "encoder": "h264_nvenc",
       "size": (1920, 1080), "fps": 30, "runs": 1, "gaps": 0, "error": None}
META = {"date": "d", "label": "uncapped", "screen": (2560, 1440), "encoders": ["h264_nvenc"], "phase_s": 30,
        "settle_s": 5, "rounds": 1, "presentmon": "pm", "run_dir": "x"}


def pm_lines(segments: list[tuple]) -> list[str]:
    """segments: (t0, t1, frametime_ms, present_mode, display_latency_ms[, gpu_busy_ms]) -> CSV rows."""
    lines = []
    for seg in segments:
        t0, t1, ft, mode, lat = seg[:5]
        gpu = seg[5] if len(seg) > 5 else ft * 0.6
        t = t0
        while t < t1:
            lines.append(f"VALORANT-Win64-Shipping.exe,1,0x1,DXGI,0,512,1,{mode},{int(t * FREQ)},{ft},{lat},0.5,{gpu}")
            t += ft / 1000
    return lines


def write_pm(path: Path, segments: list[tuple]) -> None:
    path.write_text("\ufeff" + "\n".join([HEADER, *pm_lines(segments)]) + "\n", encoding="utf-8")


def frames(segments: list[tuple], tmp_path: Path) -> ab.Frames:
    p = tmp_path / "pm.csv"
    write_pm(p, segments)
    return ab.load_presentmon(p, freq=FREQ)


# -- schedule --------------------------------------------------------------------------------------
def test_blocks_fit_under_the_afk_timeout_and_reverse_odd_rounds():
    plan = ab.blocks(["a", "b", "c"], 2)
    assert [(b.round, b.names) for b in plan] == [
        (0, ["off", "a", "b", "off"]), (0, ["off", "c", "off"]),
        (1, ["off", "c", "b", "off"]), (1, ["off", "a", "off"])]
    assert all(ab.block_seconds(b, 30) < 170 for b in plan)  # the Range kicks after ~180 s idle
    full = ab.blocks(ab.ORDER, 2)
    assert len(full) == 8 and ab.estimate_seconds(full, 30) < 20 * 60
    assert all(v in ab.PRESETS for v in ab.ORDER)
    rerun = ab.blocks(["wgc-1080p30-cq28", "wgc-1080p30-cq28-nohud", "wgc-1080p60-cq23"], 2)
    assert ab.estimate_seconds(rerun, 30) < 9 * 60


# -- PresentMon --------------------------------------------------------------------------------------
def test_presentmon_frames_and_stats_on_the_qpc_clock(tmp_path):
    fr = frames([(100.0, 110.0, 2.0, FLIP, 0.8),            # 500 fps
                 (110.0, 120.0, 2.5, "Composed: Flip", 1.6)], tmp_path)  # 400 fps, composed
    assert len(fr.t) > 8000 and abs(fr.t[0] - 100.0) < 1e-9
    a = ab.frame_stats(fr, 101.0, 109.0)
    assert a["fps_median"] == 500.0 and a["present_modes"] == {FLIP: 100.0}
    assert a["display_latency_ms"] == 0.8 and a["gpu_busy_ms"] == 1.2
    b = ab.frame_stats(fr, 111.0, 119.0)
    assert b["fps_median"] == 400.0 and b["present_modes"] == {"Composed: Flip": 100.0}
    assert ab.frame_stats(fr, 200.0, 201.0) is None  # no frames: no stats


def test_pm_stream_reads_presentmon_stdout_and_saves_the_csv(tmp_path):
    # PresentMon holds its --output_file without read sharing, so the tool reads --output_stdout instead.
    import io

    rows = pm_lines([(0.0, 1.0, 10.0, FLIP, 0.8)])
    stream = ab.PmStream(freq=FREQ)
    assert stream.poll() == 0
    crlf = "\r\n"
    stdout = io.BytesIO(("\ufeff" + HEADER + crlf + crlf.join(rows) + crlf).encode("utf-8"))
    raw = tmp_path / "presentmon.csv"
    stream.attach(stdout, raw)
    stream.wait_closed()
    assert stream.poll() == len(rows) and stream.poll() == 0
    assert len(stream.frames.t) == len(rows) and stream.frames.mode[-1] == FLIP
    assert stream.lines_seen == len(rows) + 1
    saved = ab.load_presentmon(raw, freq=FREQ)  # the saved copy is what --reanalyze reads later
    assert saved.t == stream.frames.t and crlf.encode() not in raw.read_bytes()


def test_window_check_flags_menus_loading_and_scene_changes(tmp_path):
    # Range: GPU busy 1.2 ms, display latency 0.8 ms. Menu: latency == GPU busy. Then a heavier scene.
    fr = frames([(0, 20, 2.0, FLIP, 0.8),
                 (20, 30, 4.0, FLIP, 2.4),             # menu signature (latency == GPU busy)
                 (30, 50, 2.0, FLIP, 0.8),
                 (50, 60, 2.0, FLIP, 0.8, 2.0)], tmp_path)  # GPU busy 1.2 -> 2.0 ms: somewhere else
    assert ab.window_check(fr, 2, 20) == (True, "")
    ok, why = ab.window_check(fr, 10, 30)
    assert not ok and "menu/loading" in why
    ok, why = ab.window_check(fr, 32, 60)
    assert not ok and "scene changed" in why
    assert ab.window_check(fr, 100, 110) == (False, "no PresentMon frames")
    assert ab.in_range_now(frames([(0, 10, 2.0, FLIP, 0.8)], tmp_path))
    assert not ab.in_range_now(frames([(0, 10, 4.0, FLIP, 2.4)], tmp_path))
    assert not ab.in_range_now(ab.Frames())


# -- HUD kick detection --------------------------------------------------------------------------------
SCREEN = (640, 360)


def screen_with_hud(seed: int, hud: np.random.Generator | None = None, top=True, bottom=True, boxes=("health", "ammo", "credits")):
    """A fake screenshot: random world, plus the same random 'HUD' texture where requested."""
    img = np.random.default_rng(seed).integers(0, 255, (SCREEN[1], SCREEN[0]), dtype=np.uint8)
    img = (img // 64 * 64).astype(np.uint8)
    hud_img = np.random.default_rng(1234).integers(0, 255, (SCREEN[1], SCREEN[0]), dtype=np.uint8)
    hud_img = np.kron(hud_img[::4, ::4], np.ones((4, 4), dtype=np.uint8))[:SCREEN[1], :SCREEN[0]]
    det = ab.HudDetector(SCREEN)
    t, b = det.top_box, det.bottom_box
    if top:
        img[t.y:t.y + t.h, t.x:t.x + t.w] = hud_img[t.y:t.y + t.h, t.x:t.x + t.w]
    for name in boxes if bottom else ():
        x0, x1 = det.BOXES[name]
        a, c = b.x + int(x0 * b.w), b.x + int(x1 * b.w)
        img[b.y:b.y + b.h, a:c] = hud_img[b.y:b.y + b.h, a:c]
    return img


def test_hud_detector_tells_the_range_from_menus_and_kicks():
    det = ab.HudDetector(SCREEN)
    det.set_reference(*det.crops(screen_with_hud(1)))
    noisy = screen_with_hud(2).astype(np.int16) + np.random.default_rng(3).integers(-20, 20, (SCREEN[1], SCREEN[0]))
    assert det.in_game(*det.crops(np.clip(noisy, 0, 255).astype(np.uint8)))           # same HUD, other spot
    assert det.in_game(*det.crops(screen_with_hud(4, boxes=("credits",))))            # other agent: one box is enough
    assert not det.in_game(*det.crops(screen_with_hud(5, top=False, bottom=False)))   # menu / loading screen
    assert not det.in_game(*det.crops(screen_with_hud(6, top=False)))                 # pause menu over the top bar
    assert not det.in_game(*det.crops(screen_with_hud(7, bottom=False)))
    s = det.scores(*det.crops(screen_with_hud(8)))
    assert set(s) == {"top", "health", "ammo", "credits"} and min(s.values()) > 0.9


# -- comparison --------------------------------------------------------------------------------------
def test_compare_uses_the_neighbouring_off_phases(tmp_path):
    # off 500 fps | preset 400 fps, composed, +0.8 ms latency | off 500 fps
    fr = frames([(0, 30, 2.0, FLIP, 0.8), (30, 60, 2.5, "Composed: Flip", 1.6), (60, 90, 2.0, FLIP, 0.8)], tmp_path)
    phases = [ab.Phase(0, "off", 0, 30, 5), ab.Phase(0, "dda-1440p60-cq23", 30, 60, 35, recorder=REC),
              ab.Phase(0, "off", 60, 90, 65)]
    res = ab.compare(phases, fr, None)
    e = res["dda-1440p60-cq23"][0]
    assert e["change_pct"]["fps_median"] == -20.0 and e["off_phases"] == 2
    assert e["change_pct"]["display_latency_ms"] == 100.0
    assert e["on"]["present_modes"] == {"Composed: Flip": 100.0}
    txt = ab.summary_text(META, res, [ab.frame_stats(fr, 5, 30)])
    assert "dda-1440p60-cq23 | 1 | 500.0->400.0 (-20.0%)" in txt
    assert "Composed: Flip" in txt and "12.0+30.0" in txt and "label: uncapped" in txt


def test_compare_skips_discarded_phases_and_brackets_within_the_block(tmp_path):
    # Block a1 was interrupted (kick) and repeated as a2. Each preset only uses its own block's valid offs.
    fr = frames([(0, 30, 2.0, FLIP, 0.8),      # a1 off
                 (30, 60, 2.2, FLIP, 0.8),     # a1 preset (discarded)
                 (60, 90, 4.0, FLIP, 2.4),     # a1 off in a menu (discarded)
                 (90, 120, 2.5, FLIP, 0.8),    # a2 off: 400 fps
                 (120, 150, 3.125, FLIP, 0.8),  # a2 preset: 320 fps
                 (150, 180, 4.0, FLIP, 0.8)], tmp_path)  # a2 off, discarded (would give a 250 fps baseline)
    n = "wgc-1080p30-cq28"
    phases = [ab.Phase(0, "off", 0, 30, 5, block="b00a1", valid=False, reason="block b00a1 repeated"),
              ab.Phase(0, n, 30, 60, 35, recorder=REC, block="b00a1", valid=False, reason="block b00a1 repeated"),
              ab.Phase(0, "off", 60, 90, 65, block="b00a1", valid=False, reason="not in the Range"),
              ab.Phase(0, "off", 90, 120, 95, block="b00a2"),
              ab.Phase(0, n, 120, 150, 125, recorder=REC, block="b00a2"),
              ab.Phase(0, "off", 150, 180, 155, block="b00a2", valid=False, reason="scene changed")]
    res = ab.compare(phases, fr, None)
    assert len(res[n]) == 1
    e = res[n][0]
    assert e["block"] == "b00a2" and e["off_phases"] == 1 and e["change_pct"]["fps_median"] == -20.0
    txt = ab.summary_text(META, res, [], ab._discarded(phases), [n, "wgc-1080p60-cq23"])
    assert f"{n} | 1 | 400.0->320.0 (-20.0%)" in txt
    assert "wgc-1080p60-cq23 | 0 | no clean measurement" in txt
    assert "discarded phases (4):" in txt and "b00a1 r0 off: not in the Range" in txt


def test_no_presentmon_data_is_reported_not_crashed():
    phases = [ab.Phase(0, "off", 0, 1, 0), ab.Phase(0, "wgc-1080p30-cq28", 1, 2, 1), ab.Phase(0, "off", 2, 3, 2)]
    res = ab.compare(phases, None, None)
    txt = ab.summary_text({**META, "screen": None, "encoders": [], "presentmon": None}, res, [])
    assert "wgc-1080p30-cq28 | 0 | no clean measurement" in txt

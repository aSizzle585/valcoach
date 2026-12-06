"""tools/recorder_ab.py analysis, offline: schedule, PresentMon parsing (QPC clock), phase comparison."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import recorder_ab as ab  # noqa: E402

FREQ = 10_000_000
HEADER = ("Application,ProcessID,SwapChainAddress,PresentRuntime,SyncInterval,PresentFlags,AllowsTearing,"
          "PresentMode,TimeInQPC,MsBetweenPresents,MsUntilDisplayed,MsCPUBusy,MsGPUBusy")


def write_pm(path: Path, segments: list[tuple[float, float, float, str, float]]) -> None:
    """segments: (t0, t1, frametime_ms, present_mode, display_latency_ms) -> a PresentMon-like CSV."""
    lines = [HEADER]
    for t0, t1, ft, mode, lat in segments:
        t = t0
        while t < t1:
            lines.append(f"VALORANT-Win64-Shipping.exe,1,0x1,DXGI,0,512,1,{mode},{int(t * FREQ)},{ft},{lat},0.5,{ft * 0.6}")
            t += ft / 1000
    path.write_text("﻿" + "\n".join(lines) + "\n", encoding="utf-8")


def test_schedule_puts_off_phases_around_every_pair_and_reverses_odd_rounds():
    plan = ab.schedule(["a", "b", "c"], 2)
    assert [n for _, n in plan] == ["off", "a", "b", "off", "c", "off", "off", "c", "b", "off", "a", "off"]
    assert {r for r, _ in plan} == {0, 1}
    full = ab.schedule(ab.ORDER, 2)
    assert len(full) == 26 and ab.estimate_seconds(len(full), 30) < 15 * 60
    assert all(v in ab.PRESETS for v in ab.ORDER)


def test_presentmon_frames_and_stats_on_the_qpc_clock(tmp_path):
    csv_path = tmp_path / "pm.csv"
    write_pm(csv_path, [(100.0, 110.0, 2.0, "Hardware: Independent Flip", 0.8),      # 500 fps
                        (110.0, 120.0, 2.5, "Composed: Flip", 1.6)])                  # 400 fps, composed
    fr = ab.load_presentmon(csv_path, freq=FREQ)
    assert len(fr.t) > 8000 and abs(fr.t[0] - 100.0) < 1e-9
    a = ab.frame_stats(fr, 101.0, 109.0)
    assert a["fps_median"] == 500.0 and a["present_modes"] == {"Hardware: Independent Flip": 100.0}
    assert a["display_latency_ms"] == 0.8 and a["gpu_busy_ms"] == 1.2
    b = ab.frame_stats(fr, 111.0, 119.0)
    assert b["fps_median"] == 400.0 and b["present_modes"] == {"Composed: Flip": 100.0}
    assert ab.frame_stats(fr, 200.0, 201.0) is None  # no frames: no stats


def test_compare_uses_the_neighbouring_off_phases(tmp_path):
    csv_path = tmp_path / "pm.csv"
    # off 500 fps | preset 400 fps, composed, +0.8 ms latency | off 500 fps
    write_pm(csv_path, [(0, 30, 2.0, "Hardware: Independent Flip", 0.8),
                        (30, 60, 2.5, "Composed: Flip", 1.6),
                        (60, 90, 2.0, "Hardware: Independent Flip", 0.8)])
    fr = ab.load_presentmon(csv_path, freq=FREQ)
    phases = [ab.Phase(0, "off", 0, 30, 5), ab.Phase(0, "dda-1440p60-cq23", 30, 60, 35,
                                                       recorder={"video_mb_min": 120.0, "archive_mb_min": 15.0,
                                                                 "tap_fps": 4.0, "tap_dropped": 0, "encoder": "h264_nvenc",
                                                                 "size": (2560, 1440), "fps": 60, "runs": 1, "gaps": 0}),
              ab.Phase(0, "off", 60, 90, 65)]
    res = ab.compare(phases, fr, None)
    e = res["dda-1440p60-cq23"][0]
    assert e["change_pct"]["fps_median"] == -20.0
    assert e["change_pct"]["display_latency_ms"] == 100.0
    assert e["on"]["present_modes"] == {"Composed: Flip": 100.0}
    txt = ab.summary_text({"date": "d", "label": "uncapped", "screen": (2560, 1440), "encoders": ["h264_nvenc"],
                           "phase_s": 30, "settle_s": 5, "rounds": 1, "presentmon": "pm", "run_dir": "x"},
                          res, [ab.frame_stats(fr, 5, 30)])
    assert "dda-1440p60-cq23 | 500.0->400.0 (-20.0%)" in txt
    assert "Composed: Flip" in txt and "120.0+15.0" in txt and "label: uncapped" in txt


def test_no_presentmon_data_is_reported_not_crashed():
    phases = [ab.Phase(0, "off", 0, 1, 0), ab.Phase(0, "wgc-1080p30-cq28", 1, 2, 1), ab.Phase(0, "off", 2, 3, 2)]
    res = ab.compare(phases, None, None)
    txt = ab.summary_text({"date": "d", "label": "x", "screen": None, "encoders": [], "phase_s": 1, "settle_s": 0,
                           "rounds": 1, "presentmon": None, "run_dir": "x"}, res, [])
    assert "wgc-1080p30-cq28 | no PresentMon data" in txt

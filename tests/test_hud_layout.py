"""hud/layout.py and hud/layout_detect.py: element mapping, capture regions, detection, layout.json."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from valcoach.hud import layout_detect as LD
from valcoach.hud.layout import ELEMENTS, Layout, View, fit_16x9, region_origins
from valcoach.recorder.settings import HUD_REGIONS

FIX = Path(__file__).parent / "fixtures" / "masked" / "hud_v01"


def _frame(top: np.ndarray, seed: int = 0) -> np.ndarray:
    """A 1080p frame: scenery-like noise with the real top bar pasted where the game draws it."""
    rng = np.random.default_rng(seed)
    f = cv2.GaussianBlur(rng.integers(40, 160, (1080, 1920, 3), dtype=np.uint8), (0, 0), 6)
    f[0:110, 390:1530] = top
    return f


@pytest.fixture(scope="module")
def frames():
    return [_frame(cv2.imread(str(FIX / f"top_{t}.png")), i) for i, t in enumerate((180, 209, 340, 440))]


def test_default_capture_regions_are_the_recorders():
    lay = Layout.default((1920, 1080))
    for name, frac in lay.capture_regions().items():
        assert frac == pytest.approx(HUD_REGIONS[name], abs=1e-9)
    big = Layout.default((2560, 1440)).capture_regions()
    assert all(big[n] == pytest.approx(f) for n, f in lay.capture_regions().items())


def test_elements_scale_with_resolution_and_around_their_anchor():
    a = Layout.default((2560, 1440))
    assert a.to_screen(ELEMENTS["timer"]) == pytest.approx((1200, 29.33, 1360, 98.67), abs=0.01)
    # Pillarboxed 21:9: the game area is centred, every element moves with it.
    pb = Layout((3440, 1440), fit_16x9((0, 0, 3440, 1440)))
    assert pb.area == (440, 0, 3000, 1440)
    assert pb.to_screen(ELEMENTS["timer"])[0] == pytest.approx(440 + 1200)
    # HUD scale 0.9 around the top centre: the timer box shrinks towards x = 960.
    k = Layout((1920, 1080), (0, 0, 1920, 1080), 0.9).to_screen(ELEMENTS["timer"])
    assert k == pytest.approx((960 - 60 * 0.9, 22 * 0.9, 960 + 60 * 0.9, 74 * 0.9))
    # The kill feed is anchored top right.
    kf = Layout((1920, 1080), (0, 0, 1920, 1080), 0.9).to_screen(ELEMENTS["killfeed"])
    assert kf[2] == pytest.approx(1920 - 8 * 0.9)


def test_view_cuts_elements_out_of_capture_crops_at_reference_size():
    lay = Layout.default((2560, 1440))
    top = np.zeros((146, 1520, 3), np.uint8)
    top[29:99, 680:840] = 255                      # the timer box at 1440p, in top-crop coordinates
    v = View({"top": top}, region_origins(lay), lay)
    assert v.native("timer").shape == (70, 160, 3) and v.native("timer").min() == 255
    assert v.ref("timer").shape == (52, 120, 3)    # reference size, area-averaged
    assert v.ref("credits") is None                # its region wasn't captured


def test_layout_json_round_trip(tmp_path):
    lay = Layout((2560, 1600), (0, 80, 2560, 1520), 0.95, "detected", 0.7, {"frames": 5})
    lay.save(tmp_path / "layout.json")
    assert Layout.load(tmp_path / "layout.json") == lay
    (tmp_path / "bad.json").write_text("{")
    assert Layout.load(tmp_path / "bad.json") is None


def test_detects_full_screen_letterbox_and_pillarbox(frames):
    lay = LD.detect(frames)
    assert (lay.area, lay.hud_scale, lay.source) == ((0, 0, 1920, 1080), 1.0, "detected")
    assert lay.confidence > 0.5
    lb = LD.detect([cv2.copyMakeBorder(cv2.resize(f, (2560, 1440)), 80, 80, 0, 0, cv2.BORDER_CONSTANT)
                    for f in frames])
    assert (lb.screen, lb.area, lb.hud_scale) == ((2560, 1600), (0, 80, 2560, 1520), 1.0)
    pb = LD.detect([cv2.copyMakeBorder(cv2.resize(f, (2560, 1440)), 0, 0, 440, 440, cv2.BORDER_CONSTANT)
                    for f in frames])
    assert (pb.area, pb.hud_scale) == ((440, 0, 3000, 1440), 1.0)


@pytest.mark.parametrize("k", [0.85, 1.15])
def test_detects_the_hud_scale(frames, k):
    out = []
    for f in frames:
        g = f.copy()
        band = cv2.resize(f[:130], None, fx=k, fy=k, interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_LINEAR)
        h, w = band.shape[:2]
        if w > 1920:  # keep the centre: the anchor is the top centre
            band = band[:, (w - 1920) // 2:(w - 1920) // 2 + 1920]
            w = 1920
        x0 = 960 - w // 2
        g[:h, x0:x0 + w] = band
        out.append(g)
    lay = LD.detect(out)
    assert lay.source == "detected" and lay.hud_scale == pytest.approx(k, abs=0.011)


def test_no_hud_keeps_the_default_layout_and_flags_it():
    rng = np.random.default_rng(1)
    lay = LD.detect([rng.integers(60, 140, (1080, 1920, 3), dtype=np.uint8) for _ in range(3)])
    assert lay.source == "default" and lay.confidence < LD.MIN_CORR and lay.notes["fallback"]


def test_native_1440p_range_capture_verifies_the_default_layout():
    top = cv2.imread(str(FIX.parent / "hud_range_1440" / "top.png"))
    lay = Layout.default((2560, 1440))
    assert LD.verify([View({"top": top}, region_origins(lay), lay)]) > LD.MIN_CORR


def test_ensure_keeps_a_cached_layout_that_still_matches_and_detects_otherwise(frames, tmp_path):
    path = tmp_path / "layout.json"
    assert LD.ensure((1920, 1080), path=path).source == "default" and not path.exists()
    lay = LD.ensure((1920, 1080), frames=frames, path=path)
    assert lay.source == "detected" and Layout.load(path) == lay
    tops = [View({"top": f[0:110, 390:1530]}, {"top": (390, 0)}, Layout.default((1920, 1080))) for f in frames]
    assert LD.ensure((1920, 1080), views=tops, path=path) == lay
    assert LD.ensure((2560, 1440), path=path).screen == (2560, 1440)  # another screen: not this cache

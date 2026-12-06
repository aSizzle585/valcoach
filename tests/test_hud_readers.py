"""HUD readers on committed native crops (names masked): top bar, bottom bar, combat report.

Values were checked by eye. The v0.1 crops are its 1080p recording; the Range crops are native
2560x1440 from the recorder's HUD archive. Both are development data, never held-out matches."""

from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from valcoach.hud.layout import ELEMENTS, Layout, View, region_origins
from valcoach.hud.readers import bottom, combat, timer_score
from valcoach.hud.readers.timer_score import parse_clock

FIX = Path(__file__).parent / "fixtures" / "masked"
V01 = json.loads((FIX / "hud_v01" / "expected.json").read_text())
RANGE = json.loads((FIX / "hud_range_1440" / "expected.json").read_text())


def _view(screen, **crops) -> View:
    lay = Layout.default(screen)
    return View(crops, region_origins(lay), lay)


@pytest.mark.parametrize("t", sorted(V01["top"]))
def test_top_bar_reads(t):
    exp = V01["top"][t]
    top = timer_score.read(_view((1920, 1080), top=cv2.imread(str(FIX / "hud_v01" / f"top_{t}.png"))))
    assert list(top.score) == exp["score"]
    assert [top.allies_alive, top.enemies_alive] == exp["alive"]
    assert top.spike == exp.get("spike", False)
    if "timer_s" in exp:
        assert top.timer_s == exp["timer_s"]


def test_top_bar_reads_at_native_1440p():
    top = timer_score.read(_view((2560, 1440), top=cv2.imread(str(FIX / "hud_range_1440" / "top.png"))))
    assert list(top.score) == RANGE["top"]["score"] and not top.spike


def test_clock_parsing():
    assert parse_clock("124") == 84 and parse_clock("006") == 6 and parse_clock("100") == 60
    assert parse_clock("1") is None and parse_clock("170") is None and parse_clock(None) is None


@pytest.mark.parametrize("screen,crop,exp", [
    ((1920, 1080), FIX / "hud_v01" / "bottom_262.png", V01["bottom"]["262"]),
    ((2560, 1440), FIX / "hud_range_1440" / "bottom.png", RANGE["bottom"]),
])
def test_bottom_bar_reads(screen, crop, exp):
    b = bottom.read(_view(screen, bottom=cv2.imread(str(crop))))
    for k, v in exp.items():
        assert getattr(b, k) == v, k
    assert b.ult_ready == (exp["ult_points"] == exp["ult_max"])


def test_credits_reject_a_leading_zero(monkeypatch):
    # The small "8" of "850" can read as "0": "050" must not become 50 credits.
    labels = iter("050" + "850")

    class Fake:
        def classify(self, g):
            return next(labels), 0.9

    monkeypatch.setattr(bottom, "glyphs", lambda crop, **kw: [(0, None), (10, None), (20, None)])
    monkeypatch.setattr(bottom, "default_reader", lambda: Fake())
    crop = np.zeros((28, 100, 3), np.uint8)
    assert bottom.read_credits(crop) is None
    assert bottom.read_credits(crop) == 850
    assert bottom.read_credits(None) is None


@pytest.mark.parametrize("t", sorted(V01["combat"]))
def test_combat_report_reads_rows_wherever_the_panel_sits(t):
    crop = cv2.imread(str(FIX / "hud_v01" / f"combat_{t}.png"))
    lay = Layout.default((1920, 1080))
    # Put the reference-size crop back into a kill-feed capture crop at 1080p.
    kf = np.zeros((620, 540, 3), np.uint8)
    x0, y0, x1, y1 = (int(v) for v in lay.to_screen(ELEMENTS["combat"]))
    ox, oy = region_origins(lay)["killfeed"]
    kf[y0 - oy:y1 - oy, x0 - ox:x1 - ox] = crop
    rep = combat.read(View({"killfeed": kf}, region_origins(lay), lay))
    assert rep is not None
    assert list(rep.dealt) == V01["combat"][t]["dealt"] and list(rep.taken) == V01["combat"][t]["taken"]


def test_no_combat_report_on_scenery():
    lay = Layout.default((1920, 1080))
    rng = np.random.default_rng(3)
    kf = cv2.GaussianBlur(rng.integers(0, 255, (620, 540, 3), dtype=np.uint8), (0, 0), 3)
    assert combat.read(View({"killfeed": kf}, region_origins(lay), lay)) is None

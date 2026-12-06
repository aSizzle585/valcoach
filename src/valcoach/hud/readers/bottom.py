"""Bottom bar (post-match): health, magazine ammo, credits, ability charges and ultimate points.

While you're dead the bottom bar shows the player you spectate, so these values are only yours
while you're alive: events/postmatch.py drops them between your death and the next round.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from ..layout import ELEMENTS, View
from .digits import default_reader, glyphs

# Ability slots (C, Q, E, X): centre x of each slot in reference pixels, and the rows of the
# charge bars and the ultimate's point diamonds, relative to the "abilities" element's box.
SLOT_X = (790, 903, 1015, 1128)
BAR_Y = (1036, 1048)
DIAMOND_Y = (1030, 1040)
BAR_HALF = 38
TEAL_FRAC = 0.25


@dataclass(frozen=True)
class Bottom:
    health: int | None
    ammo: int | None
    credits: int | None
    charges: tuple[int | None, ...]          # C, Q, E: charge segments lit (None: unreadable)
    ult_points: int | None
    ult_max: int | None

    @property
    def ult_ready(self) -> bool:
        return self.ult_points is not None and self.ult_max is not None and 0 < self.ult_max == self.ult_points


def _number(crop: np.ndarray | None, lo: int, hi: int, min_h: float = 0.45) -> int | None:
    if crop is None:
        return None
    s, conf = default_reader().read(crop, min_h_frac=min_h)
    if not s or not s.isdigit() or conf < 0.5:
        return None
    v = int(s)
    return v if lo <= v <= hi else None


def read_credits(crop: np.ndarray | None) -> int | None:
    """'¤ 1,750': drop the currency sign (the first glyph, left of a gap) and the comma (too short)."""
    if crop is None:
        return None
    gs = glyphs(crop, min_h_frac=0.35)  # the digits are ~12.5 of the box's 28 reference px
    if len(gs) >= 2 and gs[1][0] - gs[0][0] > 0.9 * crop.shape[0]:
        gs = gs[1:]  # the sign is set apart from the digits
    dr = default_reader()
    s = ""
    for _, g in gs:
        label, score = dr.classify(g)
        if label == "x" or score < 0.4:
            continue
        s += label
    if not s or (len(s) > 1 and s[0] == "0"):
        return None  # a leading zero is a misread first digit (the small 8 can read as 0)
    v = int(s)
    return v if 0 <= v <= 12_000 and v % 50 == 0 else None


def _teal(img: np.ndarray) -> np.ndarray:
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    return (h > 70) & (h < 100) & (s > 70) & (v > 120)


def abilities(view: View) -> tuple[tuple[int | None, ...], int | None, int | None]:
    img = view.ref("abilities")
    if img is None:
        return (None, None, None), None, None
    x0, y0 = ELEMENTS["abilities"].box[:2]
    out = []
    for cx in SLOT_X[:3]:
        a, b = int(cx - BAR_HALF - x0), int(cx + BAR_HALF - x0)
        bar = _teal(img[int(BAR_Y[0] - y0):int(BAR_Y[1] - y0), a:b])
        cols = bar.mean(0) > TEAL_FRAC
        # Charge segments: runs of lit columns at least 6 px long.
        runs, n = 0, 0
        for c in list(cols) + [False]:
            if c:
                n += 1
            else:
                runs += n >= 6
                n = 0
        out.append(int(runs))
    # Ultimate: the diamonds under the X icon; lit ones are teal, unlit ones grey. Neighbouring
    # diamonds touch at their tips, so they are counted as peaks of the column profile.
    a, b = int(SLOT_X[3] - BAR_HALF - x0), int(SLOT_X[3] + BAR_HALF - x0)
    band = img[int(DIAMOND_Y[0] - y0):int(DIAMOND_Y[1] - y0), a:b]
    g = cv2.cvtColor(band, cv2.COLOR_BGR2GRAY)
    teal = _teal(band)
    shape = (g > 110) | teal
    prof = shape.sum(0)
    if prof.max() < 4:
        return tuple(out), None, None
    on = prof >= 0.6 * prof.max()
    runs, start = [], None
    for i, c in enumerate(list(on) + [False]):
        if c and start is None:
            start = i
        elif not c and start is not None:
            runs.append((start, i))
            start = None
    runs = [(s, e) for s, e in runs if 2 <= e - s <= 10]
    if not 4 <= len(runs) <= 9:
        return tuple(out), None, None
    lit = sum(1 for s, e in runs if teal[:, s:e][shape[:, s:e]].mean() > 0.5)
    return tuple(out), lit, len(runs)


def read(view: View) -> Bottom:
    charges, pts, mx = abilities(view)
    return Bottom(health=_number(view.ref("health"), 1, 150),
                  ammo=_number(view.ref("ammo"), 0, 200, min_h=0.6),
                  credits=read_credits(view.ref("credits")),
                  charges=charges, ult_points=pts, ult_max=mx)

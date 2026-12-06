"""Combat report (post-match): after your death, damage dealt to and taken from each enemy.

The report is a dark panel under the "KILLED BY" recap, one row per enemy you traded damage with:
outgoing damage on the left, incoming on the right, both in large digits (the hit counts beside
them and the "KILLED YOU" label are far smaller and are skipped by height). Rows are 58 reference
pixels apart and the block of rows is centred vertically near y 546 whatever their number (3 rows
start at y ~459, 2 rows at ~489), so rows are found by grouping the large digits of both columns
by height, and a block is accepted only when it is centred there: scenery digits aren't.

Names sit in the middle column and are never read.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from ..layout import ELEMENTS, View
from .digits import GLYPH, default_reader

PITCH = 58
ROWS_CENTER, CENTER_TOL = 546, 14
OUT_X = (1512, 1585)       # outgoing damage column, reference px
IN_X = (1826, 1898)        # incoming damage column
MIN_GLYPH_H = 20          # reference px: the damage numbers are ~30 px tall, hit counts ~9


@dataclass(frozen=True)
class CombatReport:
    dealt: tuple[int, ...]
    taken: tuple[int, ...]

    @property
    def dealt_total(self) -> int:
        return sum(self.dealt)

    @property
    def taken_total(self) -> int:
        return sum(self.taken)


def _numbers(strip: np.ndarray, y_off: float) -> list[tuple[float, int]]:
    """Large numbers in a column strip: [(y centre in reference px, value)], top to bottom."""
    g = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY)
    n, _, stats, _ = cv2.connectedComponentsWithStats((g > 170).astype(np.uint8))
    dr = default_reader()
    parts = []
    for j in range(1, n):
        x, y, w, h, area = stats[j]
        if h < MIN_GLYPH_H or h > 2 * MIN_GLYPH_H or w > h or area < 30:
            continue
        glyph = cv2.resize(g[y:y + h, x:x + w], GLYPH).astype(np.float32) / 255
        label, score = dr.classify(glyph)
        if label == "x" or score < 0.4:
            continue
        parts.append((y + h / 2 + y_off, x, label))
    rows: list[list] = []
    for yc, x, label in sorted(parts):
        if rows and abs(yc - rows[-1][0]) < PITCH / 3:
            rows[-1][1].append((x, label))
        else:
            rows.append([yc, [(x, label)]])
    out = []
    for yc, glyphs_ in rows:
        s = "".join(lbl for _, lbl in sorted(glyphs_))
        if s and (len(s) == 1 or s[0] != "0") and int(s) <= 999:
            out.append((yc, int(s)))
    return out


def rows(crop: np.ndarray) -> list[tuple[float, int, int]]:
    """The report's rows in a combat crop at reference size: [(y centre, dealt, taken)], or []."""
    x0, y0 = ELEMENTS["combat"].box[:2]
    outs = _numbers(crop[:, int(OUT_X[0] - x0):int(OUT_X[1] - x0)], y0)
    ins = _numbers(crop[:, int(IN_X[0] - x0):int(IN_X[1] - x0)], y0)
    found = []
    for yo, o in outs:
        match = [v for yi, v in ins if abs(yi - yo) < PITCH / 3]
        if match:
            found.append((yo, o, match[0]))
    # Keep the longest run of rows one pitch apart, then require it to be centred where the panel is.
    best: list = []
    for i in range(len(found)):
        run = [found[i]]
        for r in found[i + 1:]:
            if 0.8 * PITCH <= r[0] - run[-1][0] <= 1.2 * PITCH:
                run.append(r)
        if len(run) > len(best):
            best = run
    if not best or abs((best[0][0] + best[-1][0]) / 2 - ROWS_CENTER) > CENTER_TOL:
        return []
    return best


def read(view: View) -> CombatReport | None:
    crop = view.ref("combat")
    if crop is None:
        return None
    rs = rows(crop)
    if not rs:
        return None
    return CombatReport(tuple(r[1] for r in rs), tuple(r[2] for r in rs))

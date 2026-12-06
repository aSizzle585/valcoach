"""Masks player names in kill-feed crops so they can be committed as test fixtures.

Inside each kill-feed entry, the zone between the two agent portraits holds the
names and the weapon icon. Text pixels there (bright, unsaturated), grown by 2 px
to cover anti-aliasing, are replaced with that column's bar colour. The portraits
at both ends (with the yellow "this is you" backgrounds) and the teal/red bar
colours are untouched, so the reader sees the same entries. Only the kill-feed
slots are kept; the death-recap area below them is cut off.
"""

from __future__ import annotations

import cv2
import numpy as np

SLOTS = 4
PORTRAIT = 58  # portrait + its coloured background, in 1080p pixels


def mask_killfeed(crop: np.ndarray) -> np.ndarray:
    """crop: kill-feed region at the 472x250 reference size (1080p units)."""
    sc = crop.shape[0] / 250
    out = crop[: int((23 + 39 * (SLOTS - 1) + 17) * sc)].copy()
    hsv = cv2.cvtColor(out, cv2.COLOR_BGR2HSV)
    h, s, v = (hsv[..., k].astype(int) for k in range(3))
    bar = (((h > 70) & (h < 100) & (s > 80)) | (((h < 8) | (h > 170)) & (s > 110)) |
           ((h > 20) & (h < 38) & (s > 100))) & (v > 110)
    W, P = out.shape[1], int(PORTRAIT * sc)
    for j in range(SLOTS):
        y0, y1 = int((23 + 39 * j - 17) * sc), int((23 + 39 * j + 17) * sc)
        cover = bar[y0:y1].mean(0)
        cols = np.where(cover > 0.4)[0]
        if len(cols) < 20:
            out[y0:y1] = cv2.blur(out[y0:y1], (41, 15))  # empty or fading slot: unreadable
            continue
        x0, x1 = cols[0] + P, W - P
        if x1 <= x0:
            continue
        zone = out[y0:y1, x0:x1]
        zs, zv = s[y0:y1, x0:x1], v[y0:y1, x0:x1]
        text = ((zs < 90) & (zv > 150)).astype(np.uint8)
        text = cv2.dilate(text, np.ones((5, 5), np.uint8)) > 0
        for x in range(zone.shape[1]):
            keep = ~text[:, x]
            colour = np.median(zone[keep, x], axis=0) if keep.any() else zone[:, x].mean(0)
            zone[text[:, x], x] = colour.astype(np.uint8)
        # Everything left of the entry (a cut-off older entry or scenery) is blanked.
        out[y0:y1, : max(0, cols[0] - 2)] = 0
    return out


def mask_combat(crop: np.ndarray) -> np.ndarray:
    """Combat-report crop at its reference size ("combat" element, 394 x 438, 1080p units).

    Keeps only the two damage columns (outgoing left, incoming right) from the first damage row
    down. Everything above it (the "KILLED BY" card and its name bar, which move with the number of
    rows) and the middle column (agent portraits and player names) is blacked out."""
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from valcoach.hud.readers.combat import IN_X, OUT_X, PITCH, rows

    y0, x0 = 262, 1508  # the element's top-left corner in reference pixels
    found = rows(crop)
    out = np.zeros_like(crop)
    if not found:
        return out
    top = int(found[0][0] - PITCH / 2 + 4 - y0)
    for a, b in (OUT_X, IN_X):
        out[top:, a - x0:b - x0] = crop[top:, a - x0:b - x0]
    return out


def mask_bottom(crop: np.ndarray, width_ref: float = 1920) -> np.ndarray:
    """Bottom-bar capture crop (any resolution): blacks out team chat (bottom-left), which shows names."""
    out = crop.copy()
    out[:, : int(560 * crop.shape[1] / width_ref)] = 0
    return out


def mask_top(crop: np.ndarray) -> np.ndarray:
    """Top-bar capture crop (any resolution): blacks out its bottom-right corner, where the first
    kill-feed entry (with names) can reach into it. No reader uses that corner."""
    out = crop.copy()
    s = crop.shape[1] / 1140  # the crop is 1140 x 110 reference pixels
    out[int(88 * s):, int(1045 * s):] = 0
    return out

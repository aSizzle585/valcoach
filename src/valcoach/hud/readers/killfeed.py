"""Kill feed: one entry per slot, who killed whom as far as *you* are concerned.

Entries stack from the top in fixed slots (centres at 113 + 39*j px on a 1080p screen, i.e. 23 + 39*j
in the 472x250 reference crop). Your portrait has a solid yellow background: on the left if you got
the kill, on the right if you died, on both sides for a Clove revive. The killer's bar is teal for
allies and red for enemies.

**Tint compensation.** Taking damage draws a red vignette that is strongest at the screen edge,
where your portrait sits at the right end of the feed: its yellow background turns orange (hue
12-15 instead of ~31, brighter red, same brightness), while the feed's white parts barely change, so
no whole-crop white balance can see it. Your portrait is the only solid, bright, warm block at an
entry's end (enemy bars stay below hue 8, other portraits are far darker), so the yellow test accepts
the vignette-shifted hues too, and the entry is flagged `tinted` when only they matched. This fixed
the Phase 0 dropout (tests/fixtures/masked/killfeed_clove_double_death) with no new false kills or
deaths on the development match.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

REF_H = 250
SLOT0, PITCH, HALF = 23, 39, 15
N_SLOTS = 6
YELLOW_HUE = (22, 38)
TINTED_HUE = (9, 22)      # your portrait under the damage vignette


@dataclass(frozen=True)
class Entry:
    slot: int
    me_victim: bool
    me_killer: bool
    killer_enemy: bool
    tinted: bool = False


def slot_rows(j: int, scale: float = 1.0) -> tuple[int, int]:
    return int((SLOT0 + PITCH * j - HALF) * scale), int((SLOT0 + PITCH * j + HALF) * scale)


def entries(crop: np.ndarray | None, tint_compensation: bool = True) -> list[Entry]:
    """Entries in a kill-feed crop at reference size (472 x 250 px; a shorter crop reads fewer slots)."""
    if crop is None:
        return []
    W = crop.shape[1]
    occupied = []
    hsv0 = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    h0, s0, v0 = (hsv0[..., i].astype(np.int16) for i in range(3))
    # Name bars are saturated and bright; brown/wood scenery fails the s/v limits.
    bars0 = ((h0 > 70) & (h0 < 100) & (s0 > 80) & (v0 > 120)) | (((h0 < 8) | (h0 > 170)) & (s0 > 130) & (v0 > 170))
    for j in range(N_SLOTS):
        y0, y1 = slot_rows(j)
        if y1 > crop.shape[0]:
            break
        if bars0[y0:y1].sum(1).mean() >= 0.20 * W:
            occupied.append((j, y0, y1))
    if not occupied:
        return []
    yellow = (h0 > YELLOW_HUE[0]) & (h0 < YELLOW_HUE[1]) & (s0 > 110) & (v0 > 160)
    tinted_yellow = ((h0 >= TINTED_HUE[0]) & (h0 <= TINTED_HUE[1]) & (s0 > 130) & (v0 > 160)
                     if tint_compensation else None)
    teal = (h0 > 70) & (h0 < 100) & (s0 > 80) & (v0 > 120)
    red = ((h0 < 8) | (h0 > 170)) & (s0 > 130) & (v0 > 170)
    out = []
    for j, y0, y1 in occupied:
        # Your portrait: columns that are yellow over most of the entry's height (yellow details in
        # other portraits, e.g. glasses, don't qualify).
        ycols = yellow[y0:y1].mean(0) > 0.5
        tinted = False
        if tinted_yellow is not None:
            wcols = (yellow | tinted_yellow)[y0:y1].mean(0) > 0.5
            tinted = int(wcols.sum()) >= 6 and int(ycols.sum()) < 6
            ycols = wcols
        right = int(ycols[int(W * 0.88):].sum())
        left = int(ycols[: int(W * 0.88)].sum())
        cols = np.where((teal | red)[y0:y1].sum(0) > 0)[0]
        x_left = int(cols[0]) if len(cols) else 0
        killer_red = red[y0:y1, x_left:x_left + 80].sum() > teal[y0:y1, x_left:x_left + 80].sum()
        out.append(Entry(j, right >= 6, left >= 6, bool(killer_red), tinted))
    return out


def death_shown(es: list[Entry]) -> int:
    return sum(e.me_victim and not e.me_killer for e in es)

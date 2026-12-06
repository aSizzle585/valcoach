"""Top bar: round timer, spike icon, team scores and the alive portraits.

- Timer: "M:SS" digits. Single reads are noisy (the translucent box shows the scene behind it);
  events/rounds.py clusters them into round starts.
- Spike: after the plant the timer is replaced by a red spike icon.
- Scores: your team left, the enemy right.
- Portraits: a dead player's portrait disappears and leaves a flat slot, so "alive" = textured.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from ..layout import View
from .digits import default_reader

# Laplacian texture of a 32x32 portrait slot (x10). On the v0.1 development match, portraits score
# >= 657 (p1) and empty slots <= 31 (p99): the cut sits far from both.
ALIVE_TEXTURE = 200.0
SPIKE_RED_FRAC = 0.18


@dataclass(frozen=True)
class TopBar:
    timer_s: int | None          # seconds on the round clock (None: unreadable / not shown)
    timer_raw: str | None
    timer_conf: float
    spike: bool                  # spike icon instead of the timer (planted)
    score: tuple[int | None, int | None]
    allies_alive: int | None
    enemies_alive: int | None
    ally_slots: tuple[bool, ...] = ()
    enemy_slots: tuple[bool, ...] = ()


def parse_clock(s: str | None) -> int | None:
    """'124' (from 1:24) -> 84 s. The colon isn't a glyph; the first digit is minutes."""
    if not s or len(s) != 3 or s[1] not in "012345":
        return None
    v = int(s[0]) * 60 + int(s[1:])
    return v if 0 <= v <= 100 + 45 else None


def spike_shown(timer_crop: np.ndarray | None) -> bool:
    if timer_crop is None:
        return False
    hsv = cv2.cvtColor(timer_crop, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    red = ((h < 8) | (h > 170)) & (s > 150) & (v > 150)
    return float(red.mean()) > SPIKE_RED_FRAC


def texture(slot: np.ndarray | None) -> float:
    if slot is None:
        return 0.0
    g = cv2.cvtColor(cv2.resize(slot, (32, 32), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    return float(np.abs(cv2.Laplacian(g.astype(np.float32), cv2.CV_32F)).mean() * 10)


def _int(s: str | None) -> int | None:
    return int(s) if s and s.isdigit() and len(s) <= 2 else None


def read(view: View) -> TopBar:
    dr = default_reader()
    raw, conf = dr.read(view.ref("timer"))
    spike = spike_shown(view.ref("timer"))
    sl, _ = dr.read(view.ref("score_l"))
    sr, _ = dr.read(view.ref("score_r"))
    allies = tuple(texture(view.ref(f"ally{i}")) > ALIVE_TEXTURE for i in range(5))
    enemies = tuple(texture(view.ref(f"enemy{i}")) > ALIVE_TEXTURE for i in range(5))
    have = view.ref("ally0") is not None
    return TopBar(None if spike else parse_clock(raw), raw, conf, spike, (_int(sl), _int(sr)),
                  sum(allies) if have else None, sum(enemies) if have else None, allies, enemies)

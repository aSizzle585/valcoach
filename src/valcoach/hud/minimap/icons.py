"""Player icons on the minimap: allies, enemies, and your own icon.

Every player icon is an agent portrait in a coloured ring with a small arrow on the ring pointing
where that player faces: teal for allies, red for enemies (when spotted), yellow for you. S3 took
the centroid of each teal blob, which at 1080p is mostly the solid arrow (the thin ring is blurred
and pale), so it landed about one icon radius off, and touching icons merged into one blob.

Here an icon is found by its **ring centre**: the colour mask is correlated with a ring-shaped
kernel and penalised for colour inside the portrait; peaks above a threshold are icons, kept apart
by non-maximum suppression, so two touching icons give two peaks. The arrow is the coloured
pixels just outside the ring; their direction from the centre is the icon's heading on screen.

All sizes are relative to the minimap ring radius (measured at 1080p: ring radius 208 px, icon
ring radius ~8 px).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np

from .geometry import R_DEV, Geometry, yellow

ICON_R_IN = 5.5 / R_DEV      # inside: the portrait
ICON_R_RING = (6.5 / R_DEV, 9.5 / R_DEV)
ICON_R_ARROW = (9.5 / R_DEV, 14.0 / R_DEV)
MIN_SCORE = 0.30             # ring coverage minus colour inside the portrait


def team_mask(hsv: np.ndarray, team: str) -> np.ndarray:
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    if team == "ally":
        return (h > 76) & (h < 102) & (s > 60) & (v > 150)
    if team == "enemy":
        return ((h < 8) | (h > 170)) & (s > 120) & (v > 140)
    if team == "me":
        return yellow(hsv)
    raise ValueError(team)


@dataclass(frozen=True)
class Icon:
    team: str
    xy: tuple[float, float]          # icon centre in crop px
    score: float
    heading: float | None = None     # screen angle of the arrow (radians, x right, y down)


class IconKernels:
    """Ring and portrait kernels for one ring radius (built once per job)."""

    def __init__(self, radius: float):
        r_out = ICON_R_ARROW[1] * radius
        n = int(math.ceil(r_out)) * 2 + 1
        c = (n - 1) / 2
        yy, xx = np.mgrid[0:n, 0:n]
        d = np.hypot(xx - c, yy - c)
        ring = ((d >= ICON_R_RING[0] * radius) & (d <= ICON_R_RING[1] * radius)).astype(np.float32)
        inner = (d < ICON_R_IN * radius).astype(np.float32)
        self.ring = ring / ring.sum()
        self.inner = inner / max(1.0, inner.sum())
        self.radius = radius
        self.nms = max(3, int(round(ICON_R_RING[1] * radius * 1.6)))


def detect(crop: np.ndarray, geo: Geometry, teams=("ally", "enemy"), kernels: IconKernels | None = None,
           hsv: np.ndarray | None = None, max_per_team: int = 5) -> list[Icon]:
    """Icons of the given teams inside the minimap viewport."""
    kernels = kernels or IconKernels(geo.radius)
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV) if hsv is None else hsv
    H, W = crop.shape[:2]
    cx, cy = geo.center
    out: list[Icon] = []
    for team in teams:
        mb = team_mask(hsv, team)
        if int(mb.sum()) < 8:
            continue
        m = mb.astype(np.float32)
        cand = []
        # The ring filter only where that colour is: one small box per blob (icons are sparse).
        pad = kernels.ring.shape[0] // 2 + 1
        n, _, stats, _ = cv2.connectedComponentsWithStats(cv2.dilate(mb.astype(np.uint8), np.ones((5, 5), np.uint8)))
        for j in range(1, n):
            x, y, w, h, area = stats[j]
            if area < 8:
                continue
            x0, y0 = max(0, x - pad), max(0, y - pad)
            x1, y1 = min(W, x + w + pad), min(H, y + h + pad)
            sub = m[y0:y1, x0:x1]
            score = cv2.filter2D(sub, -1, kernels.ring, borderType=cv2.BORDER_CONSTANT)                 - cv2.filter2D(sub, -1, kernels.inner, borderType=cv2.BORDER_CONSTANT)
            peaks = cv2.dilate(score, np.ones((kernels.nms, kernels.nms), np.uint8))
            ys, xs = np.nonzero((score >= peaks - 1e-6) & (score >= MIN_SCORE))
            cand += [(float(score[yy, xx]), int(xx + x0), int(yy + y0)) for yy, xx in zip(ys, xs, strict=True)]
        cand.sort(reverse=True)
        kept: list[tuple[float, int, int]] = []
        for sc, x, y in cand:
            if math.hypot(x - cx, y - cy) > geo.radius:
                continue
            if all(math.hypot(x - kx, y - ky) >= kernels.nms for _, kx, ky in kept):
                kept.append((float(sc), int(x), int(y)))
            if len(kept) >= max_per_team:
                break
        for sc, x, y in kept:
            xy = _refine(m, x, y, kernels)
            out.append(Icon(team, xy, sc, _heading(m, xy, kernels)))
    return out


def _refine(m: np.ndarray, x: int, y: int, k: IconKernels) -> tuple[float, float]:
    """Sub-pixel centre: the centroid of ring-band mask pixels around the peak."""
    r0, r1 = ICON_R_RING[0] * k.radius - 1, ICON_R_RING[1] * k.radius + 1
    n = int(math.ceil(r1)) + 1
    y0, x0 = max(0, y - n), max(0, x - n)
    sub = m[y0:y + n + 1, x0:x + n + 1]
    yy, xx = np.mgrid[y0:y0 + sub.shape[0], x0:x0 + sub.shape[1]]
    d = np.hypot(xx - x, yy - y)
    w = sub * ((d >= r0) & (d <= r1))
    if w.sum() < 4:
        return float(x), float(y)
    # the arrow side has extra mask pixels; balance by using the ring's symmetric extent
    return float(0.5 * x + 0.5 * (w * xx).sum() / w.sum()), float(0.5 * y + 0.5 * (w * yy).sum() / w.sum())


def _heading(m: np.ndarray, xy: tuple[float, float], k: IconKernels) -> float | None:
    a0, a1 = ICON_R_ARROW[0] * k.radius, ICON_R_ARROW[1] * k.radius
    n = int(math.ceil(a1)) + 1
    x, y = int(round(xy[0])), int(round(xy[1]))
    y0, x0 = max(0, y - n), max(0, x - n)
    sub = m[y0:y + n + 1, x0:x + n + 1]
    yy, xx = np.mgrid[y0:y0 + sub.shape[0], x0:x0 + sub.shape[1]]
    dx, dy = xx - xy[0], yy - xy[1]
    d = np.hypot(dx, dy)
    w = sub * ((d >= a0) & (d <= a1))
    if w.sum() < 2:
        return None
    return float(math.atan2((w * dy).sum(), (w * dx).sum()))


def to_map(xy: tuple[float, float], geo: Geometry, k: float, theta: float, p: np.ndarray) -> np.ndarray:
    """A crop pixel to map-image px through the tracker's transform: g = p + R(-theta)(o - c) / k."""
    rel = np.array([xy[0] - geo.center[0], xy[1] - geo.center[1]])
    ct, st = math.cos(-theta), math.sin(-theta)
    return p + np.array([ct * rel[0] - st * rel[1], st * rel[0] + ct * rel[1]]) / k


def heading_to_map(heading: float, theta: float) -> float:
    """A screen heading to an angle in map-image coordinates (undo the minimap's rotation)."""
    return heading - theta

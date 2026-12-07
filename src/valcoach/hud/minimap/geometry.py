"""Where the minimap is inside its capture crop, and which mode it's in, from the crops alone.

No settings: everything comes from sampled live-round crops of one match.
- **Your icon's home:** every yellow pixel votes; in a player-centered minimap one spot gets
  nearly all votes.
- **Ring:** the minimap's outline is static while the scenery behind it changes, so it is sharp in
  the average of many frames. With the icon at home, the ring is searched around it (centre +
  radius with the sharpest edge). Without a home (non-centered), the viewport is where map floor
  shows up in the samples, and its bounding circle is used.
- **Map moves?** the map floor inside the viewport changes between frames 1 s apart in centered or
  rotating modes, and stays put on a fixed, non-centered minimap.
- **Rotating?** decided by the tracker after the first rounds: on a fixed minimap the recovered
  rotation stays constant within a round.

All sizes are relative to the ring radius, so the same rules hold at any resolution or minimap
size. The S3 constants were measured at 1080p with a 208 px radius.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field

import cv2
import numpy as np

R_DEV = 208.0                  # ring radius on the 1080p development match (S3)
ICON_R = 16.0 / R_DEV          # your icon, masked out of the match (centered modes)
COLOR_DILATE = 5.0 / R_DEV     # coloured pixels (icons, abilities) are masked with this margin


@dataclass
class Geometry:
    center: tuple[float, float]          # ring centre in crop px (native)
    radius: float                        # viewport radius in crop px
    centered: bool                       # your icon stays at the centre
    map_moves: bool                      # the map moves under the viewport (centered or rotating)
    rotating: bool | None = None         # set by the tracker after the first rounds
    icon_home: tuple[float, float] | None = None
    confidence: float = 0.0
    notes: dict = field(default_factory=dict)

    @property
    def mode(self) -> str:
        rot = {True: "rotating", False: "fixed", None: "unknown"}[self.rotating]
        return f"{rot}-{'centered' if self.centered else 'free'}"

    def to_json(self) -> dict:
        d = asdict(self)
        d["center"], d["icon_home"] = list(self.center), list(self.icon_home) if self.icon_home else None
        return d

    @classmethod
    def from_json(cls, d: dict) -> Geometry:
        return cls(tuple(d["center"]), float(d["radius"]), bool(d["centered"]), bool(d["map_moves"]),
                   d.get("rotating"), tuple(d["icon_home"]) if d.get("icon_home") else None,
                   float(d.get("confidence", 0.0)), dict(d.get("notes", {})))

    def scaled(self, f: float) -> Geometry:
        """The same geometry for crops scaled by f (e.g. layout.json stores reference px)."""
        ih = (self.icon_home[0] * f, self.icon_home[1] * f) if self.icon_home else None
        return Geometry((self.center[0] * f, self.center[1] * f), self.radius * f, self.centered,
                        self.map_moves, self.rotating, ih, self.confidence, dict(self.notes))


# -- per-frame features ---------------------------------------------------------------------------
def yellow(hsv: np.ndarray) -> np.ndarray:
    """Your icon's yellow. It's pale at 1080p (saturation ~60-110 on the v0.1 match, where S3's
    s > 110 caught only part of it); the khaki site tint stays below the brightness bound."""
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    return (h > 18) & (h < 36) & (s > 55) & (v > 165)


def floor_and_colored(crop: np.ndarray, radius: float = R_DEV) -> tuple[np.ndarray, np.ndarray]:
    """(map floor 0/1, coloured pixels to ignore: icons, abilities, pings)."""
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    s, v = hsv[..., 1], hsv[..., 2]
    floor = ((s < 70) & (v > 95) & (v < 240)).astype(np.float32)
    k = max(3, int(round(COLOR_DILATE * radius)) | 1)
    colored = cv2.dilate(((s >= 90) & (v > 80)).astype(np.uint8), np.ones((k, k), np.uint8)) > 0
    return floor, colored


class Masks:
    """Static masks for one geometry and crop size (computed once per job)."""

    def __init__(self, geo: Geometry, shape: tuple[int, int]):
        h, w = shape
        yy, xx = np.mgrid[0:h, 0:w]
        d = np.hypot(xx - geo.center[0], yy - geo.center[1])
        inner = ICON_R * geo.radius if geo.centered else 0.0
        self.viewport = (d < geo.radius) & (d > inner)
        self.geo = geo


def features(crop: np.ndarray, masks: Masks) -> tuple[np.ndarray, np.ndarray]:
    """(floor * valid, valid) as float32 crops: what the tracker matches."""
    floor, colored = floor_and_colored(crop, masks.geo.radius)
    valid = (masks.viewport & ~colored).astype(np.float32)
    return floor * valid, valid


# -- detection -------------------------------------------------------------------------------------
def _ring_profile(mag: np.ndarray, c: np.ndarray, lo_frac: float = 0.6) -> tuple[float, float]:
    """(sharpness, radius) of the strongest outer ring around c in a gradient-magnitude image."""
    H, W = mag.shape
    rmax = int(min(c[0], W - c[0], c[1], H - c[1]))
    if rmax < 20:
        return -1.0, 0.0
    yy, xx = np.mgrid[0:H, 0:W]
    d = np.hypot(xx - c[0], yy - c[1]).astype(int).ravel()
    sums = np.bincount(d, weights=mag.ravel(), minlength=rmax + 1)[:rmax]
    cnts = np.bincount(d, minlength=rmax + 1)[:rmax]
    prof = sums / np.maximum(cnts, 1)
    lo = int(lo_frac * rmax)
    r = lo + int(np.argmax(prof[lo:]))
    sharp = float(prof[r] - np.median(prof[max(lo, r - 15):r + 15]))
    return sharp, float(r)


def detect(crops: Sequence[np.ndarray]) -> Geometry:
    """Ring and mode from sampled live-round crops (100-300 spread over a match is plenty)."""
    if len(crops) < 10:
        raise ValueError("need at least 10 minimap crops")
    H, W = crops[0].shape[:2]
    freq = np.zeros((H, W), np.float32)
    gsum = np.zeros((H, W), np.float32)
    hsvs = []
    for c in crops:
        hsv = cv2.cvtColor(c, cv2.COLOR_BGR2HSV)
        hsvs.append(hsv)
        freq += yellow(hsv)
        gsum += cv2.cvtColor(c, cv2.COLOR_BGR2GRAY).astype(np.float32)
    freq /= len(crops)
    mean = gsum / len(crops)
    mag = np.hypot(cv2.Sobel(mean, cv2.CV_32F, 1, 0), cv2.Sobel(mean, cv2.CV_32F, 0, 1))

    # Icon home: the densest yellow spot. Centered = it's there in a good share of frames.
    blur = cv2.GaussianBlur(freq, (0, 0), 2.0)
    _, peak, _, ploc = cv2.minMaxLoc(blur)
    hot = freq > 0.5 * freq.max() if freq.max() > 0 else np.zeros_like(freq, bool)
    n, lab, stats, cents = cv2.connectedComponentsWithStats(hot.astype(np.uint8))
    icon = None
    if n > 1:
        j = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        icon = np.array(cents[j], float)

    best = (-1.0, None, 0.0)
    if icon is not None and peak > 0.05:
        step = max(1, int(round(H / 360)))
        span = int(round(12 * H / 720))
        for dy in range(-span, span + 1, 2 * step):
            for dx in range(-span, span + 1, 2 * step):
                c = icon + (dx, dy)
                sharp, r = _ring_profile(mag, c)
                if sharp > best[0]:
                    best = (sharp, c, r)
        # refine at 1 px
        _, c0, _ = best
        for dy in range(-step, step + 1):
            for dx in range(-step, step + 1):
                c = c0 + (dx, dy)
                sharp, r = _ring_profile(mag, c)
                if sharp > best[0]:
                    best = (sharp, c, r)
    sharp, center, radius = best
    centered = False
    home_frac = 0.0
    if center is not None:
        cy, cx = int(round(center[1])), int(round(center[0]))
        w = max(3, int(round(6 * radius / R_DEV)))
        home_frac = float(freq[max(0, cy - w):cy + w + 1, max(0, cx - w):cx + w + 1].max())
        centered = home_frac > 0.1 and float(np.linalg.norm(icon - center)) < 12 * radius / R_DEV
    if not centered:
        # Non-centered: the viewport is where map floor shows up; take its bounding circle.
        ff = np.zeros((H, W), np.float32)
        for hsv in hsvs:
            s, v = hsv[..., 1], hsv[..., 2]
            ff += (s < 70) & (v > 95) & (v < 240)
        ff /= len(hsvs)
        mask = (ff > 0.05).astype(np.uint8)
        n, lab, stats, _ = cv2.connectedComponentsWithStats(mask)
        if n > 1:
            j = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
            ys, xs = np.nonzero(lab == j)
            (cx, cy), rr = cv2.minEnclosingCircle(np.column_stack([xs, ys]).astype(np.float32))
            # the ring (if any) close to that circle sharpens the estimate
            s2, r2 = _ring_profile(mag, np.array([cx, cy]), lo_frac=0.5)
            center, radius = np.array([cx, cy]), (r2 if s2 > 0 and abs(r2 - rr) < 0.1 * rr else rr)
            sharp = max(sharp, s2)
        elif center is None:
            center, radius = np.array([W / 2, W / 2]), W / 2 * 0.9

    radius = float(radius) - 2.0 * radius / R_DEV   # stay inside the ring's own line
    geo = Geometry((float(center[0]), float(center[1])), radius, bool(centered), True,
                   None, tuple(icon.tolist()) if icon is not None else None, round(float(sharp), 3),
                   {"icon_home_fraction": round(home_frac, 3), "samples": len(crops)})
    geo.map_moves = map_moves(crops, geo)
    return geo


def map_moves(crops: Sequence[np.ndarray], geo: Geometry, gap: int = 1) -> bool:
    """Does the map floor change between samples `gap` apart? The samples are the archive's
    keyframes in time order (1 s apart within a round); pairs across a round break are outliers
    that the median ignores."""
    m = Masks(geo, crops[0].shape[:2]).viewport
    sims = []
    for a, b in zip(crops[:-gap], crops[gap:], strict=False):
        fa, _ = floor_and_colored(a, geo.radius)
        fb, _ = floor_and_colored(b, geo.radius)
        x, y = fa[m], fb[m]
        if x.std() > 0 and y.std() > 0:
            sims.append(float(np.corrcoef(x, y)[0, 1]))
    corr = float(np.median(sims)) if sims else 0.0
    geo.notes["map_floor_corr"] = round(corr, 3)
    return corr < 0.9


def rotating_from_thetas(per_round: Sequence[Sequence[float]]) -> bool | None:
    """Rotating if the recovered rotation spreads within rounds (circular std > 10 degrees)."""
    stds = []
    for th in per_round:
        th = np.asarray(th, float)
        if len(th) < 8:
            continue
        rr = math.hypot(np.cos(th).mean(), np.sin(th).mean())
        stds.append(math.degrees(math.sqrt(-2 * math.log(max(rr, 1e-9)))))
    if not stds:
        return None
    return bool(np.median(stds) > 10)

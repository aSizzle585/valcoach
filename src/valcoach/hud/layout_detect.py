"""Automatic layout detection: no settings, no calibration step.

From a few full-screen native frames (Phase 4 takes them with one full-resolution grab at match
start; replay takes them from the recording):
1. **Game area**: the 16:9 picture inside any black bars (16:10 letterbox, 21:9/32:9 pillarbox),
   the median over the frames, so one dark scene can't shrink it.
2. **HUD scale**: the top bar's static outline (timer and score boxes) is matched against a
   gradient template at scales 0.80-1.25 around its anchor (the top centre). The best scale wins
   if its correlation is clearly above chance; otherwise the default layout is kept and flagged
   (`source = "default"`, low confidence), and recording carries on.

`verify` scores an existing layout on capture-region views (archives, the live tap), so a cached
`layout.json` is re-checked at the start of each match without any full frame.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from .layout import ELEMENTS, Layout, View, fit_16x9

TEMPLATE = Path(__file__).resolve().parent / "templates" / "topbar.json"
SCALES = tuple(round(0.80 + 0.01 * i, 2) for i in range(46))
MIN_CORR = 0.35           # the v0.1 match scores ~0.6-0.8 on live frames; scenery alone < 0.2
BLACK = 12


def gradient(img: np.ndarray) -> np.ndarray:
    """Gradient magnitude at half the reference size, normalised (the template's representation)."""
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32) if img.ndim == 3 else img.astype(np.float32)
    g = cv2.resize(g, (g.shape[1] // 2, g.shape[0] // 2), interpolation=cv2.INTER_AREA)
    m = cv2.magnitude(cv2.Sobel(g, cv2.CV_32F, 1, 0), cv2.Sobel(g, cv2.CV_32F, 0, 1))
    return m / (m.max() + 1e-6)


@lru_cache(maxsize=1)
def template() -> np.ndarray:
    d = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    return np.array(d["data"], np.float32).reshape(d["shape"])


def correlation(a: np.ndarray, b: np.ndarray) -> float:
    a = (a - a.mean()) / (a.std() + 1e-6)
    b = (b - b.mean()) / (b.std() + 1e-6)
    return float((a * b).mean())


def game_area(frame: np.ndarray, thresh: int = BLACK) -> tuple[int, int, int, int]:
    """(x0, y0, x1, y1) of the 16:9 picture inside black bars."""
    g = frame.max(axis=2) if frame.ndim == 3 else frame
    cols = np.where(g.max(axis=0) > thresh)[0]
    rows = np.where(g.max(axis=1) > thresh)[0]
    H, W = g.shape
    if not len(cols) or not len(rows):
        return fit_16x9((0, 0, W, H))
    # Snap to 16:9 around the centre of what's lit: a dark scene edge must not shrink the area.
    return fit_16x9((int(cols[0]), int(rows[0]), int(cols[-1]) + 1, int(rows[-1]) + 1))


def topbar_score(view: View) -> float:
    """How well the top bar's outline matches the template at this view's layout."""
    img = view.ref("topbar")
    if img is None:
        return 0.0
    return correlation(gradient(img), template())


def detect(frames: Sequence[np.ndarray]) -> Layout:
    """A layout from full-screen native frames (BGR)."""
    if not frames:
        raise ValueError("no frames")
    H, W = frames[0].shape[:2]
    areas = np.array([game_area(f) for f in frames])
    area = tuple(int(v) for v in np.median(areas, axis=0))
    area = fit_16x9(area)
    full = {"full": frames}

    def score(scale: float) -> float:
        lay = Layout((W, H), area, scale)
        vals = [topbar_score(View({"top": f}, {"top": (0, 0)}, lay)) for f in full["full"]]
        return float(np.median(vals))

    # Coarse to fine: every 5th scale, then the neighbours of the best.
    coarse = {s: score(s) for s in SCALES[::5]}
    best = max(coarse, key=coarse.get)
    fine = {s: score(s) for s in SCALES if abs(s - best) <= 0.05}
    fine.update(coarse)
    best = max(fine, key=fine.get)
    corr = fine[best]
    notes = {"frames": len(frames), "topbar_corr": round(corr, 3),
             "area_spread_px": int(np.abs(areas - np.median(areas, axis=0)).max())}
    if corr < MIN_CORR:
        lay = Layout((W, H), area, 1.0, "default", corr, {**notes, "fallback": "top bar not found"})
        return lay
    scale = 1.0 if abs(best - 1.0) <= 0.015 else best
    return Layout((W, H), area, scale, "detected", round(corr, 3), notes)


def verify(views: Sequence[View]) -> float:
    """Median top-bar match of a layout on capture-region views (re-checking a cached layout)."""
    vals = [topbar_score(v) for v in views]
    return float(np.median(vals)) if vals else 0.0


def ensure(screen: tuple[int, int], frames: Sequence[np.ndarray] = (), views: Sequence[View] = (),
           path: Path | None = None) -> Layout:
    """The start-of-match check. A cached layout for this screen that still matches the top bar on
    `views` is kept; otherwise one is detected from `frames` (full native frames) and cached. With
    neither, the default layout is returned (and not cached), so recording always carries on."""
    from ..core import paths

    path = path or paths.layout_file()
    cached = Layout.load(path)
    if cached is not None and tuple(cached.screen) == tuple(screen):
        if not views:
            return cached
        relaid = [View(v.crops, v.origins, cached, v.t, v.index) for v in views]
        if verify(relaid) >= MIN_CORR:
            return cached
    if frames:
        lay = detect(frames)
        if lay.source == "detected":
            lay.save(path)
        return lay
    return Layout.default(screen)

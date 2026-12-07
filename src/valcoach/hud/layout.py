"""Where everything is on screen: the game area, the HUD scale, and every HUD element.

Every element is a box in *reference pixels*: a 16:9 game area 1920x1080 with the default HUD
size. It is mapped to the real screen through
- the game area (the 16:9 picture inside any black bars: 16:10 letterbox, 21:9/32:9 pillarbox),
- the HUD scale (1.0 = default), applied around the element's anchor, the screen point Valorant
  pins that part of the HUD to (the top bar to the top centre, the kill feed to the top right).

The recorder crops four native-resolution *capture regions* (top bar, kill feed, minimap, bottom
bar). Readers cut their elements out of those crops with `View`, resized to reference pixels, so
one set of thresholds and templates serves every resolution. The crops themselves are native: only
this in-memory resize to the reference size happens, never a downscaled or compressed recording.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

REF_W, REF_H = 1920, 1080

ANCHORS: dict[str, tuple[float, float]] = {
    "top_left": (0, 0), "top_center": (REF_W / 2, 0), "top_right": (REF_W, 0),
    "bottom_left": (0, REF_H), "bottom_center": (REF_W / 2, REF_H), "bottom_right": (REF_W, REF_H),
}


@dataclass(frozen=True)
class Element:
    region: str                                  # the capture region that contains it
    box: tuple[float, float, float, float]       # x0, y0, x1, y1 in reference pixels
    anchor: str

    @property
    def size(self) -> tuple[int, int]:
        x0, y0, x1, y1 = self.box
        return round(x1 - x0), round(y1 - y0)


# Capture regions: what the recorder crops (the same boxes as recorder.settings.HUD_REGIONS
# on a full-screen 16:9 game, checked by a test).
REGIONS: dict[str, Element] = {
    "top": Element("top", (390, 0, 1530, 110), "top_center"),            # timer, scores, portraits
    "killfeed": Element("killfeed", (1380, 80, 1920, 700), "top_right"),  # kill feed, recap, combat report
    "minimap": Element("minimap", (0, 0, 480, 720), "top_left"),         # minimap, buy-menu team panel
    "bottom": Element("bottom", (0, 940, 1920, 1080), "bottom_center"),  # chat, health, abilities, credits
}

# Elements the readers use (measured on the v0.1 1080p recording and native 1440p Range captures).
ALLY_X = (466, 532, 598, 664, 730)
ENEMY_X = (1190, 1256, 1322, 1388, 1454)
PORTRAIT_Y, PORTRAIT_HALF = 50, 16

ELEMENTS: dict[str, Element] = {
    "timer": Element("top", (900, 22, 1020, 74), "top_center"),
    "score_l": Element("top", (790, 28, 855, 72), "top_center"),
    "score_r": Element("top", (1065, 28, 1130, 72), "top_center"),
    "topbar": Element("top", (760, 14, 1160, 96), "top_center"),     # scores + timer: layout anchor
    "killfeed": Element("killfeed", (1440, 90, 1912, 340), "top_right"),
    "combat": Element("killfeed", (1508, 262, 1902, 700), "top_right"),
    "health": Element("bottom", (570, 1000, 660, 1052), "bottom_center"),
    "abilities": Element("bottom", (735, 985, 1185, 1075), "bottom_center"),
    "ammo": Element("bottom", (1270, 1000, 1390, 1052), "bottom_center"),
    "credits": Element("bottom", (1780, 1030, 1880, 1058), "bottom_right"),
}
for _i, _x in enumerate(ALLY_X):
    ELEMENTS[f"ally{_i}"] = Element("top", (_x - PORTRAIT_HALF, PORTRAIT_Y - PORTRAIT_HALF,
                                            _x + PORTRAIT_HALF, PORTRAIT_Y + PORTRAIT_HALF), "top_center")
for _i, _x in enumerate(ENEMY_X):
    ELEMENTS[f"enemy{_i}"] = Element("top", (_x - PORTRAIT_HALF, PORTRAIT_Y - PORTRAIT_HALF,
                                             _x + PORTRAIT_HALF, PORTRAIT_Y + PORTRAIT_HALF), "top_center")


@dataclass(frozen=True)
class Layout:
    screen: tuple[int, int]
    area: tuple[int, int, int, int]              # game area in screen pixels: x0, y0, x1, y1
    hud_scale: float = 1.0
    source: str = "default"                      # default | detected | manual
    confidence: float = 0.0
    notes: dict = field(default_factory=dict)
    # Minimap geometry (reference px), mode and zoom per map, found after the first match (3b).
    minimap: dict = field(default_factory=dict)

    @classmethod
    def default(cls, screen: tuple[int, int]) -> Layout:
        """Full-screen 16:9 game, default HUD size: the starting guess before detection."""
        w, h = screen
        return cls(screen, fit_16x9((0, 0, w, h)))

    @property
    def px_per_ref(self) -> float:
        return (self.area[3] - self.area[1]) / REF_H

    def to_screen(self, el: Element) -> tuple[float, float, float, float]:
        """An element's box in (float) screen pixels."""
        ax, ay = ANCHORS[el.anchor]
        s, k = self.px_per_ref, self.hud_scale
        x0, y0 = self.area[0], self.area[1]
        bx0, by0, bx1, by1 = el.box
        return (x0 + (ax + (bx0 - ax) * k) * s, y0 + (ay + (by0 - ay) * k) * s,
                x0 + (ax + (bx1 - ax) * k) * s, y0 + (ay + (by1 - ay) * k) * s)

    def capture_regions(self) -> dict[str, tuple[float, float, float, float]]:
        """The recorder's crop boxes for this layout, as fractions of the screen (clamped)."""
        w, h = self.screen
        out = {}
        for name, el in REGIONS.items():
            x0, y0, x1, y1 = self.to_screen(el)
            out[name] = (max(0.0, x0 / w), max(0.0, y0 / h), min(1.0, x1 / w), min(1.0, y1 / h))
        return out

    # -- persistence (layout.json) ------------------------------------------------------------
    def to_json(self) -> dict:
        d = asdict(self)
        d["screen"], d["area"] = list(self.screen), list(self.area)
        return d

    @classmethod
    def from_json(cls, d: Mapping) -> Layout:
        return cls(tuple(d["screen"]), tuple(d["area"]), float(d.get("hud_scale", 1.0)),
                   d.get("source", "default"), float(d.get("confidence", 0.0)), dict(d.get("notes", {})),
                   dict(d.get("minimap", {})))

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.to_json(), indent=1), encoding="utf-8")
        tmp.replace(path)

    @classmethod
    def load(cls, path: Path) -> Layout | None:
        try:
            return cls.from_json(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, TypeError):
            return None


def fit_16x9(box: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """The largest 16:9 box centred in `box`."""
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    if w * 9 > h * 16:
        w2 = round(h * 16 / 9)
        x0 = x0 + (w - w2) // 2
        return x0, y0, x0 + w2, y1
    h2 = round(w * 9 / 16)
    y0 = y0 + (h - h2) // 2
    return x0, y0, x1, y0 + h2


@dataclass
class View:
    """One HUD moment: the native capture-region crops plus where they sit on screen.

    `crops` maps region name -> BGR array; `origins` maps region name -> (x, y) of the crop's
    top-left corner on screen. `ref(name)` returns an element resized to reference pixels."""
    crops: Mapping[str, np.ndarray]
    origins: Mapping[str, tuple[int, int]]
    layout: Layout
    t: float = 0.0
    index: int = 0
    _cache: dict = field(default_factory=dict, repr=False)

    def native(self, name: str) -> np.ndarray | None:
        """The element at native resolution (None if its region wasn't captured)."""
        el = ELEMENTS.get(name) or REGIONS[name]
        crop = self.crops.get(el.region)
        if crop is None:
            return None
        ox, oy = self.origins[el.region]
        x0, y0, x1, y1 = self.layout.to_screen(el)
        H, W = crop.shape[:2]
        a, b = max(0, int(round(x0 - ox))), max(0, int(round(y0 - oy)))
        c, d = min(W, int(round(x1 - ox))), min(H, int(round(y1 - oy)))
        if c - a < 2 or d - b < 2:
            return None
        return crop[b:d, a:c]

    def ref(self, name: str) -> np.ndarray | None:
        """The element resized to its reference size (area averaging when shrinking)."""
        if name in self._cache:
            return self._cache[name]
        import cv2

        el = ELEMENTS.get(name) or REGIONS[name]
        img = self.native(name)
        if img is not None:
            size = el.size
            if img.shape[1] != size[0] or img.shape[0] != size[1]:
                shrink = img.shape[1] > size[0]
                img = cv2.resize(img, size, interpolation=cv2.INTER_AREA if shrink else cv2.INTER_LINEAR)
        self._cache[name] = img
        return img


def region_origins(layout: Layout, regions: Mapping[str, tuple[float, float, float, float]] | None = None
                   ) -> dict[str, tuple[int, int]]:
    """Top-left screen corner of each capture crop, with the recorder's even-pixel rounding."""
    from ..recorder.tap import crop_box

    regions = regions or layout.capture_regions()
    w, h = layout.screen
    return {n: (b.x, b.y) for n, b in ((n, crop_box(n, f, w, h)) for n, f in regions.items())}

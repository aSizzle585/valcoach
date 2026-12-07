"""A map's minimap image as a matching reference.

The image's alpha channel is the map floor. Matching runs on a binary floor image at 1/Q of the
1024-px image (Q = 8 for the coarse search, 4 for the fine one), padded so a minimap that shows
the edge of the map can still be placed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from ...gamedata.maps import IMAGE_PX, MapInfo

LEVELS = (16, 8, 4)    # image px per matching px: whole-map search, local search, refinement
PAD_IMG = 800          # padding around the map, in image px
WALK_MARGIN_M = 3.0    # how far off the drawn floor a player position may be (ledges, drawing error)


@dataclass
class MapRef:
    info: MapInfo
    floor: dict[int, np.ndarray] = field(default_factory=dict)   # Q -> padded floor image (float32 0/1)
    walk: dict[int, np.ndarray] = field(default_factory=dict)    # Q -> where a player can stand (bool)

    @classmethod
    def from_png(cls, info: MapInfo, png: Path) -> MapRef:
        img = cv2.imread(str(png), cv2.IMREAD_UNCHANGED)
        if img is None:
            raise FileNotFoundError(png)
        alpha = img[..., 3] if img.ndim == 3 and img.shape[2] == 4 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        return cls.from_floor(info, (alpha > 0).astype(np.float32))

    @classmethod
    def from_floor(cls, info: MapInfo, floor: np.ndarray) -> MapRef:
        """From a floor image (any size, square): resized to the 1024-px image grid first."""
        if floor.shape[:2] != (IMAGE_PX, IMAGE_PX):
            floor = cv2.resize(floor.astype(np.float32), (IMAGE_PX, IMAGE_PX), interpolation=cv2.INTER_AREA)
        out, walk = {}, {}
        for q in LEVELS:
            small = cv2.resize(floor.astype(np.float32), (IMAGE_PX // q, IMAGE_PX // q), interpolation=cv2.INTER_AREA)
            p = PAD_IMG // q
            out[q] = cv2.copyMakeBorder(small, p, p, p, p, cv2.BORDER_CONSTANT, value=0)
            r = max(1, int(round(WALK_MARGIN_M * info.px_per_m / q)))
            ker = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))
            walk[q] = cv2.dilate((out[q] > 0.5).astype(np.uint8), ker) > 0
        return cls(info, out, walk)

    def pad(self, q: int) -> int:
        return PAD_IMG // q

    @classmethod
    def load(cls, info: MapInfo, offline: bool = False) -> MapRef:
        from ...gamedata.maps import minimap_png

        return cls.from_png(info, minimap_png(info, offline=offline))

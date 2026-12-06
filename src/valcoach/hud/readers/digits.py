"""White HUD digits: top-hat glyph segmentation + nearest template by normalised correlation.

Glyphs are size-normalised (14x22), so the same templates read the timer, the scores and, with
their own glyph filters, the bottom-bar numbers. No OCR and no ML.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

GLYPH = (14, 22)
TEMPLATES = Path(__file__).resolve().parents[1] / "templates" / "digits.json"


def glyphs(crop: np.ndarray, min_h_frac: float = 0.45, max_h_frac: float = 1.0, bright: int = 150,
           tophat: int = 30) -> list[tuple[int, np.ndarray]]:
    """White digits in a BGR crop -> [(x, normalised glyph)], left to right."""
    g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
    # Top-hat keeps thin bright strokes and drops the smooth (sometimes bright) background showing
    # through the translucent HUD boxes. Kernel ~ 1/4 of the crop height.
    k = max(5, crop.shape[0] // 4) | 1
    th = cv2.morphologyEx(g, cv2.MORPH_TOPHAT, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    bw = ((th > tophat) & (g > bright)).astype(np.uint8) * 255
    n, _, stats, _ = cv2.connectedComponentsWithStats(bw)
    out = []
    H = crop.shape[0]
    for j in range(1, n):
        x, y, w, h, area = stats[j]
        if h < min_h_frac * H or h > max_h_frac * H or w > h or area < 15:
            continue
        out.append((int(x), cv2.resize(g[y:y + h, x:x + w], GLYPH).astype(np.float32) / 255))
    return sorted(out, key=lambda t: t[0])


class DigitReader:
    """Nearest template by normalised correlation. Several templates per digit; label "x" marks
    background clutter that passed the glyph filter (dropped)."""

    def __init__(self, labels: list[str], templates: np.ndarray):
        self.labels = list(labels)
        T = np.asarray(templates, np.float32).reshape(len(self.labels), -1)
        self.T = (T - T.mean(1, keepdims=True)) / (T.std(1, keepdims=True) + 1e-6)

    def classify(self, glyph: np.ndarray) -> tuple[str, float]:
        v = glyph.ravel()
        v = (v - v.mean()) / (v.std() + 1e-6)
        sc = self.T @ v / len(v)
        k = int(sc.argmax())
        return self.labels[k], float(sc[k])

    def read(self, crop: np.ndarray | None, **glyph_kw) -> tuple[str | None, float]:
        """The digit string in `crop` and the weakest glyph's score (0 = nothing read)."""
        if crop is None:
            return None, 0.0
        s, conf = "", 1.0
        for _, gl in glyphs(crop, **glyph_kw):
            label, score = self.classify(gl)
            if label == "x":
                continue
            s += label
            conf = min(conf, score)
        return (s or None), (conf if s else 0.0)


@lru_cache(maxsize=1)
def default_reader() -> DigitReader:
    d = json.loads(TEMPLATES.read_text(encoding="utf-8"))
    return DigitReader(d["labels"], np.array(d["templates"], np.float32))

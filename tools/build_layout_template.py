"""Builds src/valcoach/hud/templates/topbar.json, the layout detector's anchor (dev-only).

The template is the gradient magnitude of the median top bar (scores + timer boxes, no names)
over the live rounds of the v0.1 development match, so the digits and the scenery behind the
translucent boxes average out and the boxes' static outlines remain. Never built from the
held-out matches.

    .venv\\Scripts\\python tools\\build_layout_template.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from hud_accuracy import V01_KEY, V01_VIDEO, load_truth  # noqa: E402
from valcoach.hud.layout_detect import TEMPLATE, gradient  # noqa: E402
from valcoach.hud.sources import video_views  # noqa: E402

V01_OFFSET_S = 1.3  # video time - game time for the v0.1 match (Phase 0 alignment; Phase 3 fit 1.306)


def main() -> int:
    tr = load_truth(V01_KEY).shifted(V01_OFFSET_S)
    live = [(r.start + 3, (r.end or r.start + 60) - 3) for r in tr.rounds]
    crops = []
    for v in video_views(V01_VIDEO, fps=1):
        if any(a <= v.t <= b for a, b in live):
            crops.append(v.ref("topbar"))
    med = np.median(np.stack(crops), axis=0).astype(np.uint8)
    g = gradient(med)
    TEMPLATE.write_text(json.dumps({
        "source": f"v0.1 Haven recording (1080p), median of {len(crops)} live-round frames at 1 fps (development set)",
        "shape": list(g.shape), "data": [round(float(x), 3) for x in g.ravel()]}, separators=(",", ":")),
        encoding="utf-8")
    print(f"{len(crops)} frames -> {TEMPLATE} {g.shape}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

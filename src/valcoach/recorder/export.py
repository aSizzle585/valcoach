"""Cutting a clip out of protected segments: concatenate with stream copy, no re-encode.

Export waits for the match to end (R3): it calls `gate.require_post_match()` first.
The clip starts on the keyframe at or before t0 (keyframes are 1 s apart), and the returned
facts say exactly where it starts, so clip-relative times can be converted back.
"""

from __future__ import annotations

import math
from pathlib import Path

from ..core import ffmpeg as ffm
from ..core import gate
from .ring import read_manifest

KEYFRAME_S = 1.0
CONTIGUOUS_TOLERANCE_S = 0.25


def contiguous_run(rows: list[dict], t0: float, t1: float) -> list[dict]:
    """The protected segments covering [t0, t1], stopping at the first gap after t0."""
    hit = [r for r in rows if r["end"] > t0 and r["start"] < t1]
    if not hit:
        return []
    run = [hit[0]]
    for r in hit[1:]:
        if r["start"] - run[-1]["end"] > CONTIGUOUS_TOLERANCE_S:
            break  # a recording gap (ffmpeg restart): the clip ends here
        run.append(r)
    return run


def export_window(retained: Path, t0: float, t1: float, out: Path, ff: ffm.FFmpeg | None = None) -> dict:
    """Writes out (mp4) covering [t0, t1] of the recorder clock from segments protected into `retained`."""
    gate.require_post_match()
    retained, out = Path(retained), Path(out)
    rows = contiguous_run(read_manifest(retained), t0, t1)
    if not rows:
        raise ValueError(f"no protected video covers {t0:.1f}-{t1:.1f}s in {retained}")
    ff = ff or ffm.resolve()
    first = rows[0]
    start = max(t0, first["start"])
    # Snap down to a keyframe: stream copy can only start on one.
    kstart = first["start"] + math.floor((start - first["start"]) / KEYFRAME_S + 1e-6) * KEYFRAME_S
    end = min(t1, rows[-1]["end"])
    out.parent.mkdir(parents=True, exist_ok=True)
    lst = out.with_suffix(".concat.txt")
    lines = []
    for r in rows:
        p = (retained / r["file"]).resolve().as_posix().replace("'", r"'\''")
        lines.append(f"file '{p}'")
    lst.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        res = ffm.run([str(ff.ffmpeg), "-hide_banner", "-loglevel", "error", "-y",
                       "-f", "concat", "-safe", "0", "-ss", f"{kstart - first['start']:.3f}", "-i", str(lst),
                       "-t", f"{end - kstart:.3f}", "-map", "0:v", "-c", "copy",
                       "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", str(out)], timeout=120)
    finally:
        lst.unlink(missing_ok=True)
    if res.returncode != 0 or not out.exists():
        raise RuntimeError(f"clip export failed: {res.stderr[-400:]}")
    return {"file": str(out), "t0": round(kstart, 3), "t1": round(end, 3), "duration": round(end - kstart, 3),
            "segments": [r["index"] for r in rows], "truncated": end < t1 or start > t0}

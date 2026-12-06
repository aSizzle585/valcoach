"""`valcoach replay <path>`: run the HUD readers and the events builder on a saved recording.

Accepts
- a `tools/record_matches.py` session folder (has `session.json` and `hud_NN_NNN.mkv`),
- a recorder HUD archive folder (`hud_NNNNNN.mkv`, e.g. `buffer/hud/`),
- a full-screen video file (development only: a downscaled recording isn't a native source).

Writes `events.json` (events, the 1 Hz timeline, the layout used, timings) to the output folder and
returns a short summary. Offline: no game, no network.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from pathlib import Path

from ..core import ffmpeg as ffm
from ..hud import layout_detect
from ..hud.layout import Layout
from ..hud.sources import Recording, archive_views, probe_video_streams, session_recordings, video_views
from .builder import build_from_views

VIDEO_EXT = {".mp4", ".mkv", ".mov", ".ts"}
VERIFY_FRAMES = 40


def _archive_recording(folder: Path, ff: ffm.FFmpeg) -> Recording:
    files = sorted(folder.glob("hud_*.mkv"))
    if not files:
        raise FileNotFoundError(f"no hud_*.mkv in {folder}")
    streams = {(s.get("tags") or {}).get("title"): s for s in probe_video_streams(ff.ffprobe, files[0])}
    if "bottom" not in streams:
        raise ValueError("the archive has no 'bottom' stream to infer the screen size from")
    w = int(streams["bottom"]["width"])  # the bottom region spans the full screen width
    return Recording(files, (w, round(w * 9 / 16)))


def _video_layout(video: Path, ff: ffm.FFmpeg) -> Layout:
    """Detect the layout from a few full frames spread over the video."""
    import subprocess

    import numpy as np

    st = probe_video_streams(ff.ffprobe, video)[0]
    W, H = int(st["width"]), int(st["height"])
    r = ffm.run([str(ff.ffprobe), "-v", "error", "-show_entries", "format=duration", "-of", "json", str(video)])
    dur = float(json.loads(r.stdout or "{}").get("format", {}).get("duration") or 60)
    frames = []
    for k in range(1, 9):
        p = subprocess.run([str(ff.ffmpeg), "-hide_banner", "-loglevel", "error", "-ss", f"{dur * k / 9:.2f}",
                            "-i", str(video), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                           capture_output=True, timeout=60)
        if len(p.stdout) == W * H * 3:
            frames.append(np.frombuffer(p.stdout, np.uint8).reshape(H, W, 3))
    return layout_detect.detect(frames) if frames else Layout.default((W, H))


def replay(path: Path, out_dir: Path, ff: ffm.FFmpeg | None = None) -> dict:
    ff = ff or ffm.resolve()
    t0 = time.perf_counter()
    runs: list[tuple[str, object, Layout, float | None]] = []
    if path.is_file() and path.suffix.lower() in VIDEO_EXT:
        lay = _video_layout(path, ff)
        runs.append(("video", video_views(path, layout=lay, ff=ff), lay, lay.confidence))
    elif path.is_dir():
        recs = session_recordings(path) if (path / "session.json").exists() else [_archive_recording(path, ff)]
        for rec in recs:
            lay = Layout.default(rec.screen)
            sample = []
            for i, v in enumerate(archive_views(rec, lay, regions=["top"], ff=ff)):
                if i % 10 == 0:
                    sample.append(v)
                if len(sample) >= VERIFY_FRAMES:
                    break
            conf = layout_detect.verify(sample)
            runs.append((f"archive t0={rec.t0:.1f}s", archive_views(rec, lay, ff=ff), lay, conf))
    else:
        raise FileNotFoundError(f"not a video, session or HUD archive folder: {path}")

    out = {"source": str(path), "recordings": []}
    total_frames = 0
    for name, views, lay, conf in runs:
        r0 = time.perf_counter()
        events, readings = build_from_views(views, full=True, keep_readings=True)
        n = len(readings or [])
        total_frames += n
        out["recordings"].append({
            "name": name, "layout": lay.to_json(), "layout_check": None if conf is None else round(conf, 3),
            "frames": n, "seconds": round(time.perf_counter() - r0, 1),
            "counts": dict(Counter(e.kind for e in events.events)), **events.to_json()})
    out["seconds"] = round(time.perf_counter() - t0, 1)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "events.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    return {"out": str(out_dir / "events.json"), "frames": total_frames, "seconds": out["seconds"],
            "recordings": [{k: r[k] for k in ("name", "layout_check", "frames", "seconds", "counts")}
                           for r in out["recordings"]]}

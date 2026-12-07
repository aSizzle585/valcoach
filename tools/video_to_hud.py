"""Turns a full-screen recording into a HUD-archive session folder (dev-only).

The v0.1 development match only exists as a 1080p OBS video. This cuts it into the same four
capture regions `tools/record_matches.py` saves (4 fps, one titled stream per region, near-lossless
HEVC, 1 s GOP, 300 s files) plus a `session.json`, so the post-match pipeline runs on development
data exactly the way it runs on held-out sessions. The crops are only as good as the video (1080p,
already compressed): a development stand-in, not a native source.

    .venv\\Scripts\\python tools\\video_to_hud.py VIDEO OUT_FOLDER [--epoch-ms MS]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from record_matches import REGIONS, even_box  # noqa: E402


def convert(video: Path, out: Path, epoch_ms: int | None = None, encoder: str = "hevc_nvenc") -> Path:
    from valcoach.core import ffmpeg as ffm
    from valcoach.hud.sources import probe_video_streams

    ff = ffm.resolve()
    st = probe_video_streams(ff.ffprobe, video)[0]
    w, h = int(st["width"]), int(st["height"])
    out.mkdir(parents=True, exist_ok=True)
    n = len(REGIONS)
    parts = [f"[0:v]fps=4:round=up,split={n}" + "".join(f"[h{k}]" for k in range(n))]
    for k, (_name, box) in enumerate(REGIONS.items()):
        cw, ch, cx, cy = even_box(box, w, h)
        parts.append(f"[h{k}]crop={cw}:{ch}:{cx}:{cy}[c{k}]")
    cmd = [str(ff.ffmpeg), "-hide_banner", "-loglevel", "error", "-y", "-i", str(video),
           "-filter_complex", ";".join(parts)]
    for k, name in enumerate(REGIONS):
        cmd += ["-map", f"[c{k}]", f"-c:v:{k}", encoder]
        if encoder == "hevc_nvenc":
            cmd += [f"-preset:v:{k}", "p5", f"-rc:v:{k}", "constqp", f"-qp:v:{k}", "12"]
        else:
            cmd += [f"-crf:v:{k}", "8", f"-preset:v:{k}", "fast"]
        cmd += [f"-g:v:{k}", "4", f"-metadata:s:v:{k}", f"title={name}"]
    cmd += ["-f", "segment", "-segment_time", "300", "-reset_timestamps", "1", str(out / "hud_01_%03d.mkv")]
    subprocess.run(cmd, check=True)
    session = {"started_epoch_ms": epoch_ms, "screen": [w, h], "hud_fps": 4, "regions": REGIONS,
               "crop_px": {k: even_box(b, w, h) for k, b in REGIONS.items()},
               "recordings": [{"index": 1, "started_epoch_ms": epoch_ms}],
               "source_video": video.name, "note": "converted from a full-screen video: development stand-in"}
    (out / "session.json").write_text(json.dumps(session, indent=1), encoding="utf-8")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("video", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--epoch-ms", type=int, default=None, help="wall clock of the video's first frame")
    ap.add_argument("--encoder", default="hevc_nvenc")
    a = ap.parse_args()
    print(convert(a.video, a.out, a.epoch_ms, a.encoder))
    return 0


if __name__ == "__main__":
    sys.exit(main())

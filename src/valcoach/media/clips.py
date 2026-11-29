"""ffmpeg helpers: clip cutting (stream copy, no re-encode) and keyframe extraction.

All ffmpeg processes run at IDLE priority so they never compete with the game.
"""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
from pathlib import Path

_PRIORITY = getattr(subprocess, "IDLE_PRIORITY_CLASS", 0)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class FFmpegMissing(RuntimeError):
    pass


def find_ffmpeg(configured: str = "") -> tuple[str, str]:
    """Returns (ffmpeg, ffprobe) paths."""
    candidates = []
    if configured:
        candidates.append(Path(configured))
    found = shutil.which("ffmpeg")
    if found:
        candidates.append(Path(found))
    # winget installs aren't on PATH until a new shell starts
    local = os.environ.get("LOCALAPPDATA", "")
    candidates += [Path(p) for p in glob.glob(f"{local}/Microsoft/WinGet/Packages/Gyan.FFmpeg*/*/bin/ffmpeg.exe")]
    for c in candidates:
        probe = c.with_name("ffprobe.exe" if c.suffix == ".exe" else "ffprobe")
        if c.exists() and probe.exists():
            return str(c), str(probe)
    raise FFmpegMissing("ffmpeg not found. Install with: winget install Gyan.FFmpeg (or set [media] ffmpeg)")


def _run(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        args, capture_output=True, text=True, creationflags=_PRIORITY | _NO_WINDOW, check=False
    )


def probe_duration(ffprobe: str, video: Path) -> float | None:
    p = _run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video)])
    try:
        return float(p.stdout.strip())
    except ValueError:
        return None


def cut_clip(ffmpeg: str, video: Path, start_s: float, duration_s: float, out: Path) -> bool:
    out.parent.mkdir(parents=True, exist_ok=True)
    p = _run(
        [
            ffmpeg, "-y", "-loglevel", "error",
            "-ss", f"{max(0.0, start_s):.3f}", "-i", str(video), "-t", f"{duration_s:.3f}",
            "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
            "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", str(out),
        ]
    )
    return p.returncode == 0 and out.exists() and out.stat().st_size > 0


def extract_frame(ffmpeg: str, video: Path, t_s: float, out: Path, width: int, quality: int) -> bool:
    out.parent.mkdir(parents=True, exist_ok=True)
    p = _run(
        [
            ffmpeg, "-y", "-loglevel", "error",
            "-ss", f"{max(0.0, t_s):.3f}", "-i", str(video),
            "-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", str(quality), str(out),
        ]
    )
    return p.returncode == 0 and out.exists() and out.stat().st_size > 0

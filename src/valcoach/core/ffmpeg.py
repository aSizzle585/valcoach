"""Finding ffmpeg, from source and from the PyInstaller onefile build (R7).

Resolution order:
1. an explicit path (config) or the `VALCOACH_FFMPEG` environment variable
2. the frozen build: `ffmpeg/ffmpeg.exe` inside the onefile bundle (`sys._MEIPASS`) is extracted
   once to `%LOCALAPPDATA%\\ValCoach\\bin` and re-copied only when its SHA-256 differs. The
   bundle's temp folder disappears when the exe exits, so ffmpeg must not run from there.
3. a previously extracted `bin\\ffmpeg.exe`
4. `ffmpeg` on PATH, then a winget install (dev machines)

Every ffmpeg subprocess runs with `priority.popen_flags()` (below normal, no window).
"""

from __future__ import annotations

import glob
import hashlib
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from . import paths, priority

EXE = ".exe" if sys.platform == "win32" else ""
BUNDLE_SUBDIR = "ffmpeg"


class FFmpegMissing(RuntimeError):
    pass


@dataclass(frozen=True)
class FFmpeg:
    ffmpeg: Path
    ffprobe: Path | None
    source: str  # configured | env | bundled | extracted | path | winget


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def bundle_dir() -> Path | None:
    """The ffmpeg folder inside a PyInstaller onefile bundle, or None when running from source."""
    base = getattr(sys, "_MEIPASS", None)
    if not getattr(sys, "frozen", False) or not base:
        return None
    d = Path(base) / BUNDLE_SUBDIR
    return d if (d / f"ffmpeg{EXE}").exists() else None


def extract_bundled(src: Path, dest: Path) -> Path:
    """Copies ffmpeg (and ffprobe, if bundled) from src to dest unless an identical copy is there."""
    dest.mkdir(parents=True, exist_ok=True)
    for name in (f"ffmpeg{EXE}", f"ffprobe{EXE}"):
        s, d = src / name, dest / name
        if not s.exists():
            continue
        if d.exists() and d.stat().st_size == s.stat().st_size and _sha256(d) == _sha256(s):
            continue
        tmp = d.with_suffix(d.suffix + ".part")
        shutil.copyfile(s, tmp)
        os.replace(tmp, d)  # atomic: a half-copied ffmpeg is never left behind
    return dest / f"ffmpeg{EXE}"


def _with_probe(ff: Path, source: str) -> FFmpeg:
    probe = ff.with_name(f"ffprobe{ff.suffix}")
    return FFmpeg(ff, probe if probe.exists() else None, source)


def resolve(configured: str = "") -> FFmpeg:
    explicit = [(configured, "configured"), (os.environ.get("VALCOACH_FFMPEG", ""), "env")]
    for value, source in explicit:
        if value:
            p = Path(value)
            if p.exists():
                return _with_probe(p, source)
            raise FFmpegMissing(f"ffmpeg not found at the {source} path: {p}")

    bundled = bundle_dir()
    if bundled is not None:
        return _with_probe(extract_bundled(bundled, paths.bin_dir()), "bundled")

    extracted = paths.bin_dir(create=False) / f"ffmpeg{EXE}"
    if extracted.exists():
        return _with_probe(extracted, "extracted")

    found = shutil.which("ffmpeg")
    if found:
        return _with_probe(Path(found), "path")

    local = os.environ.get("LOCALAPPDATA", "")
    for g in sorted(glob.glob(f"{local}/Microsoft/WinGet/Packages/Gyan.FFmpeg*/*/bin/ffmpeg.exe")):
        return _with_probe(Path(g), "winget")
    raise FFmpegMissing("ffmpeg not found (dev machines: winget install Gyan.FFmpeg)")


def run(args: list[str], timeout: float | None = 60, **kw) -> subprocess.CompletedProcess:
    """Runs ffmpeg/ffprobe quietly at below-normal priority and captures its output."""
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                          creationflags=priority.popen_flags(), check=False, **kw)


def probe_streams(ffprobe: Path, media: Path) -> list[dict]:
    """Video stream facts: width, height, codec, frame count (counted) and duration."""
    import json

    r = run([str(ffprobe), "-v", "error", "-count_frames", "-select_streams", "v",
             "-show_entries", "stream=index,codec_name,width,height,nb_read_frames:stream_tags=title",
             "-show_entries", "format=duration", "-of", "json", str(media)])
    if r.returncode != 0:
        return []
    data = json.loads(r.stdout or "{}")
    dur = float(data.get("format", {}).get("duration", 0) or 0)
    return [dict(s, duration=dur) for s in data.get("streams", [])]

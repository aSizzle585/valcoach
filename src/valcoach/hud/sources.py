"""Frame sources: where HUD views come from. Readers never grab the screen themselves.

- `archive_views`: HUD archive MKVs (one titled stream per capture region, native resolution,
  4 fps): the recorder's `buffer/hud/` and `tools/record_matches.py` sessions. Streams are decoded
  in lockstep, one ffmpeg per stream, and frame i is at t0 + i / fps.
- `video_views`: a full-screen video (v0.1's OBS recordings), sampled at the HUD rate and cut into
  the same capture regions. Development only: a downscaled recording is not a native source.
- `tap_view`: one live tap frame from the recorder.
"""

from __future__ import annotations

import json
import queue
from functools import lru_cache
import subprocess
import threading
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ..core import ffmpeg as ffm
from ..core import priority
from .layout import Layout, View, region_origins


@dataclass
class Recording:
    """One continuous HUD archive: its segment files in order, and where it sits in time."""
    files: list[Path]
    screen: tuple[int, int]
    t0: float = 0.0                 # seconds on the caller's clock of frame 0
    epoch_ms: int | None = None     # wall clock of frame 0, when known
    fps: int = 4
    regions: dict | None = None     # screen fractions of each capture region


def session_recordings(folder: Path) -> list[Recording]:
    """Recordings of a `record_matches.py` session (or a folder made by tools/video_to_hud.py)."""
    s = json.loads((folder / "session.json").read_text(encoding="utf-8"))
    screen = tuple(s["screen"])
    out = []
    recs = s.get("recordings") or [{"index": 0, "started_epoch_ms": s.get("started_epoch_ms")}]
    first = recs[0].get("started_epoch_ms")
    for r in recs:
        files = sorted(folder.glob(f"hud_{int(r['index']):02d}_*.mkv"))
        if not files:
            continue
        ep = r.get("started_epoch_ms")
        t0 = (ep - first) / 1000 if (ep is not None and first is not None) else 0.0
        out.append(Recording(files, screen, t0, ep, int(s.get("hud_fps", 4)), s.get("regions")))
    return out


def probe_video_streams(ffprobe: Path, f: Path) -> list[dict]:
    """Width, height and title of each video stream, from the headers only (no frame counting)."""
    r = ffm.run([str(ffprobe), "-v", "error", "-select_streams", "v", "-show_entries",
                 "stream=index,width,height:stream_tags=title", "-of", "json", str(f)], timeout=30)
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {f.name}: {r.stderr[-300:]}")
    return json.loads(r.stdout).get("streams", [])


def _stream_titles(ffprobe: Path, f: Path) -> list[str]:
    return [(st.get("tags") or {}).get("title", f"s{i}") for i, st in enumerate(probe_video_streams(ffprobe, f))]


def _concat_list(files: Sequence[Path], tmp: Path) -> Path:
    tmp.write_text("".join(f"file '{f.as_posix()}'\n" for f in files), encoding="utf-8")
    return tmp


class _StreamReader(threading.Thread):
    """Decodes one stream of the archive to raw BGR frames on a pipe; never blocks for long."""

    def __init__(self, argv: list[str], w: int, h: int):
        super().__init__(daemon=True)
        self.w, self.h = w, h
        self.q: queue.Queue = queue.Queue(maxsize=16)
        self.proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     stdin=subprocess.DEVNULL, creationflags=priority.popen_flags())

    def run(self) -> None:
        n = self.w * self.h * 3
        try:
            while True:
                buf = self.proc.stdout.read(n)
                if len(buf) < n:
                    break
                self.q.put(np.frombuffer(buf, np.uint8).reshape(self.h, self.w, 3))
        finally:
            self.q.put(None)

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()


def archive_views(rec: Recording, layout: Layout | None = None, regions: Sequence[str] | None = None,
                  ff: ffm.FFmpeg | None = None, start_s: float = 0.0, end_s: float | None = None
                  ) -> Iterator[View]:
    """Views of a HUD archive, `regions` only (default: all), from start_s to end_s (archive time)."""
    ff = ff or ffm.resolve()
    layout = layout or Layout.default(rec.screen)
    titles = _stream_titles(ff.ffprobe, rec.files[0])
    want = [t for t in titles if regions is None or t in regions]
    info = probe_video_streams(ff.ffprobe, rec.files[0])
    origins = region_origins(layout, rec.regions)
    lst = _concat_list(rec.files, rec.files[0].parent / f".concat_{threading.get_ident()}.txt")
    readers: dict[str, _StreamReader] = {}
    try:
        for name in want:
            k = titles.index(name)
            w, h = int(info[k]["width"]), int(info[k]["height"])
            argv = [str(ff.ffmpeg), "-hide_banner", "-loglevel", "error", "-nostdin",
                    *priority.FFMPEG_GLOBAL_THREAD_ARGS, "-threads", "2"]
            if start_s > 0:
                argv += ["-ss", f"{start_s:.3f}"]
            argv += ["-f", "concat", "-safe", "0", "-i", str(lst), "-map", f"0:v:{k}"]
            if end_s is not None:
                argv += ["-t", f"{max(0.0, end_s - start_s):.3f}"]
            argv += ["-f", "rawvideo", "-pix_fmt", "bgr24", "-fps_mode", "passthrough", "pipe:1"]
            readers[name] = _StreamReader(argv, w, h)
            readers[name].start()
        i = int(round(start_s * rec.fps))
        while True:
            crops = {}
            for name, r in readers.items():
                f = r.q.get()
                if f is None:
                    return
                crops[name] = f
            yield View(crops, origins, layout, t=rec.t0 + i / rec.fps, index=i)
            i += 1
    finally:
        for r in readers.values():
            r.close()
        lst.unlink(missing_ok=True)


@lru_cache(maxsize=4096)
def _file_frames(ffprobe: str, path: str, size: int, mtime: float) -> int:
    r = ffm.run([ffprobe, "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries",
                 "stream=nb_read_packets", "-of", "csv=p=0", path], timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {Path(path).name}: {r.stderr[-300:]}")
    return int(r.stdout.strip().split(",")[0])


def file_frames(ffprobe: Path, f: Path) -> int:
    """Frames in one archive file (packets of its first stream, counted without decoding; cached)."""
    st = f.stat()
    return _file_frames(str(ffprobe), str(f), st.st_size, st.st_mtime)


def stream_frames(rec: Recording, name: str, start_s: float = 0.0, end_s: float | None = None,
                  crop: tuple[int, int, int, int] | None = None, ff: ffm.FFmpeg | None = None,
                  threads: int = 1) -> Iterator[tuple[int, np.ndarray]]:
    """(frame index, BGR crop) of one archive stream from start_s to end_s (archive time).

    `crop` = (x, y, w, h) inside the stream, cut by ffmpeg before the pipe (no scaling). Each file
    the window touches is decoded on its own, with the seek inside the first one: seeking through
    the concat demuxer read everything before the seek point. The archive has a keyframe every
    second, so a window seek decodes at most one extra second."""
    ff = ff or ffm.resolve()
    titles = _stream_titles(ff.ffprobe, rec.files[0])
    k = titles.index(name)
    info = probe_video_streams(ff.ffprobe, rec.files[0])[k]
    w, h = int(info["width"]), int(info["height"])
    if crop is not None:
        w, h = crop[2], crop[3]
    i0 = max(0, int(round(start_s * rec.fps)))
    i1 = None if end_s is None else int(round(end_s * rec.fps))
    files = list(rec.files)
    counts = [None] * len(files)
    base = 0
    i = i0
    for j, f in enumerate(files):
        if i1 is not None and i >= i1:
            return
        last = j == len(files) - 1
        if len(files) > 1 and not last:
            counts[j] = file_frames(ff.ffprobe, f)
            if i >= base + counts[j]:
                base += counts[j]
                continue
        local = i - base
        argv = [str(ff.ffmpeg), "-hide_banner", "-loglevel", "error", "-nostdin",
                *priority.FFMPEG_GLOBAL_THREAD_ARGS, "-threads", str(threads)]
        if local > 0:
            argv += ["-ss", f"{local / rec.fps:.3f}"]
        argv += ["-i", str(f), "-map", f"0:v:{k}"]
        if i1 is not None:
            argv += ["-frames:v", str(i1 - i)]
        if crop is not None:
            x, y, cw, ch = crop
            argv += ["-vf", f"crop={cw}:{ch}:{x}:{y}"]
        argv += ["-f", "rawvideo", "-pix_fmt", "bgr24", "-fps_mode", "passthrough", "pipe:1"]
        r = _StreamReader(argv, w, h)
        r.start()
        try:
            while (fr := r.q.get()) is not None:
                yield i, fr
                i += 1
        finally:
            r.close()
        if counts[j] is not None:
            base += counts[j]
            i = max(i, base)          # a short read never shifts the next file's indices


def video_views(video: Path, fps: int = 4, layout: Layout | None = None, ff: ffm.FFmpeg | None = None,
                start_s: float = 0.0, end_s: float | None = None) -> Iterator[View]:
    """Views cut from a full-screen video sampled at `fps` (frame n = the frame at n / fps)."""
    ff = ff or ffm.resolve()
    st = probe_video_streams(ff.ffprobe, video)[0]
    W, H = int(st["width"]), int(st["height"])
    layout = layout or Layout.default((W, H))
    from ..recorder.tap import crop_box

    boxes = {n: crop_box(n, f, W, H) for n, f in layout.capture_regions().items()}
    origins = {n: (b.x, b.y) for n, b in boxes.items()}
    argv = [str(ff.ffmpeg), "-hide_banner", "-loglevel", "error", "-nostdin", "-threads", "4"]
    if start_s > 0:
        argv += ["-ss", f"{start_s:.3f}"]
    argv += ["-i", str(video)]
    if end_s is not None:
        argv += ["-t", f"{end_s - start_s:.3f}"]
    argv += ["-vf", f"fps={fps}:round=up", "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1"]
    r = _StreamReader(argv, W, H)
    r.start()
    i = 0
    try:
        while (f := r.q.get()) is not None:
            crops = {n: f[b.y:b.y + b.h, b.x:b.x + b.w] for n, b in boxes.items()}
            yield View(crops, origins, layout, t=start_s + i / fps, index=int(round(start_s * fps)) + i)
            i += 1
    finally:
        r.close()


def tap_view(frame, layout: Layout) -> View:
    """A live tap frame (recorder.tap.HudFrame) as a View."""
    return View(frame.crops, region_origins(layout), layout, t=frame.t, index=frame.index)

"""The recorder process supervisor: runs ffmpeg, feeds the rings and the HUD tap, restarts on failure.

- One ffmpeg process at below-normal priority with no window (`core.priority`).
- Encoder fallback: the probe lists working encoders. If ffmpeg dies at start-up with one
  (for example, it can't take the captured GPU frames), the next one is tried.
- Restarts after a crash with back-off, and records the gap between the last segment before
  and the first segment after.
- Stopping sends `q` so ffmpeg finishes the current segment cleanly, and kills it if it hangs.
- Nothing is printed or shown (R2): events go to the `valcoach.recorder` logger and ffmpeg's
  own errors to `logs/recorder_ffmpeg.log`.

The clock: every time is on `clock()` (monotonic seconds). For each ffmpeg run, run-relative
times (segment list times, tap frame n / hud_fps) map onto it through one offset, estimated as
the smallest `arrival - run_time` seen so far. An event can't arrive before it happened, so the
minimum is the closest estimate. At start-up the encoder initializes after the first frame is
stamped and early events arrive ~0.2 s late; the estimate settles within a few seconds and then
follows any slow drift of the capture clock.
"""

from __future__ import annotations

import logging
import queue
import re
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from ..core import ffmpeg as ffm
from ..core import paths, priority
from . import command, encoders
from .ring import Ring, Segment
from .settings import DEFAULT, RecorderSettings
from .tap import HudFrame, TapReader

log = logging.getLogger("valcoach.recorder")

STARTUP_GRACE_S = 10.0     # dying sooner than this with nothing recorded = start-up failure
BACKOFF_MAX_S = 30.0
_IDX_RE = re.compile(r"(\d+)\.\w+$")


class _ListTail:
    """Reads the lines ffmpeg appends to a CSV segment list: name,start,end."""

    def __init__(self, path: Path):
        self.path, self.pos, self.partial = path, 0, ""

    def read(self) -> list[tuple[str, float, float]]:
        try:
            with self.path.open("r", encoding="utf-8", newline="") as f:
                f.seek(self.pos)
                data = f.read()
                self.pos = f.tell()
        except FileNotFoundError:
            return []
        data = self.partial + data
        lines = data.split("\n")
        self.partial = lines.pop()  # an unfinished last line waits for the next read
        out = []
        for line in lines:
            parts = line.strip().split(",")
            if len(parts) >= 3:
                try:
                    out.append((parts[0], float(parts[1]), float(parts[2])))
                except ValueError:
                    continue
        return out


class _Run:
    def __init__(self, n: int, proc: subprocess.Popen, plan: command.Plan, spawned: float,
                 video_start: int, archive_start: int):
        self.n, self.proc, self.plan, self.spawned = n, proc, plan, spawned
        self.video_start, self.archive_start = video_start, archive_start
        self.video_tail = _ListTail(plan.video_list)
        self.archive_tail = _ListTail(plan.archive_list) if plan.archive_list else None
        self.offset: float | None = None
        self.first_rel: float | None = None   # first segment start, in ffmpeg's own timestamps
        self.segments = 0
        self.tap: TapReader | None = None
        self.lock = threading.Lock()

    def observe(self, arrival: float, rel: float) -> None:
        with self.lock:
            est = max(arrival - rel, self.spawned)  # rel 0 can't be before the process started
            self.offset = est if self.offset is None else min(self.offset, est)

    def to_clock(self, rel: float) -> float:
        with self.lock:
            return (self.offset if self.offset is not None else self.spawned) + rel


class Recorder:
    def __init__(self, settings: RecorderSettings = DEFAULT, *, root: Path | None = None,
                 ffmpeg: ffm.FFmpeg | None = None, log_dir: Path | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 on_hud: Callable[[HudFrame], None] | None = None,
                 encoders_available: list[str] | None = None, hud_queue_size: int = 32,
                 screen: tuple[int, int] | None = None):
        self.s = settings
        self.root = Path(root) if root else paths.buffer_dir()
        self.video_dir, self.archive_dir = self.root / "video", self.root / "hud"
        self.log_dir = Path(log_dir) if log_dir else paths.logs_dir()
        self.ff = ffmpeg
        self.clock = clock
        self.on_hud = on_hud
        self.hud: queue.Queue[HudFrame] = queue.Queue(maxsize=hud_queue_size)
        self.ring = Ring(self.video_dir, settings.buffer_seconds)
        self.archive = Ring(self.archive_dir, settings.archive_keep_seconds)
        self._encoders_available = encoders_available
        self._candidates: list[str] = []
        self._enc_i = 0
        self.screen: tuple[int, int] | None = screen  # None = probe the monitor at start
        self.runs: list[dict] = []
        self._run: _Run | None = None
        self._plan: command.Plan | None = None  # the latest run's plan (kept after stop)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._backoff = 1.0
        self._restart_at = 0.0
        self._last_end: float | None = None
        self._orphans: list[Path] = []
        self.started_at: float | None = None
        self.error: str | None = None
        self._stderr = None

    # -- public ----------------------------------------------------------------------------------
    @property
    def encoder(self) -> str | None:
        return self._candidates[self._enc_i] if self.s.encode and self._candidates else None

    def start(self) -> None:
        if self._thread:
            return
        self.ff = self.ff or ffm.resolve()
        for d in (self.video_dir, self.archive_dir, self.log_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.screen = self.screen or command.probe_screen(self.ff.ffmpeg, self.s)
        if self.s.encode:
            avail = self._encoders_available
            if avail is None:
                avail = encoders.probe(self.ff.ffmpeg)
            self._candidates = encoders.candidates(self.s.encoder, avail)
            if not self._candidates:
                raise RuntimeError("no working video encoder found")
        self._orphans = sorted(self.video_dir.glob("seg_*.ts")) + sorted(self.archive_dir.glob("hud_*.mkv"))
        self._stderr = (self.log_dir / "recorder_ffmpeg.log").open("a", encoding="utf-8", errors="replace")
        self.started_at = self.clock()
        self._spawn()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="recorder")
        self._thread.start()
        log.info("recorder started: backend=%s screen=%s encoder=%s", self.s.backend, self.screen, self.encoder)

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout + 5)
            self._thread = None
        if self._run:
            self._end_run(self._run, graceful=True, timeout=timeout)
            self._run = None
        self._poll_lists()
        self.ring.tick()
        self.archive.tick()
        self._save_counter()
        if self._stderr:
            self._stderr.close()
            self._stderr = None
        log.info("recorder stopped: %s", self.status())

    def protect(self, t0: float, t1: float, dest: Path, mode: str = "move", label: str = ""):
        """Keeps the video for [t0, t1] (recorder clock) by moving/copying its segments into dest."""
        return self.ring.protect(t0, t1, dest, mode, label)

    def now(self) -> float:
        return self.clock()

    def status(self) -> dict:
        r, plan = self._run, self._plan
        elapsed = (self.clock() - self.started_at) if self.started_at else 0.0
        mb = (self.ring.bytes_completed + self.archive.bytes_completed) / 1e6
        return {
            "backend": self.s.backend, "encoder": self.encoder, "screen": self.screen,
            "recorded_size": plan.out_size if plan else None, "fps": plan.fps if plan else None,
            "runs": len(self.runs) + (1 if r else 0), "restarts": max(0, len(self.runs) + (1 if r else 0) - 1),
            "tap_frames": sum(x.get("tap_frames", 0) for x in self.runs) + (r.tap.frames if r and r.tap else 0),
            "tap_dropped": sum(x.get("tap_dropped", 0) for x in self.runs) + (r.tap.dropped if r and r.tap else 0),
            "video": self.ring.snapshot(), "archive": self.archive.snapshot(),
            "mb_written": round(mb, 1), "mb_per_min": round(mb / elapsed * 60, 1) if elapsed > 5 else None,
            "error": self.error,
        }

    # -- runs ------------------------------------------------------------------------------------
    def _counter_file(self) -> Path:
        return self.root / "next_index.txt"

    def _next_indices(self) -> tuple[int, int]:
        def max_idx(d: Path, pat: str) -> int:
            nums = [int(m.group(1)) for f in d.glob(pat) if (m := _IDX_RE.search(f.name))]
            return max(nums, default=-1) + 1

        v, a = max_idx(self.video_dir, "seg_*.ts"), max_idx(self.archive_dir, "hud_*.mkv")
        known_v = max([*self.ring.segments, *self.ring.kept], default=-1) + 1
        known_a = max([*self.archive.segments, *self.archive.kept], default=-1) + 1
        saved_v = saved_a = 0
        try:  # names never repeat, even across app restarts (protected copies keep their names)
            saved_v, saved_a = (int(x) for x in self._counter_file().read_text().split())
        except (OSError, ValueError):
            pass
        if self._run:  # anything the last run may have started
            known_v = max(known_v, self._run.video_start + self._run.segments + 1)
        return max(v, known_v, saved_v), max(a, known_a, saved_a)

    def _save_counter(self) -> None:
        try:
            v, a = self._next_indices()
            self._counter_file().write_text(f"{v} {a}")
        except OSError:
            pass

    def _spawn(self) -> None:
        v0, a0 = self._next_indices()
        n = len(self.runs) + 1
        plan = command.build(self.ff.ffmpeg, self.s, self.screen, self.encoder, self.video_dir,
                             self.archive_dir if self.s.hud_archive else None, v0, a0, list_suffix=f"_r{n:04d}")
        for f in (plan.video_list, plan.archive_list):
            if f and f.exists():
                f.unlink()
        self._stderr.write(f"--- run {n} {time.strftime('%Y-%m-%d %H:%M:%S')} encoder={self.encoder}\n")
        self._stderr.flush()
        proc = subprocess.Popen(
            plan.argv, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE if plan.tap else subprocess.DEVNULL,
            stderr=self._stderr, creationflags=priority.popen_flags(), bufsize=0,
        )
        run = _Run(n, proc, plan, self.clock(), v0, a0)
        self._plan = plan
        if plan.tap:
            def clock_for(idx: int, rel: float, run=run) -> float:
                run.observe(self.clock(), rel)
                return run.to_clock(rel)

            run.tap = TapReader(proc.stdout, plan.tap, n, self.s.hud_fps, clock_for, self.hud, self.on_hud)
            run.tap.start()
        self._run = run
        self._save_counter()

    def _end_run(self, run: _Run, graceful: bool, timeout: float = 10.0) -> int:
        p = run.proc
        if p.poll() is None and graceful:
            try:
                p.stdin.write(b"q")
                p.stdin.flush()
            except OSError:
                pass
            try:
                p.wait(timeout)
            except subprocess.TimeoutExpired:
                pass
        if p.poll() is None:
            p.kill()
            p.wait(5)
        try:
            p.stdin.close()
        except OSError:
            pass
        if run.tap:
            run.tap.join(3)
        self._poll_run(run)
        # A crash leaves a half-written segment that was never listed: sweep it like an orphan.
        known = {s.path.name for s in self.ring.segments.values()} | {s.path.name for s in self.archive.segments.values()}
        for f in [*self.video_dir.glob("seg_*.ts"), *self.archive_dir.glob("hud_*.mkv")]:
            if f.name not in known and f not in self._orphans:
                self._orphans.append(f)
        for f in (run.plan.video_list, run.plan.archive_list):  # fully read: no longer needed
            try:
                if f:
                    f.unlink()
            except OSError:
                pass
        self.runs.append({
            "run": run.n, "encoder": run.plan.encoder, "exit_code": p.returncode,
            "seconds": round(self.clock() - run.spawned, 2), "segments": run.segments,
            "tap_frames": run.tap.frames if run.tap else 0, "tap_dropped": run.tap.dropped if run.tap else 0,
        })
        return p.returncode

    # -- the loop --------------------------------------------------------------------------------
    def _poll_run(self, run: _Run) -> None:
        now = self.clock()
        for name, a, b in run.video_tail.read():
            if run.first_rel is None:
                run.first_rel = a
            run.observe(now, b - run.first_rel)
            start, end = run.to_clock(a - run.first_rel), run.to_clock(b - run.first_rel)
            if run.segments == 0 and self._last_end is not None and start - self._last_end > 0.5:
                self.ring.add_gap(self._last_end, start, f"ffmpeg restarted (run {run.n})")
                log.warning("recording gap %.1fs before run %d", start - self._last_end, run.n)
            m = _IDX_RE.search(name)
            if not m:
                continue
            self.ring.add(Segment(int(m.group(1)), self.video_dir / name, start, end, run.n))
            run.segments += 1
            self._last_end = end
        if run.archive_tail:
            first = run.first_rel or 0.0
            for name, a, b in run.archive_tail.read():
                m = _IDX_RE.search(name)
                if m:
                    self.archive.add(Segment(int(m.group(1)), self.archive_dir / name,
                                             run.to_clock(a - first), run.to_clock(b - first), run.n))

    def _poll_lists(self) -> None:
        if self._run:
            self._poll_run(self._run)

    def _sweep_orphans(self) -> None:
        """Deletes ring files left by an earlier session once they're older than the ring keeps."""
        if not self._orphans:
            return
        now, keep = time.time(), []
        for f in self._orphans:
            limit = self.s.buffer_seconds if f.suffix == ".ts" else self.s.archive_keep_seconds
            try:
                if now - f.stat().st_mtime > limit:
                    f.unlink()
                else:
                    keep.append(f)
            except FileNotFoundError:
                pass
            except OSError:
                keep.append(f)
        self._orphans = keep

    def _loop(self) -> None:
        last_counter = 0.0
        while not self._stop.wait(0.25):
            try:
                self._step()
            except Exception as e:  # never let the supervisor die silently
                log.exception("recorder step failed: %s", e)
                self.error = f"{type(e).__name__}: {e}"
            if self.clock() - last_counter > 5:
                self._save_counter()
                self._sweep_orphans()
                last_counter = self.clock()

    def _step(self) -> None:
        run = self._run
        if run is None:
            if self.clock() >= self._restart_at and not self._stop.is_set():
                self._spawn()
            return
        self._poll_run(run)
        self.ring.tick()
        self.archive.tick()
        if run.proc.poll() is None:
            if self.clock() - run.spawned > 60:
                self._backoff = 1.0
            return
        # ffmpeg exited on its own.
        code = self._end_run(run, graceful=False)
        self._run = None
        lived = self.clock() - run.spawned
        startup_failure = lived < STARTUP_GRACE_S and (run.segments == 0 if self.s.encode else True)
        log.warning("ffmpeg exited (code %s) after %.1fs, run %d", code, lived, run.n)
        if startup_failure and self.s.encode and self._enc_i + 1 < len(self._candidates):
            self._enc_i += 1
            log.warning("falling back to encoder %s", self.encoder)
            self._restart_at = self.clock()
            return
        if startup_failure and self.s.encode:
            self._enc_i = 0  # every encoder failed: start over after a pause
            self.error = "every encoder failed to start; retrying"
        self._restart_at = self.clock() + self._backoff
        self._backoff = min(self._backoff * 2, BACKOFF_MAX_S)


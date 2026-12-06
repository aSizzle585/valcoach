"""In-game A/B for the Phase 2 recorder: which capture settings cost Valorant how much? (dev-only)

In the Range, with Valorant fullscreen and focused:
    .venv\\Scripts\\python tools\\recorder_ab.py --label uncapped
    .venv\\Scripts\\python tools\\recorder_ab.py --label cap144

What it does
- Runs the real recorder (valcoach.recorder) in each named preset for 30 s. The run is split
  into blocks of about 2 minutes, shorter than the Range's ~3 minute AFK kick: off, preset A,
  preset B, off. Each preset is compared with the off phases of its own block. There are 2
  rounds, the second in reverse order, to cancel drift.
- Between blocks: ONE beep = press jump (Space) once, without touching the mouse. That resets
  the AFK timer and leaves your view where it was.
- Kick detection, after every phase (outside the measured window): a one-frame screenshot
  must show the in-game HUD (top bar + bottom bar, compared with a reference taken at the
  start); recorder phases also check every HUD frame they archived; and PresentMon's frames
  must show no menu/loading signature and no scene change inside the window. If any check
  fails, the whole block is discarded and repeated.
- THREE quick beeps = you're out of the Range (kicked, loading, menu or pause). Go back in and
  stand still; the tool waits, then repeats the interrupted block.
- Two long beeps = done.
- Measures Valorant with PresentMon (Intel's ETW-based frame tracer; it reads OS events and
  never touches the game): FPS, 1% lows, present mode, display latency, and GPU/CPU busy time
  per frame. Nothing captures the screen during an "off" measurement window.
- Also samples ffmpeg and this script's CPU, GPU and encoder load (NVML), and each preset's
  disk write rate.
- Prints one short status line per block attempt (block N of M, attempt, pass/fail and why);
  the beeps are the signal to act.
- Writes one file to paste back: %LOCALAPPDATA%\\ValCoach\\dev\\ab\\<time>\\ab_result.txt

Re-check an earlier run, dropping phases that weren't really in the Range:
    .venv\\Scripts\\python tools\\recorder_ab.py --reanalyze <run folder>

Full-match check (the Phase 2 exit item: on-time pruning over a real match):
    .venv\\Scripts\\python tools\\recorder_ab.py --match

End-to-end check outside the Range (VALORANT in the menus, or closed): PresentMon streaming,
calibration, recorder and every kick check run, but checks only report and there are no beeps:
    .venv\\Scripts\\python tools\\recorder_ab.py --dry-run
"""

from __future__ import annotations

import argparse
import bisect
import csv
import json
import os
import shutil
import statistics
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field, fields
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from valcoach.core import ffmpeg as ffm  # noqa: E402
from valcoach.core import game, paths, priority  # noqa: E402
from valcoach.recorder import DEFAULT, HUD_REGIONS, PRESETS, Recorder, encoders, export_window  # noqa: E402
from valcoach.recorder import command as rcommand  # noqa: E402
from valcoach.recorder.tap import crop_box  # noqa: E402

# Presets in round order; blocks take them two at a time.
ORDER = ["dda-1440p60-cq23", "dda-capture-only", "wgc-capture-only", "dda-1440p60-cq23-nohud",
         "dda-1440p30-cq28", "wgc-1440p60-cq23", "wgc-1080p60-cq23", "wgc-1080p30-cq28"]
OFF = "off"
LEAD_IN_S = 15
BREAK_S = 8.0               # input break between blocks (one beep: press jump)
PER_PHASE_OVERHEAD_S = 2.5  # start/stop ffmpeg, screenshot, archive check
MAX_ATTEMPTS = 4            # per block
WAIT_FOR_RANGE_S = 15 * 60  # give up waiting for a re-entry after this long
PM_SESSION = "ValCoachAB"
# In the Range the HUD scores 0.65-1.0 (any agent, any spot); loading, menus and the pause
# overlay score <= 0.32 (measured on both 2026-12-05 runs).
HUD_MIN = 0.5
# Menus and loading screens: each frame is displayed as soon as the GPU finishes it, so display
# latency ~= GPU busy. In the Range (any preset, capped or not) they differ by >= 0.25 ms.
OUT_SIGNATURE_MS = 0.08
STEP_RATIO = 1.35           # GPU busy changing more than this inside one window = the scene changed
BIN_S = 2.0
# Frame-limited windows (an FPS cap: GPU busy < LIMITED_GPU_SHARE of the frame time; the Range at
# 144 measured 0.18-0.40, uncapped 0.90-1.00) need other checks. There the GPU idles most of each
# frame and changes clock speed by itself, so GPU busy drifts by up to 1.75x with nothing on screen
# changing; and display latency depends on where frames land against the refresh, so it can sit
# right on GPU busy for a whole window in the Range. Both misfired on 2026-12-06 (172116: 14 of 18
# windows discarded while standing still). What a cap does hold steady is the frame rate: every
# Range window at 144 kept its 2 s bins within 1.0% (8 runs, 2026-12-05/06).
LIMITED_GPU_SHARE = 0.6
LIMITED_FPS_SPREAD = 1.03   # max/min 2 s bin FPS in a frame-limited window
LIMITED_GPU_RATIO = 2.5     # gross change in GPU work (a menu or loading screen), even when limited


# -- schedule ------------------------------------------------------------------------------------
@dataclass
class Block:
    round: int
    names: list[str]


def blocks(variants: list[str], rounds: int) -> list[Block]:
    """Blocks of [off, A, B, off] (or [off, A, off]); odd rounds run the presets in reverse."""
    out: list[Block] = []
    for r in range(rounds):
        vs = variants if r % 2 == 0 else list(reversed(variants))
        for i in range(0, len(vs), 2):
            out.append(Block(r, [OFF, *vs[i:i + 2], OFF]))
    return out


def estimate_seconds(plan: list[Block], phase_s: float) -> float:
    n = sum(len(b.names) for b in plan)
    return LEAD_IN_S + n * (phase_s + PER_PHASE_OVERHEAD_S) + max(0, len(plan) - 1) * BREAK_S


def block_seconds(b: Block, phase_s: float) -> float:
    return len(b.names) * (phase_s + PER_PHASE_OVERHEAD_S)


# -- beeps (a test tool in the Range, never the app) ------------------------------------------------
def beep(kind: str, enabled: bool = True) -> None:
    if not enabled or sys.platform != "win32":
        return
    import winsound

    if kind == "jump":
        winsound.Beep(880, 300)
    elif kind == "out":
        for _ in range(3):
            winsound.Beep(1400, 120)
            time.sleep(0.08)
    elif kind == "done":
        winsound.Beep(660, 500)
        winsound.Beep(880, 700)


# -- PresentMon ----------------------------------------------------------------------------------
def find_presentmon() -> Path | None:
    d = paths.dev_dir(create=False) / "tools" / "presentmon"
    found = sorted(d.glob("PresentMon*.exe")) if d.exists() else []
    if found:
        return found[-1]
    w = shutil.which("PresentMon") or shutil.which("PresentMon-x64")
    return Path(w) if w else None


def qpc_frequency() -> int:
    """Ticks per second of QueryPerformanceCounter, the clock PresentMon's --qpc_time uses.

    Python's time.perf_counter() reads the same counter on Windows, so PresentMon frames and the
    phase windows share one clock (local-time stamps would depend on the shell's TZ setting).
    """
    if sys.platform != "win32":
        return 1_000_000_000
    import ctypes

    f = ctypes.c_int64()
    ctypes.windll.kernel32.QueryPerformanceFrequency(ctypes.byref(f))
    return f.value


def _f(v: str | None) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x else None  # NaN -> None


@dataclass
class Frames:
    t: list[float] = field(default_factory=list)          # perf_counter seconds
    between: list[float] = field(default_factory=list)    # ms between presents
    until_displayed: list[float | None] = field(default_factory=list)
    gpu_busy: list[float | None] = field(default_factory=list)
    cpu_busy: list[float | None] = field(default_factory=list)
    mode: list[str] = field(default_factory=list)

    def add(self, row: dict, freq: int) -> None:
        ts = row.get("CPUStartQPC") or row.get("TimeInQPC")
        between = _f(row.get("MsBetweenPresents"))
        if not ts or between is None:
            return
        try:
            t = int(ts) / freq
        except ValueError:
            return
        self.t.append(t)
        self.between.append(between)
        self.until_displayed.append(_f(row.get("MsUntilDisplayed")))
        self.gpu_busy.append(_f(row.get("MsGPUBusy")))
        self.cpu_busy.append(_f(row.get("MsCPUBusy")))
        self.mode.append(row.get("PresentMode", ""))


def load_presentmon(csv_path: Path, freq: int | None = None) -> Frames:
    freq = freq or qpc_frequency()
    fr = Frames()
    with csv_path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            fr.add(row, freq)
    return fr


class PmStream:
    """PresentMon's CSV rows, read from its stdout as they arrive (about once a second).

    PresentMon keeps its --output_file open without read sharing, so the file can't be tailed
    while it runs. A reader thread saves every line to `raw_path` (for --reanalyze) and queues it;
    poll() parses the queued rows on the caller's thread, so `frames` only changes there."""

    def __init__(self, freq: int | None = None):
        self.freq = freq or qpc_frequency()
        self.frames = Frames()
        self.header: list[str] | None = None
        self.lines_seen = 0
        self._pending: list[str] = []
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def feed(self, line: str) -> None:
        with self._lock:
            self._pending.append(line)
            self.lines_seen += 1

    def poll(self) -> int:
        with self._lock:
            lines, self._pending = self._pending, []
        n = 0
        for row in csv.reader(line.rstrip("\r\n") for line in lines):
            if not row:
                continue
            if self.header is None:
                self.header = [c.lstrip("\ufeff") for c in row]
                continue
            self.frames.add(dict(zip(self.header, row)), self.freq)
            n += 1
        return n

    def attach(self, stdout, raw_path: Path) -> None:
        def pump():
            with raw_path.open("w", encoding="utf-8", newline="") as raw:
                for b in stdout:
                    line = b.decode("utf-8", errors="replace")
                    raw.write(line.replace("\r\n", "\n"))
                    self.feed(line)
                raw.flush()

        self._thread = threading.Thread(target=pump, daemon=True)
        self._thread.start()

    def wait_closed(self, timeout: float = 10.0) -> None:
        if self._thread is not None:
            self._thread.join(timeout)


def _pct(sorted_vals: list[float], q: float) -> float:
    return sorted_vals[min(len(sorted_vals) - 1, int(q * (len(sorted_vals) - 1)))]


def frame_stats(fr: Frames, t0: float, t1: float) -> dict | None:
    idx = [i for i, t in enumerate(fr.t) if t0 <= t < t1]
    if len(idx) < 20:
        return None
    ft = sorted(fr.between[i] for i in idx)
    disp = [fr.until_displayed[i] for i in idx if fr.until_displayed[i] is not None]
    gpu = [fr.gpu_busy[i] for i in idx if fr.gpu_busy[i] is not None]
    cpu = [fr.cpu_busy[i] for i in idx if fr.cpu_busy[i] is not None]
    modes: dict[str, int] = {}
    for i in idx:
        modes[fr.mode[i]] = modes.get(fr.mode[i], 0) + 1
    med = statistics.median(ft)
    return {
        "frames": len(idx),
        "fps_median": round(1000 / med, 1) if med else None,
        "fps_avg": round(len(idx) / (t1 - t0), 1),
        "fps_1pct_low": round(1000 / _pct(ft, 0.99), 1),
        "frametime_p99_ms": round(_pct(ft, 0.99), 3),
        "display_latency_ms": round(statistics.median(disp), 3) if disp else None,
        "not_displayed_pct": round(100 * (1 - len(disp) / len(idx)), 1),
        "gpu_busy_ms": round(statistics.median(gpu), 3) if gpu else None,
        "cpu_busy_ms": round(statistics.median(cpu), 3) if cpu else None,
        "present_modes": {k: round(100 * v / len(idx), 1) for k, v in sorted(modes.items(), key=lambda kv: -kv[1])},
    }


def _bins(fr: Frames, t0: float, t1: float) -> list[tuple[float, float, float | None, float]]:
    """(bin start offset, median GPU busy, median display latency, median frame time) per BIN_S."""
    out = []
    t = t0
    while t < t1:
        a, b = bisect.bisect_left(fr.t, t), bisect.bisect_left(fr.t, min(t + BIN_S, t1))
        g = [x for x in fr.gpu_busy[a:b] if x is not None]
        if b - a >= 5 and g:
            lat = [x for x in fr.until_displayed[a:b] if x is not None]
            out.append((t - t0, statistics.median(g), statistics.median(lat) if lat else None,
                        statistics.median(fr.between[a:b])))
        t += BIN_S
    return out


def frame_limited(bins) -> bool:
    """An FPS cap sets the pace, not the GPU (see LIMITED_GPU_SHARE)."""
    return statistics.median(b[1] for b in bins) < LIMITED_GPU_SHARE * statistics.median(b[3] for b in bins)


def window_check(fr: Frames, t0: float, t1: float) -> tuple[bool, str]:
    """Was Valorant rendering the same Range scene for the whole window?"""
    bins = _bins(fr, t0, t1)
    if not bins:
        return False, "no PresentMon frames"
    if frame_limited(bins):
        fps = [1000 / b[3] for b in bins if b[3] > 0]
        if max(fps) / min(fps) > LIMITED_FPS_SPREAD:
            return False, f"frame rate changed under the cap ({min(fps):.0f}->{max(fps):.0f} FPS)"
        lo, hi = min(b[1] for b in bins), max(b[1] for b in bins)
        if lo <= 0 or hi / lo > LIMITED_GPU_RATIO:
            return False, f"GPU work changed {hi / lo:.1f}x under the cap ({lo:.2f}->{hi:.2f} ms)"
        return True, ""
    for off, g, lat, _ in bins:
        if lat is not None and abs(g - lat) < OUT_SIGNATURE_MS:
            return False, f"menu/loading signature at +{off:.0f}s"
    lo, hi = min(b[1] for b in bins), max(b[1] for b in bins)
    if lo <= 0 or hi / lo > STEP_RATIO:
        return False, f"scene changed (GPU busy {lo:.2f}->{hi:.2f} ms)"
    return True, ""


def in_range_now(fr: Frames, seconds: float = 4.0) -> bool:
    """PresentMon's last few seconds look like the Range (no menu/loading signature)."""
    if not fr.t:
        return False
    t1 = fr.t[-1]
    bins = _bins(fr, t1 - seconds, t1)
    if not bins:
        return False
    if frame_limited(bins):  # the latency signature means nothing under a cap; the HUD screenshot decides
        return True
    return all(lat is None or abs(g - lat) >= OUT_SIGNATURE_MS for _, g, lat, _ in bins)


# -- HUD presence (kick detection) ----------------------------------------------------------------
class HudDetector:
    """Is the in-game HUD on screen? Gradient correlation with a reference taken in the Range.

    Two parts must match: the top bar (score strip) and the best of three bottom-bar boxes
    (health, ammo, credits). Gradients and per-box scores make it work across agents (ability
    icons differ) and in front of a bright background (the Range's START sign)."""

    BOXES = {"health": (0.26, 0.40), "ammo": (0.60, 0.75), "credits": (0.88, 1.0)}

    def __init__(self, screen: tuple[int, int], regions: dict | None = None):
        regions = regions or HUD_REGIONS
        w, h = screen
        self.top_box = crop_box("top", regions["top"], w, h)
        self.bottom_box = crop_box("bottom", regions["bottom"], w, h)
        self.ref: tuple | None = None

    @staticmethod
    def _grad(img):
        import cv2
        import numpy as np

        g = cv2.GaussianBlur(np.ascontiguousarray(img), (3, 3), 0).astype(np.float32)
        return cv2.magnitude(cv2.Sobel(g, cv2.CV_32F, 1, 0), cv2.Sobel(g, cv2.CV_32F, 0, 1))

    @staticmethod
    def _ncc(a, b) -> float:
        a = a - a.mean()
        b = b - b.mean()
        d = float((a * a).sum() * (b * b).sum()) ** 0.5
        return float((a * b).sum() / d) if d else 0.0

    def crops(self, gray_full):
        t, b = self.top_box, self.bottom_box
        return gray_full[t.y:t.y + t.h, t.x:t.x + t.w], gray_full[b.y:b.y + b.h, b.x:b.x + b.w]

    def set_reference(self, top, bottom) -> None:
        self.ref = (self._grad(top), self._grad(bottom))

    def scores(self, top, bottom) -> dict:
        if self.ref is None:
            raise RuntimeError("no HUD reference yet")
        rt, rb = self.ref
        gt, gb = self._grad(top), self._grad(bottom)
        w = gb.shape[1]
        out = {"top": round(self._ncc(gt, rt), 3)}
        for k, (x0, x1) in self.BOXES.items():
            a, b = int(x0 * w), int(x1 * w)
            out[k] = round(self._ncc(gb[:, a:b], rb[:, a:b]), 3)
        return out

    def in_game(self, top, bottom) -> bool:
        s = self.scores(top, bottom)
        return s["top"] >= HUD_MIN and max(s["health"], s["ammo"], s["credits"]) >= HUD_MIN


def hud_on_screen(gray) -> bool:
    """The in-game top bar is on screen, at any HUD scale (no reference needed)."""
    from valcoach.hud import layout_detect

    return layout_detect.detect([gray]).source == "detected"


def grab_gray(ff, screen: tuple[int, int], monitor: int = 0):
    """One full-screen grayscale frame (Desktop Duplication), only ever between measured windows."""
    import numpy as np

    w, h = screen
    r = subprocess.run([str(ff.ffmpeg), "-hide_banner", "-loglevel", "error", "-filter_complex",
                        f"ddagrab=output_idx={monitor}:framerate=10:draw_mouse=0,hwdownload,format=bgra,format=gray",
                        "-frames:v", "1", "-f", "rawvideo", "-"],
                       capture_output=True, timeout=20, creationflags=priority.popen_flags())
    if r.returncode != 0 or len(r.stdout) < w * h:
        return None
    return np.frombuffer(r.stdout[:w * h], np.uint8).reshape(h, w)


def archive_crops(ff, mkv: Path, hud: HudDetector, archive_regions=DEFAULT.archive_regions) -> list[tuple]:
    """(top, bottom) grayscale crops at 1 fps from a recorder phase's HUD archive."""
    import numpy as np

    def stream(name, box):
        r = subprocess.run([str(ff.ffmpeg), "-hide_banner", "-loglevel", "error", "-i", str(mkv),
                            "-map", f"0:v:{archive_regions.index(name)}", "-vf", "fps=1",
                            "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                           capture_output=True, timeout=60, creationflags=priority.popen_flags())
        n = len(r.stdout) // (box.w * box.h)
        return np.frombuffer(r.stdout[:n * box.w * box.h], np.uint8).reshape(n, box.h, box.w)

    tops, bottoms = stream("top", hud.top_box), stream("bottom", hud.bottom_box)
    return list(zip(tops, bottoms))


# -- load sampling (ffmpeg / this script CPU, GPU and encoder load) ------------------------------
class GpuLoad:
    """GPU and video-encoder utilisation from NVML (nvml.dll ships with the NVIDIA driver).

    Falls back to one nvidia-smi call per sample. (A streaming `nvidia-smi -lms` is block-buffered
    on a pipe, so its samples arrive late and land in the wrong phase.)
    """

    def __init__(self):
        import ctypes

        self.ct = ctypes
        self.lib = self.h = None
        try:
            lib = ctypes.CDLL("nvml.dll")
            if lib.nvmlInit_v2() == 0:
                h = ctypes.c_void_p()
                if lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(h)) == 0:
                    self.lib, self.h = lib, h
        except OSError:
            pass
        self.smi = shutil.which("nvidia-smi")

    def sample(self) -> dict:
        ct = self.ct
        if self.lib is not None:
            class Util(ct.Structure):
                _fields_ = [("gpu", ct.c_uint), ("memory", ct.c_uint)]

            u, enc, period = Util(), ct.c_uint(), ct.c_uint()
            out = {}
            if self.lib.nvmlDeviceGetUtilizationRates(self.h, ct.byref(u)) == 0:
                out["gpu"] = float(u.gpu)
            if self.lib.nvmlDeviceGetEncoderUtilization(self.h, ct.byref(enc), ct.byref(period)) == 0:
                out["enc"] = float(enc.value)
            return out
        if self.smi:
            q = subprocess.run([self.smi, "--query-gpu=utilization.gpu,utilization.encoder",
                                "--format=csv,noheader,nounits"], capture_output=True, text=True,
                               creationflags=priority.popen_flags())
            try:
                g, e = (float(x) for x in q.stdout.strip().split(","))
                return {"gpu": g, "enc": e}
            except ValueError:
                pass
        return {}


class LoadSampler(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.rows: list[dict] = []
        self.ffmpeg_pid: int | None = None
        self.stop = threading.Event()

    def run(self):
        import psutil

        gpu = GpuLoad()
        me = psutil.Process()
        me.cpu_percent(None)
        ff_proc, ff_pid = None, None
        ncpu = psutil.cpu_count() or 1
        while not self.stop.wait(1.0):
            row = {"t": time.perf_counter(), **gpu.sample()}
            row["cpu_tool"] = me.cpu_percent(None) / ncpu
            if self.ffmpeg_pid != ff_pid:
                ff_pid = self.ffmpeg_pid
                ff_proc = None
                if ff_pid:
                    try:
                        ff_proc = psutil.Process(ff_pid)  # our own child process
                        ff_proc.cpu_percent(None)
                    except psutil.Error:
                        ff_proc = None
            if ff_proc is not None:
                try:
                    row["cpu_ffmpeg"] = ff_proc.cpu_percent(None) / ncpu
                except psutil.Error:
                    pass
            self.rows.append(row)

    def stats(self, t0: float, t1: float) -> dict:
        sel = [r for r in self.rows if t0 <= r["t"] < t1]

        def med(k):
            v = [r[k] for r in sel if k in r]
            return round(statistics.median(v), 1) if v else None

        return {k: med(k) for k in ("cpu_ffmpeg", "cpu_tool", "gpu", "enc")}


# -- running phases ------------------------------------------------------------------------------
@dataclass
class Phase:
    round: int
    name: str
    start: float = 0.0        # perf_counter seconds (the clock PresentMon's QPC times map to)
    end: float = 0.0
    measure_from: float = 0.0
    recorder: dict | None = None
    block: str = ""           # block attempt id; presets are compared with off phases of the same one
    valid: bool = True
    reason: str = ""
    rec_dir: str = ""
    check: str = ""           # dry run: what the kick checks found


def run_phase(ph: Phase, phase_s: float, settle_s: float, run_dir: Path, ff, enc_avail, screen,
              sampler: LoadSampler, keep_sample: bool) -> None:
    ph.start = time.perf_counter()
    ph.measure_from = ph.start + settle_s
    if ph.name == OFF:
        time.sleep(phase_s)
        ph.end = time.perf_counter()
        return
    s = PRESETS[ph.name].with_(buffer_seconds=20.0, archive_keep_seconds=600.0)  # prune video as it goes
    d = run_dir / "rec" / f"{ph.block or 'r%d' % ph.round}_{ph.name}"
    ph.rec_dir = str(d)
    # The tap's frames go to a consumer that drops them (the live readers will take ~2 ms each).
    rec = Recorder(s, root=d, log_dir=run_dir / "logs", ffmpeg=ff, encoders_available=enc_avail, screen=screen,
                   on_hud=lambda frame: None)
    rec.start()
    try:
        sampler.ffmpeg_pid = rec._run.proc.pid if rec._run else None
        time.sleep(max(0.0, phase_s - 6.0))
        if keep_sample and s.encode:  # keep ~6 s of video per preset to compare quality afterwards
            now = rec.now()
            rec.protect(now - 1.0, now + 5.0, run_dir / "samples" / ph.name, mode="copy")
        time.sleep(min(6.0, phase_s))
        ph.end = time.perf_counter()
    finally:  # an interrupted phase still stops its ffmpeg
        sampler.ffmpeg_pid = None
        rec.stop()
    st = rec.status()
    secs = max(1e-6, ph.end - ph.start)
    ph.recorder = {
        "encoder": st["encoder"], "size": st["recorded_size"], "fps": st["fps"], "runs": st["runs"],
        "error": st["error"], "tap_frames": st["tap_frames"], "tap_dropped": st["tap_dropped"],
        "tap_fps": round(st["tap_frames"] / secs, 2),
        "video_mb_min": round(rec.ring.bytes_completed / 1e6 / secs * 60, 1),
        "archive_mb_min": round(rec.archive.bytes_completed / 1e6 / secs * 60, 1),
        "gaps": len(st["video"]["gaps"]),
    }


def phase_archive(ph: Phase, run_dir: Path) -> Path | None:
    d = Path(ph.rec_dir) if ph.rec_dir else run_dir / "rec" / f"r{ph.round}_{ph.name}"
    mkv = sorted((d / "hud").glob("hud_*.mkv"))
    return mkv[0] if mkv else None


def archive_check(ff, ph: Phase, run_dir: Path, hud: HudDetector, settle_s: float) -> tuple[bool, str]:
    """Every archived HUD frame of the measured window shows the in-game HUD."""
    mkv = phase_archive(ph, run_dir)
    if mkv is None:
        return True, ""  # capture-only / no-HUD presets archive nothing
    frames = archive_crops(ff, mkv, hud)
    for k, (top, bottom) in enumerate(frames):
        if k >= settle_s - 1 and not hud.in_game(top, bottom):
            return False, f"HUD missing in the archive at +{k}s"
    return True, ""


def start_presentmon(pm: Path, seconds: float, log: Path, target: str | None = game.GAME_EXE) -> subprocess.Popen:
    """PresentMon writing its CSV to stdout (read it with PmStream.attach). target None = every process."""
    return subprocess.Popen(
        [str(pm), *(["--process_name", target] if target else []), "--output_stdout", "--qpc_time",
         "--no_console_stats", "--session_name", PM_SESSION, "--stop_existing_session",
         "--timed", str(int(seconds)), "--terminate_after_timed"],
        stdout=subprocess.PIPE, stderr=log.open("w"), creationflags=priority.NO_WINDOW)


def stop_presentmon(pm: Path, proc: subprocess.Popen | None, stream: PmStream | None) -> None:
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
    subprocess.run([str(pm), "--terminate_existing_session", "--session_name", PM_SESSION],
                   capture_output=True, creationflags=priority.NO_WINDOW)
    if stream is not None:
        stream.wait_closed()


# -- analysis ------------------------------------------------------------------------------------
def _chg(on, off):
    if on is None or off in (None, 0):
        return None
    return round(100 * (on - off) / off, 1)


def _block_of(ph: Phase) -> str:
    return ph.block or f"r{ph.round}"


def _prev_off(phases, i):
    for j in range(i - 1, -1, -1):
        if phases[j].name == OFF and _block_of(phases[j]) == _block_of(phases[i]):
            return j
    return None


def _next_off(phases, i):
    for j in range(i + 1, len(phases)):
        if phases[j].name == OFF and _block_of(phases[j]) == _block_of(phases[i]):
            return j
    return None


def compare(phases: list[Phase], fr: Frames | None, sampler: LoadSampler | None,
            loads: dict | None = None) -> dict:
    """Each valid preset phase against the mean of the valid off phases around it in its block."""
    stats = {}
    for i, ph in enumerate(phases):
        st = frame_stats(fr, ph.measure_from, ph.end) if (fr and ph.valid) else None
        ld = sampler.stats(ph.measure_from, ph.end) if sampler else (loads or {}).get((ph.name, ph.round), {})
        stats[i] = (st, ld)
    per_variant: dict[str, list[dict]] = {}
    for i, ph in enumerate(phases):
        if ph.name == OFF or not ph.valid:
            continue
        offs = [j for j in (_prev_off(phases, i), _next_off(phases, i))
                if j is not None and phases[j].valid and stats[j][0]]
        on = stats[i][0]
        entry = {"round": ph.round, "block": ph.block, "on": on, "load": stats[i][1], "recorder": ph.recorder,
                 "off_phases": len(offs)}
        if on and offs:
            base = {k: statistics.mean(stats[j][0][k] for j in offs if stats[j][0][k] is not None)
                    for k in ("fps_median", "fps_1pct_low", "display_latency_ms", "gpu_busy_ms", "cpu_busy_ms")
                    if any(stats[j][0][k] is not None for j in offs)}
            entry["off"] = {**base, "present_modes": stats[offs[0]][0]["present_modes"]}
            entry["change_pct"] = {k: _chg(on.get(k), base.get(k)) for k in base}
        per_variant.setdefault(ph.name, []).append(entry)
    return per_variant


def _mean(vals):
    vals = [v for v in vals if v is not None]
    return round(statistics.mean(vals), 1) if vals else None


def summary_text(meta: dict, per_variant: dict, off_all: list[dict], discarded: list[dict] | None = None,
                 presets: list[str] | None = None) -> str:
    L = ["ValCoach recorder A/B", f"date: {meta['date']}  label: {meta['label']}",
         f"screen: {meta['screen']}  encoders: {meta['encoders']}  phase: {meta['phase_s']}s "
         f"(first {meta['settle_s']}s not measured)  rounds: {meta['rounds']}  presentmon: {meta['presentmon']}"]
    if meta.get("note"):
        L.append(meta["note"])
    if off_all:
        L.append("recorder OFF (valid phases): fps median " + ", ".join(str(o["fps_median"]) for o in off_all)
                 + f" | present mode {off_all[0]['present_modes']} | display latency "
                 + ", ".join(str(o["display_latency_ms"]) for o in off_all) + " ms")
    L.append("")
    L.append("preset | clean rounds | FPS med off->on (chg%) | 1% low chg% | GPU busy ms/frame off->on | CPU busy chg% | "
             "display latency ms off->on | present mode ON | enc% gpu% ffmpegCPU% toolCPU% | MB/min video+hud | tap fps/drops")
    for name in (presets or list(per_variant)):
        entries = per_variant.get(name, [])
        ok = [e for e in entries if e.get("change_pct")]
        if not ok:
            L.append(f"{name} | 0 | no clean measurement")
            continue

        def avg(path):
            vals = []
            for e in ok:
                cur = e
                for k in path:
                    cur = (cur or {}).get(k)
                vals.append(cur)
            return _mean(vals)

        rec = [e["recorder"] or {} for e in ok]
        modes = ok[0]["on"]["present_modes"]
        L.append(
            f"{name} | {len(ok)} | {avg(('off', 'fps_median'))}->{avg(('on', 'fps_median'))} ({avg(('change_pct', 'fps_median'))}%) "
            f"| {avg(('change_pct', 'fps_1pct_low'))}% "
            f"| {avg(('off', 'gpu_busy_ms'))}->{avg(('on', 'gpu_busy_ms'))} "
            f"| {avg(('change_pct', 'cpu_busy_ms'))}% "
            f"| {avg(('off', 'display_latency_ms'))}->{avg(('on', 'display_latency_ms'))} "
            f"| {modes} "
            f"| {avg(('load', 'enc'))} {avg(('load', 'gpu'))} {avg(('load', 'cpu_ffmpeg'))} {avg(('load', 'cpu_tool'))} "
            f"| {_mean([r.get('video_mb_min') for r in rec])}+{_mean([r.get('archive_mb_min') for r in rec])} "
            f"| {_mean([r.get('tap_fps') for r in rec])}/{sum(r.get('tap_dropped', 0) for r in rec)}")
        problems = [r for r in rec if r.get("error") or (r.get("runs") or 1) > 1 or r.get("gaps")]
        if problems:
            L.append(f"  ! recorder issues: {problems}")
        per_round = [(e["round"], e["change_pct"]["fps_median"], e["change_pct"].get("fps_1pct_low"),
                      e["off_phases"]) for e in ok]
        L.append(f"  per measurement (round, FPS chg%, 1% low chg%, off phases used): {per_round}  "
                 f"encoder: {rec[0].get('encoder')} size: {rec[0].get('size')} fps: {rec[0].get('fps')}")
    if discarded:
        L.append("")
        L.append(f"discarded phases ({len(discarded)}):")
        for d in discarded:
            L.append(f"  {d['block'] + ' ' if d['block'] else ''}r{d['round']} {d['name']}: {d['reason']}")
    L.append("")
    L.append(f"run folder: {meta['run_dir']}")
    return "\n".join(L) + "\n"


def block_status(bi: int, n: int, blk: Block, attempt: int, ok: bool, last: Phase, out_now: bool) -> str:
    """One terminal line per block attempt."""
    head = f"{time.strftime('%H:%M:%S')} block {bi + 1} of {n} (round {blk.round + 1}), attempt {attempt}/{MAX_ATTEMPTS}:"
    if ok:
        return f"{head} pass"
    why = f"FAIL in {last.name}: {last.reason}"
    if out_now:
        return f"{head} {why}"
    return f"{head} {why}; " + ("repeating" if attempt < MAX_ATTEMPTS else "giving up on this block")


def _discarded(phases: list[Phase]) -> list[dict]:
    return [{"block": p.block, "round": p.round, "name": p.name, "reason": p.reason}
            for p in phases if not p.valid]


# -- modes -----------------------------------------------------------------------------------------
class Checker:
    """Kick detection between phases: screenshot HUD, archived HUD frames, PresentMon window."""

    def __init__(self, ff, screen, stream: PmStream | None, run_dir: Path, settle_s: float, beeps: bool):
        self.ff, self.screen, self.stream, self.run_dir, self.settle_s, self.beeps = ff, screen, stream, run_dir, settle_s, beeps
        self.hud = HudDetector(screen)
        self.last: dict = {}

    def screenshot_in_game(self) -> bool:
        img = grab_gray(self.ff, self.screen)
        return img is not None and self.hud.in_game(*self.hud.crops(img))

    def calibrate(self, require_range: bool = True, timeout: float = WAIT_FOR_RANGE_S) -> tuple[bool, str]:
        """Takes the HUD reference once PresentMon says Valorant is rendering a scene, not a menu.

        require_range=False (dry run) only needs PresentMon rows to be arriving."""
        deadline = time.perf_counter() + timeout
        while time.perf_counter() < deadline:
            if self.stream:
                self.stream.poll()
            frames = self.stream.frames if self.stream else None
            streaming = frames is None or bool(frames.t)
            if streaming and (not require_range or frames is None or in_range_now(frames)):
                img = grab_gray(self.ff, self.screen)
                # Under an FPS cap PresentMon can't tell a menu from the Range: the reference must
                # also show the in-game top bar (hud/layout_detect, built from development frames).
                if img is not None and (not require_range or hud_on_screen(img)):
                    self.hud.set_reference(*self.hud.crops(img))
                    return True, ""
            if require_range:
                beep("out", self.beeps)
            time.sleep(5 if require_range else 1)
        if self.stream and not self.stream.frames.t:
            return False, f"no PresentMon rows in {timeout:.0f} s"
        return False, "never saw the Range"

    def _catch_up(self, until: float) -> float | None:
        """Waits (<= 4 s) until PresentMon rows reach `until`; returns how long that took."""
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < 4:
            self.stream.poll()
            if self.stream.frames.t and self.stream.frames.t[-1] >= until:
                return round(time.perf_counter() - t0, 2)
            time.sleep(0.25)
        return None

    def check(self, ph: Phase) -> tuple[bool, str, bool]:
        """(ok, reason, out_of_range_now) for a finished phase. self.last holds the details."""
        self.last = {}
        in_game = self.screenshot_in_game()
        self.last["screenshot_hud"] = in_game
        if not in_game:
            return False, "not in the Range at the end of the phase (HUD gone)", True
        ok, reason = archive_check(self.ff, ph, self.run_dir, self.hud, self.settle_s)
        if not ok:
            return False, reason, False
        if self.stream:
            self.last["pm_wait_s"] = self._catch_up(ph.end - 0.5)
            self.last["pm_rows"] = len(self.stream.frames.t)
            ok, reason = window_check(self.stream.frames, ph.measure_from, ph.end)
            if not ok:
                return False, reason, False
        return True, "", False

    def wait_for_range(self) -> bool:
        """After a kick: wait until two screenshots in a row show the HUD again, then let you settle."""
        beep("out", self.beeps)
        deadline, streak, last_beep = time.perf_counter() + WAIT_FOR_RANGE_S, 0, time.perf_counter()
        while time.perf_counter() < deadline:
            time.sleep(3)
            streak = streak + 1 if self.screenshot_in_game() else 0
            if streak >= 2:
                time.sleep(5)
                return True
            if time.perf_counter() - last_beep > 30:  # remind every 30 s
                beep("out", self.beeps)
                last_beep = time.perf_counter()
        return False


def ab(a) -> int:
    ff = ffm.resolve()
    pm = find_presentmon()
    running = game.is_running()
    if not a.dry_run:
        if not running:
            print("VALORANT isn't running. Start the Range first, then run this again.")
            return 2
        if pm is None:
            print(f"PresentMon not found. Put PresentMon-<version>-x64.exe in "
                  f"{paths.dev_dir(create=False) / 'tools' / 'presentmon'}")
            return 2
    # A dry run traces VALORANT when it's open (menus are fine), else every process (without admin,
    # PresentMon can't single out system processes such as dwm.exe).
    pm_target = game.GAME_EXE if running else None
    variants = [v.strip() for v in a.variants.split(",")] if a.variants else ORDER
    unknown = [v for v in variants if v not in PRESETS]
    if unknown:
        print(f"unknown presets: {unknown}; choose from {list(PRESETS)}")
        return 2
    plan = blocks(variants, a.rounds)
    total = estimate_seconds(plan, a.phase_seconds)
    longest = max(block_seconds(b, a.phase_seconds) for b in plan)
    run_dir = paths.dev_dir() / "ab" / time.strftime("%Y%m%d-%H%M%S")
    (run_dir / "logs").mkdir(parents=True, exist_ok=True)
    beeps = not a.dry_run and not a.no_beep
    if a.dry_run:
        print(f"Dry run: {len(plan)} blocks, about {total / 60:.1f} minutes. PresentMon traces {pm_target or 'every process'}; checks are "
              "reported, not acted on; no beeps.", flush=True)
    else:
        print(f"Recorder A/B ({a.label}): {len(plan)} blocks (longest {longest / 60:.1f} min), about {total / 60:.0f} minutes\n"
              f"if nothing interrupts it. Switch to VALORANT now and stand still in the Range; measuring starts in {LEAD_IN_S} s.\n"
              "  ONE beep    = press jump (Space) once, don't touch the mouse\n"
              "  THREE beeps = you're out of the Range (kicked/menu/pause): go back in and stand still;\n"
              "                the interrupted block is repeated automatically\n"
              "  TWO long beeps = done. One status line per block appears below.", flush=True)

    priority.lower_this_process()
    enc_avail = encoders.probe(ff.ffmpeg)
    screen = rcommand.probe_screen(ff.ffmpeg, DEFAULT)
    pm_proc = stream = None
    sampler = LoadSampler()
    phases: list[Phase] = []
    aborted, crashed = "", None
    try:
        if pm is not None:
            pm_proc = start_presentmon(pm, total + 2 * WAIT_FOR_RANGE_S + 600, run_dir / "presentmon.log", pm_target)
            stream = PmStream()
            stream.attach(pm_proc.stdout, run_dir / "presentmon.csv")
        sampler.start()
        time.sleep(LEAD_IN_S)

        checker = Checker(ff, screen, stream, run_dir, a.settle_seconds, beeps)
        ok, why = checker.calibrate(require_range=not a.dry_run, timeout=30 if a.dry_run else WAIT_FOR_RANGE_S)
        if not ok:
            aborted = f"calibration failed: {why}"
        seen: set[str] = set()
        for bi, blk in enumerate(plan):
            if aborted:
                break
            for attempt in range(1, MAX_ATTEMPTS + 1):
                bid = f"b{bi:02d}a{attempt}"
                done, ok, out_now = [], True, False
                for name in blk.names:
                    ph = Phase(blk.round, name, block=bid)
                    run_phase(ph, a.phase_seconds, a.settle_seconds, run_dir, ff, enc_avail, screen, sampler,
                              keep_sample=name not in seen)
                    done.append(ph)
                    ok, reason, out_now = checker.check(ph)
                    if a.dry_run:  # report only: in the menus every check would fail
                        ph.check = f"{'pass' if ok else 'FAIL: ' + reason} {checker.last}"
                        ok = True
                    elif not ok:
                        ph.valid, ph.reason = False, reason
                        break
                if not ok:
                    for p in done:
                        if p.valid:
                            p.valid, p.reason = False, f"block {bid} repeated"
                phases.extend(done)
                print(block_status(bi, len(plan), blk, attempt, ok, done[-1], out_now), flush=True)
                if ok:
                    seen.update(blk.names)
                    break
                if out_now:
                    print("  out of the Range: go back in and stand still (three beeps every 30 s until you're back)",
                          flush=True)
                if out_now and not checker.wait_for_range():
                    aborted = "waited too long for a return to the Range"
                    break
            if bi < len(plan) - 1 and not aborted:
                beep("jump", beeps)
                time.sleep(BREAK_S)
    except BaseException as e:  # Ctrl+C or a bug: still stop PresentMon and write what we have
        crashed = e
        aborted = f"{type(e).__name__}: {e}"
    finally:
        sampler.stop.set()
        if pm is not None:
            stop_presentmon(pm, pm_proc, stream)
    beep("done", beeps)

    csv_path = run_dir / "presentmon.csv"
    fr = load_presentmon(csv_path) if csv_path.exists() and csv_path.stat().st_size else None
    per_variant = compare(phases, fr, sampler)
    off_all = [s for s in (frame_stats(fr, p.measure_from, p.end) for p in phases if p.name == OFF and p.valid)
               if s] if fr else []
    note = f"ABORTED: {aborted}" if aborted else ""
    if a.dry_run:
        note = (note + "\n" if note else "") + (
            f"DRY RUN (PresentMon target {pm_target or 'every process'}): rows streamed live {stream.lines_seen if stream else 0}, "
            f"HUD reference {'taken' if checker.hud.ref is not None else 'missing'}\n"
            + "\n".join(f"  check {p.block} {p.name}: {p.check}" for p in phases))
    meta = {"date": time.strftime("%Y-%m-%d %H:%M"), "label": a.label, "screen": screen, "encoders": enc_avail,
            "phase_s": a.phase_seconds, "settle_s": a.settle_seconds, "rounds": a.rounds,
            "presentmon": pm.name if pm else None, "run_dir": str(run_dir), "note": note}
    (run_dir / "ab_result.json").write_text(json.dumps(
        {"meta": meta, "phases": [p.__dict__ for p in phases], "per_variant": per_variant, "off": off_all},
        indent=1, default=str))
    report = run_dir / "ab_result.txt"
    report.write_text(summary_text(meta, per_variant, off_all, _discarded(phases), variants), encoding="utf-8")
    print(f"Done. Paste the contents of this file back:\n  {report}")
    if crashed is not None and not isinstance(crashed, KeyboardInterrupt):
        raise crashed
    return 0


def reanalyze(run_dir: Path) -> int:
    """Re-checks an earlier run: drops phases that weren't in the Range, recomputes the table."""
    data = json.loads((run_dir / "ab_result.json").read_text())
    meta = data["meta"]
    names = {f.name for f in fields(Phase)}
    phases = [Phase(**{k: v for k, v in p.items() if k in names}) for p in data["phases"]]
    for p in phases:
        p.valid, p.reason = True, ""
    fr = load_presentmon(run_dir / "presentmon.csv")
    ff = ffm.resolve()
    screen = tuple(meta["screen"])
    settle = float(meta["settle_s"])
    hud = HudDetector(screen)

    for p in phases:
        ok, reason = window_check(fr, p.measure_from, p.end)
        p.valid, p.reason = ok, reason
    # HUD reference: the middle archived frame of the first recorder phase PresentMon calls clean.
    for p in phases:
        mkv = phase_archive(p, run_dir) if p.valid and p.name != OFF else None
        if mkv:
            frames = archive_crops(ff, mkv, hud)
            hud.set_reference(*frames[len(frames) // 2])
            break
    if hud.ref is not None:
        for p in phases:
            if p.valid and p.name != OFF:
                ok, reason = archive_check(ff, p, run_dir, hud, settle)
                p.valid, p.reason = ok, reason
    loads = {(e_name, e["round"]): e.get("load", {}) for e_name, es in data["per_variant"].items() for e in es}
    per_variant = compare(phases, fr, None, loads)
    off_all = [s for s in (frame_stats(fr, p.measure_from, p.end) for p in phases if p.name == OFF and p.valid) if s]
    meta = {**meta, "note": "RE-ANALYZED: phases outside the Range dropped (PresentMon signature/step check + HUD "
                            "archive check); off phases without a HUD record are judged by PresentMon only."}
    presets = list(dict.fromkeys(p.name for p in phases if p.name != OFF))
    out = run_dir / "ab_result_clean.txt"
    out.write_text(summary_text(meta, per_variant, off_all, _discarded(phases), presets), encoding="utf-8")
    print(f"Written: {out}")
    return 0


def match_check(a) -> int:
    """Runs the default recorder for a whole match and checks pruning, gaps and the tap rate."""
    ff = ffm.resolve()
    if not game.is_running():
        print("Start VALORANT first (menus are fine), then run this again.")
        return 2
    run_dir = paths.dev_dir() / "match_check" / time.strftime("%Y%m%d-%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)
    s = PRESETS[a.preset] if a.preset else DEFAULT
    print(f"Match check: recording with the '{a.preset or 'default'}' settings while VALORANT runs. Play normally;\n"
          "it stops by itself when VALORANT closes, or press Ctrl+C after your match. Nothing appears while it runs.",
          flush=True)
    priority.lower_this_process()
    rec = Recorder(s, root=run_dir / "buffer", log_dir=run_dir / "logs", ffmpeg=ff)
    rec.start()
    worst_lag = worst_span = worst_disk = 0.0
    protections, t_next = [], rec.now() + 120
    try:
        while game.is_running():
            time.sleep(1.0)
            r = rec.ring
            if r.segments:
                worst_lag = max(worst_lag, r.newest_end - min(x.start for x in r.segments.values()))
                worst_span = max(worst_span, r.span())
            disk = sum(f.stat().st_size for f in (run_dir / "buffer" / "video").glob("*.ts") if f.exists()) / 1e6
            worst_disk = max(worst_disk, disk)
            if rec.now() >= t_next:  # every 5 minutes, protect 10 s like a kill would
                now = rec.now()
                protections.append(rec.protect(now - 8, now + 2, run_dir / "protected" / f"p{len(protections):02d}", mode="copy"))
                t_next = now + 300
    except KeyboardInterrupt:
        pass
    elapsed = rec.now() - rec.started_at
    rec.stop()
    st = rec.status()
    clip = None
    done = [p for p in protections if p.done and p.taken]
    if done:
        p = done[-1]
        try:
            clip = export_window(p.dest, p.t0, p.t1, run_dir / "export_check.mp4", ff=ff)
        except Exception as e:  # report, don't crash
            clip = {"error": str(e)}
    lines = [
        "ValCoach Phase 2 full-match recorder check",
        f"date: {time.strftime('%Y-%m-%d %H:%M')}  minutes: {elapsed / 60:.1f}  preset: {a.preset or 'default'}",
        f"encoder: {st['encoder']}  size: {st['recorded_size']}  fps: {st['fps']}  runs: {st['runs']}  error: {st['error']}",
        f"segments pruned: {st['video']['pruned']}  ring now: {st['video']['segments']} segments / {st['video']['span_s']} s",
        f"worst ring span: {worst_span:.1f} s  worst oldest-to-newest: {worst_lag:.1f} s  (limit {s.buffer_seconds + s.segment_seconds:.0f} s)",
        f"worst ring folder size: {worst_disk:.0f} MB  disk writes: {st['mb_per_min']} MB/min (video + HUD archive)",
        f"gaps: {st['video']['gaps']}",
        f"HUD tap: {st['tap_frames']} frames = {st['tap_frames'] / max(1, elapsed):.3f} fps, dropped {st['tap_dropped']}",
        f"protections: {len(protections)} made, {len(done)} complete; export check: {clip}",
        f"run folder: {run_dir}",
    ]
    report = run_dir / "match_result.txt"
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Done. Paste the contents of this file back:\n  {report}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--label", default="run", help="e.g. uncapped or cap144 (written into the result)")
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--phase-seconds", type=float, default=30.0)
    ap.add_argument("--settle-seconds", type=float, default=7.0)
    ap.add_argument("--variants", default="", help="comma-separated preset names (default: all)")
    ap.add_argument("--no-beep", action="store_true")
    ap.add_argument("--dry-run", action="store_true",
                    help="end-to-end check outside the Range: PresentMon, calibration and checks report only, no beeps")
    ap.add_argument("--match", action="store_true", help="full-match check with the default recorder")
    ap.add_argument("--preset", default="", help="--match only: record with this preset instead of the default")
    ap.add_argument("--reanalyze", default="", help="re-check an earlier run folder and write ab_result_clean.txt")
    a = ap.parse_args(argv)
    if a.reanalyze:
        return reanalyze(Path(a.reanalyze))
    if a.match:
        return match_check(a)
    return ab(a)


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    sys.exit(main())

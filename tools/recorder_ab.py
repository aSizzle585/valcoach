"""In-game A/B for the Phase 2 recorder: which capture settings cost Valorant how much? (dev-only)

In the Range, with Valorant fullscreen and focused:
    .venv\\Scripts\\python tools\\recorder_ab.py --label uncapped
    .venv\\Scripts\\python tools\\recorder_ab.py --label cap144

What it does
- Runs the real recorder (valcoach.recorder) in each named preset for 30 s, with "off" phases
  between every two presets, for 2 rounds (the second in reverse order, to cancel drift).
  Each preset isolates one candidate cause of the S1 loss: the capture API (DDA vs WGC), capture
  alone vs encoding, the HUD tap, resolution (1440p vs 1080p downscaled on the GPU), frame rate
  and quality (CQ).
- Measures Valorant with PresentMon (Intel's ETW-based frame tracer; it reads OS events and
  never touches the game): FPS, 1% lows, present mode (independent flip vs composed), display
  latency, and GPU/CPU busy time per frame. There's no screen probe, so "off" really is off.
- Also samples ffmpeg and this script's CPU, GPU and encoder load (nvidia-smi), and the disk
  write rate of each preset.
- Prints only at the start and the end; nothing appears while it runs.
- Writes one file to paste back: %LOCALAPPDATA%\\ValCoach\\dev\\ab\\<time>\\ab_result.txt

Full-match check (the Phase 2 exit item: on-time pruning over a real match):
    .venv\\Scripts\\python tools\\recorder_ab.py --match
  Runs the default recorder while VALORANT runs (play normally), then writes match_result.txt.

Desktop plumbing check (no game, no PresentMon needed):
    .venv\\Scripts\\python tools\\recorder_ab.py --dry-run
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import statistics
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from valcoach.core import ffmpeg as ffm  # noqa: E402
from valcoach.core import game, paths, priority  # noqa: E402
from valcoach.recorder import DEFAULT, PRESETS, Recorder, encoders, export_window  # noqa: E402
from valcoach.recorder import command as rcommand  # noqa: E402

# Order of presets within a round; an "off" phase comes before every pair and at the end.
ORDER = ["dda-1440p60-cq23", "dda-capture-only", "wgc-capture-only", "dda-1440p60-cq23-nohud",
         "dda-1440p30-cq28", "wgc-1440p60-cq23", "wgc-1080p60-cq23", "wgc-1080p30-cq28"]
OFF = "off"
LEAD_IN_S = 15
PM_SESSION = "ValCoachAB"


# -- schedule ------------------------------------------------------------------------------------
def schedule(variants: list[str], rounds: int) -> list[tuple[int, str]]:
    """(round, phase) list: off, a, b, off, c, d, ..., off. Odd rounds run the presets in reverse."""
    out: list[tuple[int, str]] = []
    for r in range(rounds):
        vs = variants if r % 2 == 0 else list(reversed(variants))
        for i, v in enumerate(vs):
            if i % 2 == 0:
                out.append((r, OFF))
            out.append((r, v))
        out.append((r, OFF))
    return out


def estimate_seconds(n_phases: int, phase_s: float) -> float:
    return LEAD_IN_S + n_phases * (phase_s + 1.5)  # ~1.5 s to start/stop ffmpeg per phase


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


def _f(v: str) -> float | None:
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


def load_presentmon(csv_path: Path, freq: int | None = None) -> Frames:
    freq = freq or qpc_frequency()
    fr = Frames()
    with csv_path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            ts = row.get("CPUStartQPC") or row.get("TimeInQPC")
            between = _f(row.get("MsBetweenPresents", ""))
            if not ts or between is None:
                continue
            try:
                t = int(ts) / freq
            except ValueError:
                continue
            fr.t.append(t)
            fr.between.append(between)
            fr.until_displayed.append(_f(row.get("MsUntilDisplayed", "")))
            fr.gpu_busy.append(_f(row.get("MsGPUBusy", "")))
            fr.cpu_busy.append(_f(row.get("MsCPUBusy", "")))
            fr.mode.append(row.get("PresentMode", ""))
    return fr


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


def run_phase(ph: Phase, phase_s: float, settle_s: float, run_dir: Path, ff, enc_avail, screen,
              sampler: LoadSampler, keep_sample: bool) -> None:
    ph.start = time.perf_counter()
    ph.measure_from = ph.start + settle_s
    if ph.name == OFF:
        time.sleep(phase_s)
        ph.end = time.perf_counter()
        return
    s = PRESETS[ph.name].with_(buffer_seconds=20.0, archive_keep_seconds=20.0)  # prune as it goes
    d = run_dir / "rec" / f"r{ph.round}_{ph.name}"
    # The tap's frames go to a consumer that drops them (the live readers will take ~2 ms each).
    rec = Recorder(s, root=d, log_dir=run_dir / "logs", ffmpeg=ff, encoders_available=enc_avail, screen=screen,
                   on_hud=lambda frame: None)
    rec.start()
    sampler.ffmpeg_pid = rec._run.proc.pid if rec._run else None
    time.sleep(max(0.0, phase_s - 6.0))
    if keep_sample and s.encode:  # keep ~6 s of video per preset to compare quality afterwards
        now = rec.now()
        rec.protect(now - 1.0, now + 5.0, run_dir / "samples" / ph.name, mode="copy")
    time.sleep(min(6.0, phase_s))
    ph.end = time.perf_counter()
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


def start_presentmon(pm: Path, out_csv: Path, seconds: float, log: Path) -> subprocess.Popen:
    return subprocess.Popen(
        [str(pm), "--process_name", game.GAME_EXE, "--output_file", str(out_csv), "--qpc_time",
         "--no_console_stats", "--session_name", PM_SESSION, "--stop_existing_session",
         "--timed", str(int(seconds)), "--terminate_after_timed"],
        stdout=log.open("w"), stderr=subprocess.STDOUT, creationflags=priority.NO_WINDOW)


# -- analysis ------------------------------------------------------------------------------------
def _chg(on, off):
    if on is None or off in (None, 0):
        return None
    return round(100 * (on - off) / off, 1)


def compare(phases: list[Phase], fr: Frames | None, sampler: LoadSampler | None) -> dict:
    """Each preset phase against the mean of the off phases right before and after it."""
    stats = {}
    for i, ph in enumerate(phases):
        st = frame_stats(fr, ph.measure_from, ph.end) if fr else None
        ld = sampler.stats(ph.measure_from, ph.end) if sampler else {}
        stats[i] = (st, ld)
    per_variant: dict[str, list[dict]] = {}
    for i, ph in enumerate(phases):
        if ph.name == OFF:
            continue
        offs = [j for j in (_prev_off(phases, i), _next_off(phases, i)) if j is not None and stats[j][0]]
        on = stats[i][0]
        entry = {"round": ph.round, "on": on, "load": stats[i][1], "recorder": ph.recorder}
        if on and offs:
            base = {k: statistics.mean(stats[j][0][k] for j in offs if stats[j][0][k] is not None)
                    for k in ("fps_median", "fps_1pct_low", "display_latency_ms", "gpu_busy_ms", "cpu_busy_ms")
                    if any(stats[j][0][k] is not None for j in offs)}
            entry["off"] = {**base, "present_modes": stats[offs[0]][0]["present_modes"]}
            entry["change_pct"] = {k: _chg(on.get(k), base.get(k)) for k in base}
            entry["off_load"] = {k: statistics.mean([stats[j][1][k] for j in offs if stats[j][1].get(k) is not None] or [0])
                                 for k in ("gpu", "enc")}
        per_variant.setdefault(ph.name, []).append(entry)
    return per_variant


def _prev_off(phases, i):
    for j in range(i - 1, -1, -1):
        if phases[j].name == OFF and phases[j].round == phases[i].round:
            return j
    return None


def _next_off(phases, i):
    for j in range(i + 1, len(phases)):
        if phases[j].name == OFF and phases[j].round == phases[i].round:
            return j
    return None


def _mean(vals):
    vals = [v for v in vals if v is not None]
    return round(statistics.mean(vals), 1) if vals else None


def summary_text(meta: dict, per_variant: dict, off_all: list[dict]) -> str:
    L = ["ValCoach Phase 2 recorder A/B", f"date: {meta['date']}  label: {meta['label']}",
         f"screen: {meta['screen']}  encoders: {meta['encoders']}  phase: {meta['phase_s']}s "
         f"(first {meta['settle_s']}s not measured)  rounds: {meta['rounds']}  presentmon: {meta['presentmon']}"]
    if off_all:
        L.append("recorder OFF: fps median " + ", ".join(str(o["fps_median"]) for o in off_all)
                 + f" | present mode {off_all[0]['present_modes']} | display latency "
                 + ", ".join(str(o["display_latency_ms"]) for o in off_all) + " ms")
    L.append("")
    L.append("preset | FPS med off->on (chg%) | 1% low chg% | GPU busy ms/frame off->on | CPU busy chg% | "
             "display latency ms off->on | present mode ON | enc% gpu% ffmpegCPU% toolCPU% | MB/min video+hud | tap fps/drops")
    for name, entries in per_variant.items():
        ok = [e for e in entries if e.get("change_pct")]
        if not ok:
            L.append(f"{name} | no PresentMon data")
            continue

        def avg(path):
            vals = []
            for e in ok:
                cur = e
                for k in path:
                    cur = (cur or {}).get(k)
                vals.append(cur)
            return _mean(vals)

        rec = [e["recorder"] or {} for e in entries]
        modes = ok[0]["on"]["present_modes"]
        L.append(
            f"{name} | {avg(('off', 'fps_median'))}->{avg(('on', 'fps_median'))} ({avg(('change_pct', 'fps_median'))}%) "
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
        per_round = [e["change_pct"]["fps_median"] for e in ok]
        L.append(f"  per round FPS chg%: {per_round}  encoder: {rec[0].get('encoder')} size: {rec[0].get('size')} fps: {rec[0].get('fps')}")
    L.append("")
    L.append(f"run folder: {meta['run_dir']}")
    return "\n".join(L) + "\n"


# -- modes -----------------------------------------------------------------------------------------
def ab(a) -> int:
    ff = ffm.resolve()
    pm = find_presentmon()
    if not a.dry_run:
        if not game.is_running():
            print("VALORANT isn't running. Start the Range first, then run this again.")
            return 2
        if pm is None:
            print(f"PresentMon not found. Put PresentMon-<version>-x64.exe in "
                  f"{paths.dev_dir(create=False) / 'tools' / 'presentmon'}")
            return 2
    variants = [v.strip() for v in a.variants.split(",")] if a.variants else ORDER
    unknown = [v for v in variants if v not in PRESETS]
    if unknown:
        print(f"unknown presets: {unknown}; choose from {list(PRESETS)}")
        return 2
    plan = schedule(variants, a.rounds)
    total = estimate_seconds(len(plan), a.phase_seconds)
    run_dir = paths.dev_dir() / "ab" / time.strftime("%Y%m%d-%H%M%S")
    (run_dir / "logs").mkdir(parents=True, exist_ok=True)
    print(f"Recorder A/B ({a.label}): {len(plan)} phases of {a.phase_seconds:.0f} s, about {total / 60:.0f} minutes.\n"
          f"Switch to VALORANT now: measuring starts in {LEAD_IN_S} s. Stand still in one spot facing the same\n"
          f"view and don't touch the mouse or keyboard until it's done. Nothing appears while it runs.", flush=True)

    priority.lower_this_process()
    enc_avail = encoders.probe(ff.ffmpeg)
    screen = rcommand.probe_screen(ff.ffmpeg, DEFAULT)
    pm_proc = None
    if pm is not None:
        pm_proc = start_presentmon(pm, run_dir / "presentmon.csv", total + 60, run_dir / "presentmon.log")
    sampler = LoadSampler()
    sampler.start()
    time.sleep(LEAD_IN_S)

    phases = [Phase(r, name) for r, name in plan]
    seen = set()
    for ph in phases:
        run_phase(ph, a.phase_seconds, a.settle_seconds, run_dir, ff, enc_avail, screen, sampler,
                  keep_sample=ph.name not in seen)
        seen.add(ph.name)
    sampler.stop.set()
    if pm_proc is not None:
        pm_proc.terminate()  # flushes nothing: the CSV is written row by row
        try:
            pm_proc.wait(10)
        except subprocess.TimeoutExpired:
            pm_proc.kill()
        subprocess.run([str(pm), "--terminate_existing_session", "--session_name", PM_SESSION],
                       capture_output=True, creationflags=priority.NO_WINDOW)

    fr = load_presentmon(run_dir / "presentmon.csv") if (run_dir / "presentmon.csv").exists() else None
    per_variant = compare(phases, fr, sampler)
    off_all = [s for s in (frame_stats(fr, p.measure_from, p.end) for p in phases if p.name == OFF) if s] if fr else []
    meta = {"date": time.strftime("%Y-%m-%d %H:%M"), "label": a.label, "screen": screen, "encoders": enc_avail,
            "phase_s": a.phase_seconds, "settle_s": a.settle_seconds, "rounds": a.rounds,
            "presentmon": pm.name if pm else None, "run_dir": str(run_dir)}
    (run_dir / "ab_result.json").write_text(json.dumps(
        {"meta": meta, "phases": [p.__dict__ for p in phases], "per_variant": per_variant, "off": off_all},
        indent=1, default=str))
    report = run_dir / "ab_result.txt"
    report.write_text(summary_text(meta, per_variant, off_all), encoding="utf-8")
    print(f"Done. Paste the contents of this file back:\n  {report}")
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
    ap.add_argument("--dry-run", action="store_true", help="desktop plumbing check: no game or PresentMon needed")
    ap.add_argument("--match", action="store_true", help="full-match check with the default recorder")
    ap.add_argument("--preset", default="", help="--match only: record with this preset instead of the default")
    a = ap.parse_args(argv)
    if a.match:
        return match_check(a)
    return ab(a)


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    sys.exit(main())

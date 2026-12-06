"""Spike S1: what does the v0.2 recorder cost?

Runs the proposed capture for real: ONE ffmpeg process doing ddagrab (Desktop
Duplication) -> GPU encoder -> 2 s MPEG-TS segments in a pruned ring, plus a
4 fps raw HUD tap on stdout. Measures ffmpeg CPU, GPU / encoder load, segment
timing, HUD frame drift. Throwaway code: not imported by src/.

Desktop benchmark (no game needed):
    .venv\\Scripts\\python tools\\spikes\\s1_capture.py --seconds 90

In-game A/B (play the Range with Valorant's FPS counter on and the FPS cap off):
    .venv\\Scripts\\python tools\\spikes\\s1_capture.py --ab 4
  alternates 60 s recorder ON / 60 s OFF, 4 cycles. In both phases a tiny
  1 fps ddagrab grabs only the FPS-counter corner, so the probe costs the same
  ON and OFF and the difference is the recorder. Crops land in out/fps_probe/.

Nothing is shown on screen. Output: %LOCALAPPDATA%\\ValCoach\\spikes\\s1\\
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
from pathlib import Path

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from valcoach.media.clips import find_ffmpeg  # noqa: E402

BELOW_NORMAL = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
OUT = Path(os.environ.get("LOCALAPPDATA", ".")) / "ValCoach" / "spikes" / "s1"


def recorder_cmd(ff: str, a, seg_dir: Path) -> list[str]:
    w, h = a.size
    graph = f"[0:v]split=2[rec][hud];[hud]fps=4,hwdownload,format=bgra,format=bgr24[h]"
    cmd = [
        ff, "-hide_banner", "-loglevel", "error", "-nostdin",
        "-filter_threads", "1",
        "-f", "lavfi", "-i", f"ddagrab=output_idx={a.monitor}:framerate={a.fps}:draw_mouse=0",
        "-filter_complex", graph,
        "-map", "[rec]", "-c:v", a.encoder, "-preset", "p4", "-rc", "vbr", "-cq", str(a.cq), "-b:v", "0",
        "-g", str(a.fps), "-bf", "0",
        "-f", "segment", "-segment_time", "2", "-segment_format", "mpegts",
        "-segment_list", str(seg_dir / "list.csv"), "-segment_list_type", "csv",
        str(seg_dir / "seg_%06d.ts"),
    ]
    if a.hud:
        cmd += ["-map", "[h]", "-f", "rawvideo", "pipe:1"]
    return cmd


def probe_cmd(ff: str, a, probe_dir: Path, phase: str) -> list[str]:
    # Valorant's "Client FPS" text sits in the top-left corner.
    return [
        ff, "-hide_banner", "-loglevel", "error", "-nostdin",
        "-f", "lavfi", "-i", f"ddagrab=output_idx={a.monitor}:framerate=1:video_size=320x48:offset_x=0:offset_y=0",
        "-vf", "hwdownload,format=bgra", "-strftime", "1",
        str(probe_dir / f"{phase}_%Y%m%d-%H%M%S.png"),
    ]


class Sampler(threading.Thread):
    """Samples CPU of the given processes and GPU / encoder utilisation once a second."""

    def __init__(self):
        super().__init__(daemon=True)
        self.procs: dict[str, psutil.Process] = {}
        self.rows: list[dict] = []
        self.phase = "on"
        self.stop = threading.Event()

    def run(self):
        smi = shutil.which("nvidia-smi")
        for p in self.procs.values():
            p.cpu_percent(None)
        while not self.stop.wait(1.0):
            row = {"t": time.time(), "phase": self.phase}
            for name, p in list(self.procs.items()):
                try:
                    row[f"cpu_{name}"] = p.cpu_percent(None) / psutil.cpu_count()  # % of whole CPU
                except psutil.Error:
                    pass
            row["cpu_total"] = psutil.cpu_percent(None)
            if smi:
                q = subprocess.run(
                    [smi, "--query-gpu=utilization.gpu,utilization.encoder,encoder.stats.averageFps",
                     "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, creationflags=NO_WINDOW,
                )
                try:
                    g, e, fps = (float(x) for x in q.stdout.strip().split(","))
                    row.update(gpu=g, enc=e, enc_fps=fps)
                except ValueError:
                    pass
            self.rows.append(row)


def prune(seg_dir: Path, keep_s: float) -> int:
    """Ring pruning: delete segments that ended more than keep_s ago (by file mtime)."""
    now, n = time.time(), 0
    for f in seg_dir.glob("seg_*.ts"):
        try:
            if now - f.stat().st_mtime > keep_s:
                f.unlink()
                n += 1
        except OSError:
            pass  # still being written / already gone
    return n


def run_recorder(ff, a, seg_dir: Path, seconds: float, sampler: Sampler, frames_dir: Path | None) -> dict:
    w, h = a.size
    frame_bytes = w * h * 3
    p = subprocess.Popen(
        recorder_cmd(ff, a, seg_dir), stdout=subprocess.PIPE if a.hud else subprocess.DEVNULL,
        stderr=open(seg_dir / "ffmpeg.log", "a"), creationflags=BELOW_NORMAL | NO_WINDOW, bufsize=0,
    )
    sampler.procs["ffmpeg"] = psutil.Process(p.pid)
    hud = {"frames": 0, "first": None, "last": None}

    def read_exact(n: int) -> bytes | None:
        # An unbuffered pipe returns partial reads; a short read is not end-of-stream.
        buf = bytearray(n)
        view, got = memoryview(buf), 0
        while got < n:
            k = p.stdout.readinto(view[got:])
            if not k:
                return None
            got += k
        return bytes(buf)

    def reader():
        while True:
            buf = read_exact(frame_bytes)
            if buf is None:
                return
            now = time.time()
            hud["first"] = hud["first"] or now
            hud["last"] = now
            hud["frames"] += 1
            if frames_dir and hud["frames"] % 40 == 1:  # keep one native frame every 10 s
                import numpy as np
                import cv2

                cv2.imwrite(str(frames_dir / f"hud_{hud['frames']:05d}.png"),
                            np.frombuffer(buf, np.uint8).reshape(h, w, 3))

    t = threading.Thread(target=reader, daemon=True)
    if a.hud:
        t.start()
    start, pruned = time.time(), 0
    while time.time() - start < seconds and p.poll() is None:
        time.sleep(1)
        pruned += prune(seg_dir, a.ring_seconds)
    alive = p.poll() is None
    p.terminate()
    try:
        p.wait(10)
    except subprocess.TimeoutExpired:
        p.kill()
    sampler.procs.pop("ffmpeg", None)
    span = (hud["last"] - hud["first"]) if hud["frames"] > 1 else 0
    return {
        "ran_full_time": alive, "pruned_segments": pruned,
        "hud_frames": hud["frames"], "hud_fps": (hud["frames"] - 1) / span if span else None,
        # Frame index says t = n/4 s; how far is that from the wall clock at the end?
        "hud_drift_s": (span - (hud["frames"] - 1) / 4) if span else None,
    }


def segment_stats(seg_dir: Path) -> dict:
    lst = seg_dir / "list.csv"
    if not lst.exists():
        return {}
    rows = list(csv.reader(lst.open()))
    durs = [float(r[2]) - float(r[1]) for r in rows if len(r) >= 3]
    sizes = [f.stat().st_size for f in seg_dir.glob("seg_*.ts")]
    return {
        "segments_written": len(durs),
        "seg_dur_s": [round(min(durs), 3), round(statistics.median(durs), 3), round(max(durs), 3)] if durs else None,
        "mb_per_min": round(statistics.median(sizes) / 1e6 * 30, 1) if sizes else None,
    }


def summarise(rows: list[dict], phase: str) -> dict:
    sel = [r for r in rows if r["phase"] == phase]

    def med(k):
        v = [r[k] for r in sel if k in r]
        return round(statistics.median(v), 1) if v else None

    def p95(k):
        v = sorted(r[k] for r in sel if k in r)
        return round(v[int(0.95 * (len(v) - 1))], 1) if v else None

    return {k: {"median": med(k), "p95": p95(k)} for k in ("cpu_ffmpeg", "cpu_total", "gpu", "enc", "enc_fps")}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=90)
    ap.add_argument("--ab", type=int, default=0, help="in-game A/B: N cycles of 60 s on / 60 s off")
    ap.add_argument("--monitor", type=int, default=0)
    ap.add_argument("--size", type=lambda s: tuple(map(int, s.split("x"))), default=(2560, 1440))
    ap.add_argument("--fps", type=int, default=60)
    ap.add_argument("--cq", type=int, default=23)
    ap.add_argument("--encoder", default="h264_nvenc")
    ap.add_argument("--ring-seconds", type=float, default=240)
    ap.add_argument("--no-hud", dest="hud", action="store_false")
    a = ap.parse_args()

    total_s = a.ab * 120 if a.ab else a.seconds
    print(f"S1 recorder spike: runs for about {total_s / 60:.0f} min "
          f"({'%d cycles of 60 s recorder ON + 60 s OFF' % a.ab if a.ab else 'recorder ON throughout'}). "
          "Nothing is shown while it runs; results are written to one file at the end.", flush=True)
    ff, _ = find_ffmpeg()
    run_dir = OUT / time.strftime("%Y%m%d-%H%M%S")
    seg_dir, frames_dir, probe_dir = run_dir / "buffer", run_dir / "hud_frames", run_dir / "fps_probe"
    for d in (seg_dir, frames_dir, probe_dir):
        d.mkdir(parents=True, exist_ok=True)

    psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 10)
    sampler = Sampler()
    sampler.start()
    result: dict = {"args": {k: v for k, v in vars(a).items()}, "run_dir": str(run_dir)}

    if a.ab:
        cycles = []
        for i in range(a.ab):
            for phase in ("on", "off"):
                sampler.phase = phase
                probe = subprocess.Popen(probe_cmd(ff, a, probe_dir, phase), stderr=subprocess.DEVNULL,
                                         creationflags=BELOW_NORMAL | NO_WINDOW)
                if phase == "on":
                    cycles.append(run_recorder(ff, a, seg_dir, 60, sampler, frames_dir if i == 0 else None))
                else:
                    time.sleep(60)
                probe.terminate()
                probe.wait(10)
        result["recorder"] = cycles
    else:
        result["recorder"] = run_recorder(ff, a, seg_dir, a.seconds, sampler, frames_dir)

    sampler.stop.set()
    sampler.join(3)
    result["segments"] = segment_stats(seg_dir)
    result["load_on"] = summarise(sampler.rows, "on")
    if a.ab:
        result["load_off"] = summarise(sampler.rows, "off")
    if a.ab:
        result["fps"] = read_fps(probe_dir)
    (run_dir / "result.json").write_text(json.dumps(result, indent=1))
    (run_dir / "samples.json").write_text(json.dumps(sampler.rows))
    report = run_dir / "s1_result.txt"
    report.write_text(summary_text(result), encoding="utf-8")
    print(f"Done. Paste the contents of this file back:\n  {report}")
    return 0


def read_fps(probe_dir: Path) -> dict:
    """Valorant's own 'Client FPS' counter, read with Windows OCR from the 1 fps corner grabs."""
    import re

    import cv2

    big = probe_dir / "ocr"
    big.mkdir(exist_ok=True)
    for f in probe_dir.glob("*.png"):
        im = cv2.imread(str(f))
        if im is not None:
            cv2.imwrite(str(big / f.name), cv2.resize(im, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC))
    ps = Path(__file__).with_name("winocr.ps1")
    out = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps), "-Dir", str(big)],
                         capture_output=True, text=True, creationflags=NO_WINDOW).stdout
    vals: dict[str, list[int]] = {"on": [], "off": []}
    unread = 0
    for line in out.splitlines():
        name, _, text = line.partition("\t")
        m = re.search(r"(\d{2,4})\s*$", text.replace("O", "0"))
        phase = name.split("_")[0]
        if m and phase in vals:
            vals[phase].append(int(m.group(1)))
        else:
            unread += 1

    def stats(v):
        if not v:
            return None
        s = sorted(v)
        return {"n": len(s), "median": statistics.median(s), "mean": round(statistics.mean(s), 1),
                "p5": s[int(0.05 * (len(s) - 1))], "min": s[0]}

    on, off = stats(vals["on"]), stats(vals["off"])
    res = {"on": on, "off": off, "unreadable_samples": unread}
    if on and off:
        res["median_change_pct"] = round(100 * (on["median"] - off["median"]) / off["median"], 1)
        res["mean_change_pct"] = round(100 * (on["mean"] - off["mean"]) / off["mean"], 1)
    return res


def summary_text(r: dict) -> str:
    rec = r["recorder"] if isinstance(r["recorder"], list) else [r["recorder"]]
    lines = [
        "ValCoach S1 recorder spike result",
        f"date: {time.strftime('%Y-%m-%d %H:%M')}",
        f"args: {json.dumps(r['args'])}",
        f"recorder ran full time: {all(x['ran_full_time'] for x in rec)}",
        f"HUD tap fps: {[round(x['hud_fps'], 4) if x['hud_fps'] else None for x in rec]}",
        f"HUD tap drift s: {[round(x['hud_drift_s'], 3) if x['hud_drift_s'] is not None else None for x in rec]}",
        f"native HUD frames saved: {sum(1 for _ in Path(r['run_dir'], 'hud_frames').glob('*.png'))}",
        f"segments: {json.dumps(r.get('segments'))}",
        f"load with recorder ON: {json.dumps(r.get('load_on'))}",
    ]
    if "load_off" in r:
        lines.append(f"load with recorder OFF: {json.dumps(r['load_off'])}")
    if "fps" in r:
        lines.append(f"Valorant client FPS (OCR of the counter): {json.dumps(r['fps'])}")
    lines.append(f"run folder: {r['run_dir']}")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    sys.exit(main())

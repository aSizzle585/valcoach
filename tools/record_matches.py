"""Records your next real matches as test data: native-resolution HUD crops plus video.

ONE command, leave it running while you play your 2-3 matches, then press Ctrl+C:
    .venv\\Scripts\\python tools\\record_matches.py

What it does
- Waits until VALORANT is running (process-name check only; nothing touches the game).
- One ffmpeg process (bundled-style: ddagrab -> NVENC, below-normal priority) writes:
    video_NNN.mkv      full screen, native resolution, 30 fps, HEVC (5-minute files)
    hud_NNN.mkv        4 fps native-resolution HUD crops (top bar, kill feed + death recap,
                       minimap + buy panel, bottom bar), one video stream each, near-lossless
    samples/*.png      every 10 s, lossless PNGs of the top bar and kill feed, to check that
                       the near-lossless crops read the same as raw pixels
    session.json       start time, screen size, crop boxes
- Stops recording when VALORANT closes (and starts again if you relaunch), on Ctrl+C,
  after --max-hours, or when free disk space falls under --min-free-gb.
- Prints only at start and at the end: nothing appears while you play.
- After you press Ctrl+C (after your last match), it downloads Riot's match data for the
  matches you played (v0.1's dev-only code, your own matches, ~3 requests each) into the
  session folder, so they can be turned into anonymized answer keys. This is ON BY DEFAULT: it is a
  dev-only answer key for your own matches, and the shipped app never calls Riot.
  --no-match-data skips it; --fetch-only <session folder> does it later.

Everything goes to %LOCALAPPDATA%\\ValCoach\\testdata\\<YYYYMMDD-HHMMSS>\\ (outside the repo).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from valcoach.media.clips import find_ffmpeg  # noqa: E402

GAME_EXE = "VALORANT-Win64-Shipping.exe"
OUT = Path(os.environ.get("LOCALAPPDATA", ".")) / "ValCoach" / "testdata"
BELOW_NORMAL = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

# Crop boxes as fractions of the (16:9) screen: x0, y0, x1, y1.
REGIONS = {
    "top": (390 / 1920, 0.0, 1530 / 1920, 110 / 1080),        # timer, scores, portraits
    "killfeed": (1380 / 1920, 80 / 1080, 1.0, 700 / 1080),    # kill feed, death recap, combat report
    "minimap": (0.0, 0.0, 480 / 1920, 720 / 1080),            # minimap, region name, buy-menu team panel
    "bottom": (0.0, 940 / 1080, 1.0, 1.0),                    # chat, health, abilities, credits
}
SAMPLED = ("top", "killfeed")  # also saved losslessly every 10 s
EST_GB_PER_HOUR = (5, 9)       # video ~4-7 GB/h + HUD crops ~1 GB/h + samples ~0.4 GB/h (game content varies)


def game_running() -> bool:
    out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {GAME_EXE}", "/FO", "CSV", "/NH"],
                         capture_output=True, text=True, creationflags=NO_WINDOW).stdout
    return GAME_EXE.lower() in out.lower()


def screen_size(ff: str, monitor: int) -> tuple[int, int]:
    p = subprocess.run([ff, "-hide_banner", "-f", "lavfi", "-i", f"ddagrab=output_idx={monitor}",
                        "-frames:v", "1", "-f", "null", "-"], capture_output=True, text=True, creationflags=NO_WINDOW)
    m = re.search(r"(\d{3,5})x(\d{3,5})", p.stderr.split("Stream #0:0", 1)[-1])
    if not m:
        raise SystemExit("Could not read the screen size from ddagrab:\n" + p.stderr[-600:])
    return int(m.group(1)), int(m.group(2))


def even_box(box, w, h):
    x0, y0, x1, y1 = box
    X0, Y0 = int(x0 * w) // 2 * 2, int(y0 * h) // 2 * 2
    X1, Y1 = int(x1 * w) // 2 * 2, int(y1 * h) // 2 * 2
    return X1 - X0, Y1 - Y0, X0, Y0


def ffmpeg_cmd(ff: str, monitor: int, w: int, h: int, d: Path, idx: int) -> list[str]:
    n = len(REGIONS)
    parts = [f"[0:v]split=2[vid][hud0]", f"[hud0]fps=4,hwdownload,format=bgra,format=bgr0,split={n + 1}"
             + "".join(f"[h{k}]" for k in range(n)) + "[smp]"]
    for k, (name, box) in enumerate(REGIONS.items()):
        cw, ch, cx, cy = even_box(box, w, h)
        parts.append(f"[h{k}]crop={cw}:{ch}:{cx}:{cy}[c{k}]")
    parts.append(f"[smp]fps=1/10,split={len(SAMPLED)}" + "".join(f"[s{k}]" for k in range(len(SAMPLED))))
    for k, name in enumerate(SAMPLED):
        cw, ch, cx, cy = even_box(REGIONS[name], w, h)
        parts.append(f"[s{k}]crop={cw}:{ch}:{cx}:{cy}[p{k}]")
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-filter_threads", "1",
           "-f", "lavfi", "-i", f"ddagrab=output_idx={monitor}:framerate=30:draw_mouse=0",
           "-filter_complex", ";".join(parts),
           "-map", "[vid]", "-c:v", "hevc_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "26", "-b:v", "0", "-g", "30",
           "-f", "segment", "-segment_time", "300", "-reset_timestamps", "1", str(d / f"video_{idx:02d}_%03d.mkv")]
    for k, name in enumerate(REGIONS):
        cmd += ["-map", f"[c{k}]", f"-c:v:{k}", "hevc_nvenc", f"-preset:v:{k}", "p5", f"-rc:v:{k}", "constqp",
                f"-qp:v:{k}", "12", f"-g:v:{k}", "4", f"-metadata:s:v:{k}", f"title={name}"]
    cmd += ["-f", "segment", "-segment_time", "300", "-reset_timestamps", "1", str(d / f"hud_{idx:02d}_%03d.mkv")]
    for k, name in enumerate(SAMPLED):
        cmd += ["-map", f"[p{k}]", "-c:v", "png", "-f", "image2", "-strftime", "1",
                str(d / "samples" / f"{name}_%Y%m%d-%H%M%S.png")]
    return cmd


def disk_free_gb(path: Path) -> float:
    return shutil.disk_usage(path).free / 1e9


def folder_gb(d: Path) -> float:
    return sum(f.stat().st_size for f in d.rglob("*") if f.is_file()) / 1e9


def fetch_match_data(d: Path, start_ms: int, end_ms: int) -> str:
    """Dev-only: v0.1's Riot Client code downloads your own matches played in this window."""
    try:
        from valcoach.config import load_config
        from valcoach.sources import RiotClientSource

        src = RiotClientSource(load_config())
    except Exception as e:  # Riot Client closed, v0.1 code removed, ...
        return f"match data not downloaded ({type(e).__name__}: {e}); rerun with --fetch-only \"{d}\" while the Riot Client is open"
    got = []
    try:
        for h in src.recent_matches(10):
            st = h.get("GameStartTime", 0)
            if start_ms - 10 * 60_000 <= st <= end_ms:
                mdir = d / "riot" / h["MatchID"][:8]
                mdir.mkdir(parents=True, exist_ok=True)
                (mdir / "match.json").write_text(json.dumps(src.match_details(h["MatchID"])), encoding="utf-8")
                (mdir / "meta.json").write_text(json.dumps({"puuid": src.my_puuid()}), encoding="utf-8")
                got.append(h.get("QueueID", "?"))
    finally:
        src.close()
    return f"downloaded match data for {len(got)} match(es): {', '.join(got) or 'none in this window'}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--monitor", type=int, default=0)
    ap.add_argument("--max-hours", type=float, default=4.0)
    ap.add_argument("--min-free-gb", type=float, default=20.0)
    ap.add_argument("--no-match-data", action="store_true",
                    help="skip the dev-only answer-key download (it is on by default)")
    ap.add_argument("--fetch-only", type=Path, help="only download match data for an existing session folder")
    ap.add_argument("--test-seconds", type=float, help="(dev) record this long without waiting for VALORANT")
    a = ap.parse_args()

    if a.fetch_only:
        s = json.loads((a.fetch_only / "session.json").read_text())
        print(fetch_match_data(a.fetch_only, s["started_epoch_ms"], s.get("ended_epoch_ms") or int(time.time() * 1000)))
        return 0

    ff, _ = find_ffmpeg()
    w, h = screen_size(ff, a.monitor)
    d = OUT / time.strftime("%Y%m%d-%H%M%S")
    (d / "samples").mkdir(parents=True, exist_ok=True)
    free = disk_free_gb(d)
    print(f"Recording test matches to {d}\n"
          f"Screen {w}x{h} (monitor {a.monitor}). Expect about {EST_GB_PER_HOUR[0]}-{EST_GB_PER_HOUR[1]} GB per hour "
          f"of play; {free:.0f} GB free now, stops below {a.min_free_gb:.0f} GB.\n"
          f"Leave this window open, play your matches, then press Ctrl+C. Nothing will be shown while you play.",
          flush=True)
    session = {"started_epoch_ms": int(time.time() * 1000), "screen": [w, h], "monitor": a.monitor, "hud_fps": 4,
               "video_fps": 30, "regions": REGIONS, "crop_px": {k: even_box(b, w, h) for k, b in REGIONS.items()},
               "recordings": []}
    log = open(d / "recorder.log", "a", encoding="utf-8")
    proc, idx, deadline, reason = None, 0, time.time() + a.max_hours * 3600, "Ctrl+C"
    if a.test_seconds:
        deadline = time.time() + a.test_seconds

    def stop():
        nonlocal proc
        if proc and proc.poll() is None:
            try:
                proc.stdin.write(b"q")
                proc.stdin.flush()
                proc.wait(20)
            except Exception:
                proc.kill()
        if proc:
            session["recordings"][-1]["ended_epoch_ms"] = int(time.time() * 1000)
        proc = None

    try:
        while time.time() < deadline:
            running = bool(a.test_seconds) or game_running()
            if running and proc is None:
                idx += 1
                session["recordings"].append({"index": idx, "started_epoch_ms": int(time.time() * 1000)})
                proc = subprocess.Popen(ffmpeg_cmd(ff, a.monitor, w, h, d, idx), stdin=subprocess.PIPE,
                                        stdout=subprocess.DEVNULL, stderr=log,
                                        creationflags=BELOW_NORMAL | NO_WINDOW | NEW_GROUP)
            elif not running and proc is not None:
                stop()
            if proc is not None and proc.poll() is not None:
                reason = f"ffmpeg exited with code {proc.returncode} (see recorder.log)"
                proc = None
                break
            if disk_free_gb(d) < a.min_free_gb:
                reason = "low disk space"
                break
            (d / "session.json").write_text(json.dumps(session, indent=1))
            time.sleep(5)
        else:
            reason = "time limit"
    except KeyboardInterrupt:
        pass
    stop()
    session["ended_epoch_ms"] = int(time.time() * 1000)
    (d / "session.json").write_text(json.dumps(session, indent=1))
    msg = "" if a.no_match_data or a.test_seconds else fetch_match_data(d, session["started_epoch_ms"], session["ended_epoch_ms"])
    print(f"Stopped ({reason}). Used {folder_gb(d):.1f} GB in {d}\n{msg}".rstrip())
    return 0


if __name__ == "__main__":
    sys.exit(main())

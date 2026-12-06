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
  It prints each step, gives every request a timeout and a few retries, and says up front how
  long it can take. --no-match-data skips it; --fetch-only <session folder> does it later;
  --fetch-missing does it for every session that has no match data yet.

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


FETCH_TIMEOUT_S = 20.0        # one HTTP request
FETCH_ATTEMPTS = 3            # per request
FETCH_BACKOFF_S = (5, 15)     # waits between attempts
RATE_LIMIT_MAX_WAIT_S = 60    # Riot's Retry-After, capped
LIST_RETRIES = 2              # Riot can take a few minutes to list a match that just ended
LIST_WAIT_S = 60


def fetch_worst_case_s(n_matches: int = 3) -> int:
    per_request = FETCH_ATTEMPTS * FETCH_TIMEOUT_S + sum(FETCH_BACKOFF_S)
    return int(10 + (1 + LIST_RETRIES) * per_request + LIST_RETRIES * LIST_WAIT_S + n_matches * per_request)


def _request(what: str, call, say) -> object:
    """One Riot request with a timeout, a few retries and a line for every wait."""
    import httpx

    for attempt in range(1, FETCH_ATTEMPTS + 1):
        say(f"  {what} (attempt {attempt}/{FETCH_ATTEMPTS}, up to {FETCH_TIMEOUT_S:.0f} s)...")
        try:
            return call()
        except httpx.HTTPStatusError as e:
            code = e.response.status_code
            if code == 429:
                wait = min(float(e.response.headers.get("Retry-After") or 10 * attempt), RATE_LIMIT_MAX_WAIT_S)
                why = f"Riot says too many requests; waiting {wait:.0f} s"
            elif code in (400, 401, 403):
                raise RuntimeError(f"Riot refused the request (HTTP {code}): sign in to the Riot Client and retry") from e
            else:
                wait, why = FETCH_BACKOFF_S[min(attempt, len(FETCH_BACKOFF_S)) - 1], f"HTTP {code}"
        except httpx.TimeoutException:
            wait, why = FETCH_BACKOFF_S[min(attempt, len(FETCH_BACKOFF_S)) - 1], f"no answer in {FETCH_TIMEOUT_S:.0f} s"
        except httpx.TransportError as e:
            wait, why = FETCH_BACKOFF_S[min(attempt, len(FETCH_BACKOFF_S)) - 1], f"connection failed ({type(e).__name__})"
        if attempt == FETCH_ATTEMPTS:
            raise RuntimeError(f"{what}: gave up after {FETCH_ATTEMPTS} attempts ({why})")
        say(f"    {why}; retrying in {wait:.0f} s")
        time.sleep(wait)
    raise RuntimeError("unreachable")


def fetch_match_data(d: Path, start_ms: int, end_ms: int, say=print) -> str:
    """Dev-only: v0.1's Riot Client code downloads your own matches played in this window.

    Prints every step; each request has a timeout and a few retries, so it always finishes."""
    say(f"Downloading Riot's match data for this session (dev-only answer key). Usually 10-30 s; "
        f"at most about {fetch_worst_case_s() / 60:.0f} minutes if Riot is slow, then it gives up.\n"
        "  Connecting to the Riot Client on this PC...")
    try:
        from valcoach.config import load_config
        from valcoach.sources import RiotClientSource

        src = RiotClientSource(load_config())
    except Exception as e:  # Riot Client closed, signed out, v0.1 code removed, ...
        return (f"Match data not downloaded ({type(e).__name__}: {e}). Open the Riot Client, then run:\n"
                f"  .venv\\Scripts\\python tools\\record_matches.py --fetch-only \"{d}\"")
    import httpx

    src.remote._http.timeout = httpx.Timeout(FETCH_TIMEOUT_S)
    say(f"  Connected (region {src.remote._http.base_url.host.split('.')[1]}).")
    got = []
    try:
        for tries in range(LIST_RETRIES + 1):
            hist = _request("Listing your recent matches",
                            lambda: src.remote._get(f"/match-history/v1/history/{src.my_puuid()}",
                                                    {"startIndex": 0, "endIndex": 10}, retries=0).get("History", []),
                            say)
            mine = [h for h in hist if start_ms - 10 * 60_000 <= h.get("GameStartTime", 0) <= end_ms]
            if mine or tries == LIST_RETRIES:
                break
            say(f"    none in this session's time window yet (Riot can take a few minutes to list a finished "
                f"match); checking again in {LIST_WAIT_S} s")
            time.sleep(LIST_WAIT_S)
        say(f"  {len(mine)} match(es) in this session's time window.")
        for k, h in enumerate(mine, 1):
            mid = h["MatchID"]
            mdir = d / "riot" / mid[:8]
            if (mdir / "match.json").exists():
                say(f"  Match {k} of {len(mine)} ({mid[:8]}): already downloaded")
                got.append(h.get("QueueID", "?"))
                continue
            data = _request(f"Match {k} of {len(mine)} ({mid[:8]}): downloading",
                            lambda: src.remote._get(f"/match-details/v1/matches/{mid}", retries=0), say)
            mdir.mkdir(parents=True, exist_ok=True)
            (mdir / "match.json").write_text(json.dumps(data), encoding="utf-8")
            (mdir / "meta.json").write_text(json.dumps({"puuid": src.my_puuid()}), encoding="utf-8")
            got.append(h.get("QueueID", "?"))
    except RuntimeError as e:
        return f"Match data incomplete: {e}. Rerun later with --fetch-only \"{d}\""
    except KeyboardInterrupt:
        return f"Match data download stopped. Rerun later with --fetch-only \"{d}\" (or --fetch-missing)"
    finally:
        src.close()
    return f"Downloaded match data for {len(got)} match(es): {', '.join(got) or 'none in this window'}"


def sessions_missing_match_data(root: Path = OUT) -> list[Path]:
    return sorted(p for p in root.glob("*") if (p / "session.json").exists()
                  and not any((p / "riot").glob("*/match.json"))) if root.exists() else []


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--monitor", type=int, default=0)
    ap.add_argument("--max-hours", type=float, default=4.0)
    ap.add_argument("--min-free-gb", type=float, default=20.0)
    ap.add_argument("--no-match-data", action="store_true",
                    help="skip the dev-only answer-key download (it is on by default)")
    ap.add_argument("--fetch-only", type=Path, help="only download match data for an existing session folder")
    ap.add_argument("--fetch-missing", action="store_true",
                    help="only download match data for every session in testdata that has none yet")
    ap.add_argument("--test-seconds", type=float, help="(dev) record this long without waiting for VALORANT")
    a = ap.parse_args()

    if a.fetch_only or a.fetch_missing:
        folders = [a.fetch_only] if a.fetch_only else sessions_missing_match_data()
        if not folders:
            print(f"Every session in {OUT} already has its match data.")
        for f in folders:
            s = json.loads((f / "session.json").read_text())
            print(f"== {f.name}", flush=True)
            print(fetch_match_data(f, s["started_epoch_ms"], s.get("ended_epoch_ms") or int(time.time() * 1000),
                                   say=lambda m: print(m, flush=True)))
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
    print(f"Stopped ({reason}). Used {folder_gb(d):.1f} GB in {d}", flush=True)
    if not (a.no_match_data or a.test_seconds):
        print(fetch_match_data(d, session["started_epoch_ms"], session["ended_epoch_ms"],
                               say=lambda m: print(m, flush=True)))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Minimap accuracy and timing harness (dev-only).

    .venv\\Scripts\\python tools\\minimap_accuracy.py v01 [--full]        # the v0.1 development match
    .venv\\Scripts\\python tools\\minimap_accuracy.py heldout [--full]    # every held-out session (testdata)
    .venv\\Scripts\\python tools\\minimap_accuracy.py timing40 <session>  # ~40-minute recording: post-match time

Runs the real post-match pipeline (`events.analyze`) on a session folder, then scores the minimap
against each answer key that lines up with the recording (one time offset per match, fitted from
the detected round starts exactly as in hud_accuracy.py):
- your position (metres) and facing (degrees) at every kill moment where you're alive and a
  minimap frame was tracked (windows by default; `--full` tracks every alive live-round frame),
- ally placement: share of ally positions with a detected ally icon within 5 m (S3's metric), and
  the stricter one-to-one version,
- enemy icons: share of detected enemy icons within 5 m of a living enemy (precision),
- coverage: how many of the kill moments fall inside the tracked windows.

`timing40` concatenates a held-out session's files until the recording is about 40 minutes long
and reports the post-match time (HUD + minimap, windows). Only timing: nothing is scored.

The v0.1 session is made once with tools/video_to_hud.py. Held-out sessions are scored as they
are: nothing here feeds templates or thresholds back into src/.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

import hud_accuracy as HA  # noqa: E402

LOCAL = Path(os.environ.get("LOCALAPPDATA", ".")) / "ValCoach"
V01_SESSION = LOCAL / "dev" / "v01_session"
V01_EPOCH_MS = 1796508345413
WITHIN_M = 5.0


def moments(key: Path) -> tuple[dict, list[dict]]:
    """Kill moments (game seconds) with every player's location and team."""
    raw = json.loads(key.read_text(encoding="utf-8"))
    me = raw["_me"]
    team = {p["subject"]: p["teamId"] for p in raw["players"]}
    out = []
    for r in raw["roundResults"]:
        for ps in r["playerStats"]:
            for k in ps["kills"]:
                locs = {pl["subject"]: pl for pl in k.get("playerLocations", [])}
                out.append({"t": k["gameTime"] / 1000, "round": r["roundNum"] + 1, "victim": k["victim"],
                            "me": locs.get(me), "allies": [{**v, "subject": s} for s, v in locs.items() if s != me and team[s] == team[me]],
                            "enemies": [v for s, v in locs.items() if team[s] != team[me]]})
    return raw, out


def _stat(x: list[float]) -> dict:
    if not x:
        return {"n": 0}
    x = sorted(x)
    pct = lambda q: x[min(len(x) - 1, int(round(q * (len(x) - 1))))]  # noqa: E731
    return {"n": len(x), "median": round(statistics.median(x), 2), "p75": round(pct(0.75), 2), "p90": round(pct(0.9), 2)}


def view_radius_img(mm: dict) -> float:
    """The minimap's visible radius in map-image px (ring radius / zoom)."""
    s = mm["setups"][0]
    return s["geometry"]["radius"] / s["map"]["k"]


def score_match(events, mm: dict, key: Path, lo: float, hi: float) -> dict:
    from valcoach.gamedata import maps as gm

    truth = HA.load_truth(key)
    starts = [e.t for e in events.of("round_start")]
    off = HA.fit_offset(starts, [r.start for r in truth.rounds], lo, hi)
    if off is None:
        return {"error": "no round starts line up"}
    tr = truth.shifted(off)
    lined = sum(any(abs(s - r.start) <= 1.0 for s in starts) for r in tr.rounds)
    if lined < HA.MIN_ALIGNED * len(tr.rounds):
        return {"error": "not in this recording"}
    raw, ms = moments(key)
    info = gm.find(gm.load_maps(offline=True), raw["matchInfo"]["mapId"])
    frames = sorted(mm["frames"], key=lambda f: f["t"])
    ts = [f["t"] for f in frames]
    import bisect

    def frame_at(t: float):
        """The minimap reading at time t: your position and facing interpolated between the two
        frames around t (when both are tracked, 1 frame apart); icons from the nearest frame."""
        j = bisect.bisect_left(ts, t)
        c = [frames[i] for i in (j - 1, j) if 0 <= i < len(frames)]
        f = min(c, key=lambda f: abs(f["t"] - t), default=None)
        if f is None or abs(f["t"] - t) > 0.13:
            return None
        if 0 < j < len(frames):
            a, b = frames[j - 1], frames[j]
            if "me" in a and "me" in b and 0 < b["t"] - a["t"] <= 0.3:
                w = (t - a["t"]) / (b["t"] - a["t"])
                me = dict(f["me"])
                me["img"] = [a["me"]["img"][k] * (1 - w) + b["me"]["img"][k] * w for k in (0, 1)]
                if "facing_img" in a["me"] and "facing_img" in b["me"]:
                    d = (b["me"]["facing_img"] - a["me"]["facing_img"] + math.pi) % (2 * math.pi) - math.pi
                    me["facing_img"] = a["me"]["facing_img"] + w * d
                f = {**f, "me": me, "score": min(a["score"], b["score"])}
        return f

    pos, face, rows = [], [], []
    a_total = a_any = a_one = 0
    a_err: list[float] = []
    a_why: dict[str, int] = {}
    e_det = e_ok = 0
    alive_me = covered = 0
    for m in ms:
        if m["me"] is None:
            continue
        alive_me += 1
        t = m["t"] + off
        f = frame_at(t)
        if f is None or "me" not in f:
            continue
        covered += 1
        tu = info.world_to_img(m["me"]["location"]["x"], m["me"]["location"]["y"])
        e = math.dist(f["me"]["img"], tu) / info.px_per_m
        pos.append(e)
        row = {"t": round(t, 2), "round": m["round"], "pos_err_m": round(e, 2), "score": f["score"], "kind": f["kind"]}
        if "facing_img" in f["me"]:
            d = math.degrees((f["me"]["facing_img"] - info.facing_to_img(m["me"]["viewRadians"]) + math.pi)
                             % (2 * math.pi) - math.pi)
            face.append(abs(d))
            row["facing_err_deg"] = round(d, 1)
        rows.append(row)
        det = [d["img"] for d in f.get("ally", [])]
        tru = [info.world_to_img(a["location"]["x"], a["location"]["y"]) for a in m["allies"]]
        a_total += len(tru)
        for a, g in zip(m["allies"], tru, strict=True):
            hit = bool(det) and min(math.dist(g, d) for d in det) / info.px_per_m <= WITHIN_M
            a_any += hit
            # Why a miss: out of the minimap's view, under your icon, the kill's victim, or other.
            view_r = view_radius_img(mm) if mm.get("setups") else None
            d_me = math.dist(g, tu) / info.px_per_m
            why = ("hit" if hit else "victim" if a.get("subject") == m["victim"] else
                   "out_of_view" if view_r and math.dist(g, f["p"]) > view_r else
                   "under_you" if d_me < 2.5 else "other")
            a_why[why] = a_why.get(why, 0) + 1
        pairs = sorted((math.dist(g, d) / info.px_per_m, i, j) for i, g in enumerate(tru) for j, d in enumerate(det))
        ug, ud = set(), set()
        for dist, i, j in pairs:
            if dist > WITHIN_M:
                break
            if i in ug or j in ud:
                continue
            ug.add(i)
            ud.add(j)
            a_one += 1
            a_err.append(dist)
        en = [info.world_to_img(a["location"]["x"], a["location"]["y"]) for a in m["enemies"]]
        for d in f.get("enemy", []):
            e_det += 1
            e_ok += bool(en) and min(math.dist(d["img"], g) for g in en) / info.px_per_m <= WITHIN_M
    r = lambda a, b: round(a / b, 3) if b else None  # noqa: E731
    return {"map": info.name, "offset_s": round(off, 3), "kill_moments_alive": alive_me, "covered": covered,
            "coverage": r(covered, alive_me),
            "position_m": _stat(pos), "position_within_2m": r(sum(x <= 2 for x in pos), len(pos)),
            "position_within_5m": r(sum(x <= 5 for x in pos), len(pos)),
            "facing_deg": _stat(face), "facing_within_20deg": r(sum(x <= 20 for x in face), len(face)),
            "allies": {"positions": a_total, "any_icon_within_5m": r(a_any, a_total),
                       "one_to_one_within_5m": r(a_one, a_total), "median_err_m": _stat(a_err).get("median"),
                       "outcomes": a_why,
                       "in_view_within_5m": r(a_why.get("hit", 0), a_total - a_why.get("out_of_view", 0))},
            "enemies": {"icons": e_det, "within_5m_of_an_enemy": r(e_ok, e_det)},
            "per_kill": rows}


def run(folder: Path, keys: list[Path], full: bool, workers: int | None, out: Path) -> dict:
    from valcoach.events.analyze import analyze
    from valcoach.hud.sources import session_recordings

    res = {"session": folder.name, "full": full, "matches": [], "recordings": []}
    cache: dict = {}
    for n, rec in enumerate(session_recordings(folder)):
        a = analyze(rec, pause=None, full_minimap=full, workers=workers, cache=cache,
                    log=lambda s: print("  " + s, flush=True))
        res["recordings"].append({"index": n, "timing": a.timing, "setups": a.minimap["setups"] if a.minimap else None,
                                  "rotating": a.minimap.get("rotating") if a.minimap else None})
        for key in keys:
            sc = score_match(a.events, a.minimap or {"frames": []}, key, -HA.SESSION_MAX_S, HA.SESSION_MAX_S)
            if "error" in sc:
                continue
            sc.update({"key": key.name, "recording": n})
            res["matches"].append(sc)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"minimap_accuracy{'_full' if full else ''}.json").write_text(json.dumps(res, indent=1, default=str),
                                                                       encoding="utf-8")
    return res


def timing40(folder: Path, workers: int | None, target_min: float = 40.0) -> dict:
    """Post-match time for a ~40-minute recording built from one session's files (timing only)."""
    from valcoach.events.analyze import analyze
    from valcoach.hud.sources import Recording, session_recordings

    rec = session_recordings(folder)[0]
    files, dur = [], 0.0
    per = _durations(rec.files)
    while dur < target_min * 60:
        for f in rec.files:
            if dur >= target_min * 60:
                break
            files.append(f)
            dur += per[f]
    long = Recording(files, rec.screen, 0.0, None, rec.fps, rec.regions)
    t0 = time.perf_counter()
    a = analyze(long, workers=workers, cache={})
    wall = time.perf_counter() - t0
    starts = len(a.events.of("round_start"))
    return {"recording_min": round(dur / 60, 1), "rounds": starts, "wall_s": round(wall, 1), **a.timing,
            "minimap_rounds": len(a.minimap["rounds"]) if a.minimap else 0}


def _durations(files: list[Path]) -> dict[Path, float]:
    from valcoach.core import ffmpeg as ffm

    ff = ffm.resolve()
    out = {}
    for f in files:
        r = ffm.run([str(ff.ffprobe), "-v", "error", "-show_entries", "format=duration", "-of", "json", str(f)])
        out[f] = float(json.loads(r.stdout)["format"]["duration"])
    return out


def summary(m: dict) -> str:
    L = [f"  {m['map']} ({m['key']}): offset {m['offset_s']} s; kill moments with you alive {m['kill_moments_alive']}, "
         f"tracked {m['covered']} ({m['coverage']})",
         f"    position {m['position_m']}, within 2 m {m['position_within_2m']}, within 5 m {m['position_within_5m']}",
         f"    facing {m['facing_deg']}, within 20 deg {m['facing_within_20deg']}",
         f"    allies {m['allies']}", f"    enemies {m['enemies']}"]
    return "\n".join(L)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["v01", "heldout", "timing40"])
    ap.add_argument("folder", nargs="?")
    ap.add_argument("--full", action="store_true", help="track every alive live-round frame, not just windows")
    ap.add_argument("--workers", type=int, default=None)
    a = ap.parse_args(argv)
    dev = LOCAL / "dev" / "minimap_accuracy"
    if a.what == "timing40":
        folder = Path(a.folder) if a.folder else HA.heldout_sessions()[0]
        print(json.dumps(timing40(folder, a.workers)))
        return 0
    if a.what == "v01":
        if not (V01_SESSION / "session.json").exists():
            print(f"Make the v0.1 session first: tools/video_to_hud.py \"{HA.V01_VIDEO}\" \"{V01_SESSION}\" "
                  f"--epoch-ms {V01_EPOCH_MS}")
            return 1
        sessions = [(V01_SESSION, [HA.V01_KEY])]
    else:
        sessions = [(f, HA.session_answer_keys(f)) for f in HA.heldout_sessions()]
    for folder, keys in sessions:
        t0 = time.perf_counter()
        res = run(folder, keys, a.full, a.workers, dev / folder.name)
        print(f"== {folder.name} ({time.perf_counter() - t0:.0f} s)")
        for r in res["recordings"]:
            print(f"  recording {r['index']}: {json.dumps(r['timing'])}; rotating {r['rotating']}")
            for s in r["setups"] or []:
                print(f"    setup from round {s['from_round']}: {s['map']['name']} zoom {s['map']['zoom_ref']} "
                      f"score {s['map']['score']} ({s['seconds']} s)")
        for m in res["matches"]:
            print(summary(m))
    return 0


if __name__ == "__main__":
    sys.exit(main())

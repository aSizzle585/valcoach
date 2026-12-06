"""Spike S2: can the HUD be read accurately enough to build on?

Reads a v0.1 recording at 4 fps and scores HUD readers against Riot's match data
for the same match (the answer key). Throwaway code: not imported by src/.

    .venv\\Scripts\\python tools\\spikes\\s2_hud.py extract  VIDEO --height 1080
    .venv\\Scripts\\python tools\\spikes\\s2_hud.py clusters --height 1080     # digit sheet to label once
    .venv\\Scripts\\python tools\\spikes\\s2_hud.py evaluate --height 1080 --video-start-ms ... --offset-ms ...

Regions are fractions of the 16:9 game area, found after removing black bars,
so the same numbers work at any resolution.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
OUT = Path(os.environ.get("LOCALAPPDATA", ".")) / "ValCoach" / "spikes" / "s2"

# Regions as fractions of the 16:9 game area, measured on 1920x1080 frames.
REF_W, REF_H = 1920, 1080
R = {
    "timer": (900, 22, 1020, 74),
    "score_l": (790, 28, 855, 72),
    "score_r": (1065, 28, 1130, 72),
    "killfeed": (1440, 90, 1912, 340),
}
ALLY_X = [466, 532, 598, 664, 730]
ENEMY_X = [1190, 1256, 1322, 1388, 1454]
PORTRAIT_Y, PORTRAIT_HALF = 50, 16


# ---------------------------------------------------------------- game area / regions
def game_area(frame: np.ndarray, thresh: int = 12) -> tuple[int, int, int, int]:
    """(x0, y0, x1, y1) of the picture inside black bars (16:10 letterbox, ultrawide pillarbox)."""
    g = frame.max(axis=2) if frame.ndim == 3 else frame
    cols = np.where(g.max(axis=0) > thresh)[0]
    rows = np.where(g.max(axis=1) > thresh)[0]
    if not len(cols) or not len(rows):
        return 0, 0, frame.shape[1], frame.shape[0]
    x0, x1, y0, y1 = cols[0], cols[-1] + 1, rows[0], rows[-1] + 1
    # Snap to 16:9 around the centre: a dark scene edge must not shrink the area.
    w, h = x1 - x0, y1 - y0
    if w / h > 16 / 9:
        w2 = round(h * 16 / 9)
        x0, x1 = (x0 + x1 - w2) // 2, (x0 + x1 + w2) // 2
    else:
        h2 = round(w * 9 / 16)
        y0, y1 = (y0 + y1 - h2) // 2, (y0 + y1 + h2) // 2
    return int(x0), int(y0), int(x1), int(y1)


def region(frame, area, box):
    x0, y0, x1, y1 = area
    sx, sy = (x1 - x0) / REF_W, (y1 - y0) / REF_H
    a, b, c, d = box
    return frame[int(y0 + b * sy): int(y0 + d * sy), int(x0 + a * sx): int(x0 + c * sx)]


# ---------------------------------------------------------------- extraction
def extract(video: str, height: int) -> Path:
    from valcoach.media.clips import find_ffmpeg

    ff, fp = find_ffmpeg()
    width = height * 16 // 9
    dst = OUT / f"crops_{height}.npz"
    OUT.mkdir(parents=True, exist_ok=True)
    p = subprocess.Popen(
        [ff, "-hide_banner", "-loglevel", "error", "-hwaccel", "d3d11va", "-i", video,
         "-vf", f"fps=4,scale={width}:{height}:flags=area", "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1"],
        stdout=subprocess.PIPE, bufsize=10**8,
    )
    n = width * height * 3
    keys = list(R) + ["ally", "enemy"]
    store: dict[str, list] = {k: [] for k in keys}
    areas = []
    i = 0
    while True:
        buf = p.stdout.read(n)
        if len(buf) < n:
            break
        f = np.frombuffer(buf, np.uint8).reshape(height, width, 3)
        area = game_area(f) if i % 40 == 0 or not areas else areas[-1]
        areas.append(area)
        for k, box in R.items():
            store[k].append(cv2.resize(region(f, area, box), _ref_size(box)))
        for team, xs in (("ally", ALLY_X), ("enemy", ENEMY_X)):
            store[team].append(np.stack([
                cv2.resize(region(f, area, (x - PORTRAIT_HALF, PORTRAIT_Y - PORTRAIT_HALF,
                                            x + PORTRAIT_HALF, PORTRAIT_Y + PORTRAIT_HALF)), (32, 32))
                for x in xs]))
        i += 1
    np.savez_compressed(dst, **{k: np.stack(v) for k, v in store.items()}, areas=np.array(areas))
    print(f"{i} frames -> {dst}")
    return dst


def _ref_size(box):
    a, b, c, d = box
    return (c - a, d - b)


# ---------------------------------------------------------------- digits
GLYPH = (14, 22)


def glyphs(crop: np.ndarray, min_h_frac: float = 0.45) -> list[tuple[int, np.ndarray]]:
    """White HUD digits -> list of (x, normalised glyph) left to right."""
    g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    # Top-hat keeps thin bright strokes and drops the smooth (sometimes bright) background
    # showing through the translucent box. Kernel ~ 1/4 of the crop height.
    k = max(5, crop.shape[0] // 4) | 1
    th = cv2.morphologyEx(g, cv2.MORPH_TOPHAT, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    bw = ((th > 30) & (g > 150)).astype(np.uint8) * 255
    # (no closing: it merges neighbouring digits into one blob)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(bw)
    out = []
    for j in range(1, n):
        x, y, w, h, area = stats[j]
        if h < min_h_frac * crop.shape[0] or w > h or area < 15:
            continue
        out.append((x, cv2.resize(g[y:y + h, x:x + w], GLYPH).astype(np.float32) / 255))
    return sorted(out, key=lambda t: t[0])


class DigitReader:
    """Nearest template by normalised correlation. Several templates per digit;
    label "x" = background clutter that passed the glyph filter (dropped)."""

    def __init__(self, labels: list[str], templates: np.ndarray):
        self.labels = labels
        self.T = templates.reshape(len(labels), -1).astype(np.float32)
        self.T = (self.T - self.T.mean(1, keepdims=True)) / (self.T.std(1, keepdims=True) + 1e-6)

    def read(self, crop) -> tuple[str | None, float]:
        gs = glyphs(crop)
        if not gs:
            return None, 0.0
        s, conf = "", 1.0
        for _, gl in gs:
            v = gl.ravel()
            v = (v - v.mean()) / (v.std() + 1e-6)
            sc = self.T @ v / len(v)
            k = int(sc.argmax())
            if self.labels[k] == "x":
                continue
            s += self.labels[k]
            conf = min(conf, float(sc[k]))
        return (s or None), conf


# ---------------------------------------------------------------- portraits / kill feed


def killfeed_entries(crop: np.ndarray) -> list[dict]:
    """Kill-feed rows: which side has your yellow portrait, and the killer bar colour."""
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[..., 0].astype(int), hsv[..., 1].astype(int), hsv[..., 2].astype(int)
    # Name bars are saturated and bright; brown/wood scenery fails the s/v limits.
    teal = (h > 70) & (h < 100) & (s > 80) & (v > 120)
    red = ((h < 8) | (h > 170)) & (s > 130) & (v > 170)
    yellow = (h > 22) & (h < 38) & (s > 110) & (v > 160)
    # Entries stack from the top in fixed slots: centres at 113 + 39*j px on a 1080p screen,
    # i.e. 23 + 39*j in this 250-px-tall reference crop; each bar is ~34 px tall.
    sc = crop.shape[0] / 250
    W = crop.shape[1]
    out = []
    for j in range(6):
        y0, y1 = int((23 + 39 * j - 15) * sc), int((23 + 39 * j + 15) * sc)
        if y1 > crop.shape[0]:
            break
        if (teal | red)[y0:y1].sum(1).mean() < 0.20 * W:
            continue  # empty slot
        # Your portrait has a solid yellow background: count columns that are yellow over most
        # of the entry's height (yellow details in other portraits, e.g. glasses, don't qualify).
        ycols = yellow[y0:y1].mean(0) > 0.5
        right = ycols[int(W * 0.88):].sum()
        left = ycols[: int(W * 0.88)].sum()
        cols = np.where((teal | red)[y0:y1].sum(0) > 0)[0]
        x_left = cols[0] if len(cols) else 0
        killer_red = red[y0:y1, x_left:x_left + 80].sum() > teal[y0:y1, x_left:x_left + 80].sum()
        # Identity of the entry: the average colour of each end's agent portrait.
        ext = np.where(((teal | red | yellow)[y0:y1]).mean(0) > 0.3)[0]
        xs = ext[0] if len(ext) else x_left
        P = int(46 * sc)
        left_sig = crop[y0:y1, xs:xs + P].reshape(-1, 3).mean(0)
        right_sig = crop[y0:y1, W - P:W].reshape(-1, 3).mean(0)
        out.append({"y": y0, "me_victim": right >= 6, "me_killer": left >= 6, "killer_enemy": bool(killer_red),
                    "killer_sig": left_sig.tolist(), "victim_sig": right_sig.tolist()})
    return out


def slot_of(entry: dict, crop_h: int = 250) -> int:
    return int(round((entry["y"] / (crop_h / 250) + 15 - 23) / 39))


def new_slot_events(frames: list[list[dict]], kind: str, window: int = 8, hold: int = 2,
                    prime: bool = False) -> list[int]:
    """Frame indices where a NEW kill-feed entry of `kind` ("death" or "kill") appears.

    The kill feed only appends at the bottom and only ever moves entries UP (when the oldest
    expires). Each current entry in slot j is matched one-to-one to a known entry of the same
    kind that was in slot j (stayed) or j+1 (moved up) in the most recent frame, within the
    last `window` frames (2 s), where such entries were seen. Unmatched entries are new once
    seen for `hold` consecutive frames. A briefly unreadable entry (damage tint, revive flash)
    is not counted twice, and a new entry is counted even when older ones shift up at the
    same moment. prime=True treats the first frame's entries as already counted.
    """
    if kind == "death":
        pick = lambda e: e["me_victim"] and not e["me_killer"]  # noqa: E731
    else:
        pick = lambda e: e["me_killer"] and not e["me_victim"]  # noqa: E731
    last_known: set[int] = set()
    last_frame = -10**9
    pending: dict[int, int] = {}  # slot -> consecutive frames seen while unmatched
    out = []
    for i, entries in enumerate(frames):
        slots = sorted({slot_of(e) for e in entries if pick(e)})
        if prime and i == 0:
            last_known, last_frame = set(slots), 0
            continue
        avail = set(last_known) if i - last_frame <= window else set()
        known, new_pending = set(), {}
        for j in slots:
            src = j if j in avail else (j + 1 if (j + 1) in avail else None)
            if src is not None:
                avail.discard(src)
                known.add(j)
                continue
            run = max(pending.get(j, 0), pending.get(j + 1, 0)) + 1
            if run >= hold:
                out.append(i - hold + 1)
                known.add(j)
            else:
                new_pending[j] = run
        pending = new_pending
        if known:
            last_known, last_frame = known, i
    return out




# ---------------------------------------------------------------- answer key
def answer_key(video_start_ms: int, offset_ms: int) -> dict:
    from valcoach.analysis.scoring import alive_after_kills
    from valcoach.analysis.timeline import MatchView
    from valcoach.config import Config
    from valcoach.riot.assets import Assets
    from valcoach.riot.models import MatchDetails

    key = ROOT / "tests" / "answer_key" / "3bb4bdbb.json"
    raw = json.loads(key.read_text(encoding="utf-8"))
    mv = MatchView(MatchDetails.model_validate(raw), raw["_me"], Assets.empty(), Config().economy)
    vt = lambda g: (mv.game_start_ms + g + offset_ms - video_start_ms) / 1000  # noqa: E731
    rounds, kills, deaths, alive = [], [], [], []
    score = [0, 0]
    for r in mv.rounds:
        start = vt(r.start_game_ms)
        end = vt(r.end_game_ms) if r.end_game_ms is not None else None
        plant = start + r.plant_ms / 1000 if r.plant_ms else None
        rounds.append({"num": r.num + 1, "start": start, "end": end, "plant": plant, "score_before": list(score)})
        score[0 if r.won else 1] += 1
        kills += [vt(k.game_ms) for k in r.my_kills]
        # Every death, not just the first: Clove's ult revives you and you can die again.
        deaths += [vt(k.game_ms) for k in r.kills if k.victim == mv.me]
        for a, e, k in alive_after_kills(mv, r):
            alive.append((vt(k.game_ms), a, e))
    return {"rounds": rounds, "kills": kills, "deaths": deaths, "alive": alive, "final": score}


# ---------------------------------------------------------------- evaluation
def match_events(found: list[float], truth: list[float], tol: float = 1.5) -> dict:
    used, tp = set(), 0
    for t in truth:
        best = min((abs(f - t), i) for i, f in enumerate(found) if i not in used) if len(used) < len(found) else None
        if best and best[0] <= tol:
            used.add(best[1])
            tp += 1
    return {"truth": len(truth), "found": len(found), "matched": tp,
            "recall": round(tp / len(truth), 3) if truth else None,
            "precision": round(tp / len(found), 3) if found else None}






def evaluate(height: int, templates: Path, vstart: int, offset: int) -> dict:
    d = dict(np.load(OUT / f"crops_{height}.npz"))  # decompress once, not per frame
    n = len(d["timer"])
    t = np.arange(n) * 0.25
    tj = json.loads(templates.read_text())
    reader = DigitReader(tj["labels"], np.array(tj["templates"], np.float32))
    key = answer_key(vstart, offset)
    res: dict = {"frames": n, "height": height}

    # -- timer: within +-1 s of the expected round clock during the live, pre-plant phase
    t0 = time.perf_counter()
    reads = [reader.read(c) for c in d["timer"]]
    sc_l = [reader.read(c) for c in d["score_l"]]
    sc_r = [reader.read(c) for c in d["score_r"]]
    ms_digits = (time.perf_counter() - t0) / n * 1000
    ok = tot = 0
    for r in key["rounds"]:
        stop = min(x for x in (r["plant"], r["end"], r["start"] + 100) if x is not None)
        for i in np.where((t >= r["start"] + 1) & (t <= stop - 1))[0]:
            exp = 100 - (t[i] - r["start"])
            s = reads[i][0] or ""
            tot += 1
            if len(s) == 3:
                val = int(s[0]) * 60 + int(s[1:])
                ok += abs(val - exp) <= 1.0
    res["timer_within_1s"] = round(ok / tot, 3) if tot else None
    res["timer_frames"] = tot

    # -- score: read during each round's live phase, compare with the score before it
    ok = tot = 0
    for r in key["rounds"]:
        stop = r["end"] or r["start"] + 60
        for i in np.where((t >= r["start"] + 2) & (t <= stop - 2))[0]:
            tot += 1
            ok += (sc_l[i][0], sc_r[i][0]) == (str(r["score_before"][0]), str(r["score_before"][1]))
    res["score_exact"] = round(ok / tot, 3) if tot else None

    # -- round starts (what events/ actually needs): every timer read votes for
    # start = t - (100 - value); a real round is a tight cluster of votes that
    # includes values >= 50 (buy-phase countdowns never go that high).
    votes = []
    for i, (s, c) in enumerate(reads):
        if s and len(s) == 3 and s[1] in "012345":
            val = int(s[0]) * 60 + int(s[1:])
            if 0 < val <= 100:
                votes.append((float(t[i]) - (100 - val), val))
    votes.sort()
    starts, group = [], []
    for v in votes + [(1e12, 0)]:
        if group and v[0] - group[-1][0] > 1.5:
            if len(group) >= 8 and max(x[1] for x in group) >= 50:
                starts.append(float(np.median([x[0] for x in group])))
            group = []
        group.append(v)
    truth_starts = [r["start"] for r in key["rounds"]]
    res["round_starts"] = match_events(starts, truth_starts, tol=1.0)
    res["round_start_err_s"] = [round(min(abs(s - x) for s in starts), 2) for x in truth_starts] if starts else None

    # -- alive portraits
    t0 = time.perf_counter()
    # Dead players' portraits vanish, leaving a flat coloured slot: "alive" = the slot has texture.
    def texture(stack):
        g = cv2.cvtColor(stack.reshape(-1, 32, 3), cv2.COLOR_BGR2GRAY).reshape(5, 32, 32)
        return np.array([np.abs(cv2.Laplacian(x, cv2.CV_32F)).mean() for x in g]) * 10
    sat = np.array([[texture(d["ally"][i]), texture(d["enemy"][i])] for i in range(n)]).clip(0, 255)
    ms_port = (time.perf_counter() - t0) / n * 1000
    flat = sat.ravel().astype(np.uint8)
    thr, _ = cv2.threshold(flat, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    alive_counts = (sat > thr).sum(2)  # (n, 2)
    ok = tot = 0
    for r in key["rounds"]:
        stop = r["end"] or r["start"] + 60
        evs = [(a, e, x) for x, a, e in key["alive"] if r["start"] <= x <= stop + 0.5]
        for i in np.where((t >= r["start"] + 1) & (t <= stop - 1))[0]:
            prev = [(a, e) for a, e, x in evs if x <= t[i] - 1.0]
            nxt = [x for a, e, x in evs if t[i] - 1.0 < x <= t[i] + 1.0]
            if nxt:
                continue  # within 1 s of a kill: either count is fine
            exp = prev[-1] if prev else (5, 5)
            tot += 1
            ok += tuple(alive_counts[i]) == exp
    res["alive_counts_exact"] = round(ok / tot, 3) if tot else None
    res["alive_threshold"] = float(thr)

    # -- kill feed: your kills and deaths
    t0 = time.perf_counter()
    feeds = [killfeed_entries(c) for c in d["killfeed"]]
    ms_feed = (time.perf_counter() - t0) / n * 1000
    res["my_kills"] = match_events([t[i] for i in new_slot_events(feeds, "kill")], key["kills"])
    res["my_deaths"] = match_events([t[i] for i in new_slot_events(feeds, "death")], key["deaths"])
    res["ms_per_frame"] = {"digits(timer+2 scores)": round(ms_digits, 2), "portraits": round(ms_port, 2),
                           "killfeed": round(ms_feed, 2)}
    return res


def clusters(height: int, k: int = 16) -> None:
    """Cluster timer/score glyphs and write a contact sheet to label by eye (once)."""
    d = np.load(OUT / f"crops_{height}.npz")
    G = []
    for key in ("timer", "score_l", "score_r"):
        for c in d[key][::3]:
            G += [g for _, g in glyphs(c)]
    X = np.stack([g.ravel() for g in G]).astype(np.float32)
    crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 50, 0.01)
    _, lab, cent = cv2.kmeans(X, k, None, crit, 5, cv2.KMEANS_PP_CENTERS)
    tiles = []
    for j in range(k):
        members = X[lab.ravel() == j][:8]
        row = [cv2.resize(cent[j].reshape(GLYPH[1], GLYPH[0]), (42, 66))] + \
              [cv2.resize(m.reshape(GLYPH[1], GLYPH[0]), (42, 66)) for m in members]
        row += [np.zeros((66, 42), np.float32)] * (9 - len(row))
        strip = (np.hstack(row) * 255).clip(0, 255).astype(np.uint8)
        cv2.putText(strip, str(j), (2, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.45, 128, 1)
        tiles.append(strip)
    sheet = np.vstack(tiles)
    cv2.imwrite(str(OUT / f"clusters_{height}.png"), sheet)
    np.save(OUT / f"centroids_{height}.npy", cent)
    print(f"{len(G)} glyphs, sheet -> {OUT / f'clusters_{height}.png'}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["extract", "clusters", "evaluate"])
    ap.add_argument("video", nargs="?")
    ap.add_argument("--height", type=int, default=1080)
    ap.add_argument("--templates", type=Path, default=OUT / "digit_templates.json")
    ap.add_argument("--video-start-ms", type=int, default=1796508345413)
    ap.add_argument("--offset-ms", type=int, default=64_900)
    a = ap.parse_args()
    if a.cmd == "extract":
        extract(a.video, a.height)
    elif a.cmd == "clusters":
        clusters(a.height)
    else:
        res = evaluate(a.height, a.templates, a.video_start_ms, a.offset_ms)
        (OUT / f"result_{a.height}.json").write_text(json.dumps(res, indent=1))
        print(json.dumps(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())

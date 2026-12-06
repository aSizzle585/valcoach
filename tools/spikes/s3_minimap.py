"""Spike S3: recover position and facing from a rotating, player-centred minimap.

Post-match only (nothing here runs live). For each round:
  1. initialise from spawn at round start (both spawns tried, full rotation search),
  2. track frame to frame with a small local search in rotation and translation,
  3. run the same tracker backwards from the end of the round, keep the better
     match per frame, then smooth positions and angles over the round.
Coloured pixels (ability icons, ally/enemy icons, site tint is kept), the centre
player icon and everything outside the minimap circle are masked out of the match.
Matching compares a "map floor" mask of the crop against the map's reference
image (valorant-api.com displayIcon, alpha channel) at quarter resolution.

Throwaway code: not imported by src/. Evaluated against the answer key's player
positions at each kill.

    .venv\\Scripts\\python tools\\spikes\\s3_minimap.py extract VIDEO
    .venv\\Scripts\\python tools\\spikes\\s3_minimap.py run
"""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import s2_hud  # noqa: E402

LOCAL = Path(os.environ.get("LOCALAPPDATA", ".")) / "ValCoach"
OUT = LOCAL / "spikes" / "s3"
REF_PNG = LOCAL / "cache" / "gamedata" / "haven_displayicon.png"
MM_BOX = (0, 0, 460, 480)  # minimap search area, in 1920x1080 reference coordinates
Q = 4  # matching runs at 1/4 of the 1024-px reference image
PAD = 200  # padding (quarter px) around the reference so the template can hang off the map
cv2.setNumThreads(1)


# ------------------------------------------------------------------ extraction
def extract(video: str) -> None:
    from valcoach.media.clips import find_ffmpeg

    ff, _ = find_ffmpeg()
    OUT.mkdir(parents=True, exist_ok=True)
    W, H = 1920, 1080
    p = subprocess.Popen([ff, "-hide_banner", "-loglevel", "error", "-hwaccel", "d3d11va", "-i", video,
                          "-vf", "fps=4", "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1"],
                         stdout=subprocess.PIPE, bufsize=10**8)
    frames, area = [], None
    while True:
        buf = p.stdout.read(W * H * 3)
        if len(buf) < W * H * 3:
            break
        f = np.frombuffer(buf, np.uint8).reshape(H, W, 3)
        if area is None or len(frames) % 40 == 0:
            area = s2_hud.game_area(f)
        frames.append(cv2.resize(s2_hud.region(f, area, MM_BOX), (MM_BOX[2], MM_BOX[3])))
    np.save(OUT / "minimap.npy", np.stack(frames))
    print(f"{len(frames)} minimap crops -> {OUT / 'minimap.npy'}")


# ------------------------------------------------------------------ features
def floor_mask(crop: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(map-floor likelihood 0/1, mask of coloured pixels to ignore)."""
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    s, v = hsv[..., 1], hsv[..., 2]
    floor = ((s < 70) & (v > 95) & (v < 240)).astype(np.float32)
    colored = cv2.dilate(((s >= 90) & (v > 80)).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    return floor, colored


def detect_geometry(frames: np.ndarray) -> dict:
    """Player-icon position, how often it sits there, and the minimap radius, from the crops alone.

    - Icon: every yellow blob of icon size in 300 sampled frames votes for its position; the
      densest cluster is the icon's home. In centred mode almost every frame has a blob there.
    - Radius: the minimap ring is static while the scenery behind it changes, so it stands out
      in the average of many frames; take the outermost strong ring around the icon.
    """
    idx = np.linspace(0, len(frames) - 1, 300).astype(int)
    H, W = frames.shape[1:3]
    # Where is your (yellow) icon most often? In centred mode that's one fixed spot.
    freq = np.zeros((H, W), np.float32)
    for i in idx:
        hsv = cv2.cvtColor(frames[i], cv2.COLOR_BGR2HSV)
        freq += (hsv[..., 0] > 18) & (hsv[..., 0] < 36) & (hsv[..., 1] > 110) & (hsv[..., 2] > 160)
    freq /= len(idx)
    hot = freq > 0.5 * freq.max()
    ys, xs = np.nonzero(hot)
    icon = np.array([xs.mean(), ys.mean()])

    # The minimap ring is static, so it is sharp in the average of many frames. Search the centre
    # (around the icon) and radius that make the ring sharpest.
    mean = np.mean([cv2.cvtColor(frames[i], cv2.COLOR_BGR2GRAY).astype(np.float32) for i in idx], axis=0)
    mag = np.hypot(cv2.Sobel(mean, cv2.CV_32F, 1, 0), cv2.Sobel(mean, cv2.CV_32F, 0, 1))
    yy, xx = np.mgrid[0:H, 0:W]
    best = (-1.0, None, None)
    for dy in range(-12, 13, 2):
        for dx in range(-12, 13, 2):
            c = icon + (dx, dy)
            d = np.hypot(xx - c[0], yy - c[1]).astype(int).ravel()
            rmax = int(min(c[0], W - c[0], c[1], H - c[1]))
            sums = np.bincount(d, weights=mag.ravel(), minlength=rmax + 1)[:rmax]
            cnts = np.bincount(d, minlength=rmax + 1)[:rmax]
            prof = sums / np.maximum(cnts, 1)
            lo = int(0.6 * rmax)  # the outer ring, not the small vision circle
            r = lo + int(np.argmax(prof[lo:]))
            sharp = prof[r] - np.median(prof[max(lo, r - 15):r + 15])
            if sharp > best[0]:
                best = (sharp, c, r)
    _, c, r = best
    centred_score = float(freq[int(c[1]) - 6:int(c[1]) + 7, int(c[0]) - 6:int(c[0]) + 7].max())
    return {"center": [float(c[0]), float(c[1])], "radius": float(r) - 2.0, "icon_center": icon.tolist(),
            "icon_at_home_fraction": round(centred_score, 3), "icon_to_ring_center_px": round(float(np.linalg.norm(icon - c)), 1)}


def detect_mode(frames: np.ndarray, geo: dict) -> dict:
    """Centred: the icon sits at one spot in most frames. Rotating/moving map: the map floor
    inside the ring changes between frames 1 s apart (a fixed, uncentred map stays put)."""
    idx = np.linspace(0, len(frames) - 5, 150).astype(int)
    h, w = frames.shape[1:3]
    yy, xx = np.mgrid[0:h, 0:w]
    inside = np.hypot(xx - geo["center"][0], yy - geo["center"][1]) < geo["radius"] * 0.9
    sims = []
    for i in idx:
        a, _ = floor_mask(frames[i])
        b, _ = floor_mask(frames[i + 4])
        sims.append(float(np.corrcoef(a[inside], b[inside])[0, 1]))
    corr = float(np.nanmedian(sims))
    # Centred: your icon keeps landing on the same spot at the ring's centre. (Yellow is only
    # visible in part of the frames, e.g. not while spectating, so the bar is "often", not "always".)
    centred = geo["icon_at_home_fraction"] > 0.1 and geo["icon_to_ring_center_px"] < 12
    return {"centered": bool(centred), "map_moves": corr < 0.9, "map_floor_corr_1s": round(corr, 3),
            "icon_at_home_fraction": geo["icon_at_home_fraction"]}


# ------------------------------------------------------------------ reference
class Reference:
    def __init__(self, png: Path, mapinfo: dict):
        a = cv2.imread(str(png), cv2.IMREAD_UNCHANGED)[..., 3]
        aq = cv2.resize((a > 0).astype(np.float32), (1024 // Q, 1024 // Q), interpolation=cv2.INTER_AREA)
        self.img = cv2.copyMakeBorder(aq, PAD, PAD, PAD, PAD, cv2.BORDER_CONSTANT, value=0)
        self.m = mapinfo

    def world_to_ref(self, x: float, y: float) -> np.ndarray:
        m = self.m
        return np.array([(y * m["xMultiplier"] + m["xScalarToAdd"]) * 1024, (x * m["yMultiplier"] + m["yScalarToAdd"]) * 1024])

    def facing_to_ref(self, view_rad: float) -> float:
        """World facing angle -> angle of that direction in reference-image coordinates (x right, y down)."""
        du = math.sin(view_rad) * self.m["xMultiplier"]
        dv = math.cos(view_rad) * self.m["yMultiplier"]
        return math.atan2(dv, du)


# ------------------------------------------------------------------ matching
class Matcher:
    def __init__(self, ref: Reference, geo: dict, scale: float):
        self.ref, self.c, self.r, self.s = ref, np.array(geo["center"]), geo["radius"], scale
        self.L = int(math.ceil(2 * self.r / (scale * Q))) + 3
        self.kc = (self.L - 1) / 2

    def set_scale(self, s):
        self.__init__(self.ref, {"center": list(self.c), "radius": self.r}, s)

    def template(self, floor, valid, theta):
        """Warp the observed features into reference orientation/scale around the player."""
        ct, st = math.cos(theta), math.sin(theta)
        k = self.s * Q
        # canvas (u,v) -> observed: o = c + k * R(theta) @ ((u,v) - kc)
        M = np.array([[k * ct, -k * st, self.c[0] - k * (ct * self.kc - st * self.kc)],
                      [k * st, k * ct, self.c[1] - k * (st * self.kc + ct * self.kc)]], np.float32)
        flags = cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP
        T = cv2.warpAffine(floor, M, (self.L, self.L), flags=flags)
        V = cv2.warpAffine(valid, M, (self.L, self.L), flags=flags, borderValue=0)
        return T, (V > 0.5).astype(np.float32)

    def search(self, floor, valid, pos_ref, thetas, win_q):
        """Best (score, theta, position in full-res reference px) over thetas x a translation window."""
        pq = pos_ref / Q + PAD
        best = (-2.0, None, None)
        x0 = int(round(pq[0] - self.kc - win_q))
        y0 = int(round(pq[1] - self.kc - win_q))
        img = self.ref.img
        x0 = max(0, min(x0, img.shape[1] - self.L - 2 * win_q - 1))
        y0 = max(0, min(y0, img.shape[0] - self.L - 2 * win_q - 1))
        region = img[y0:y0 + self.L + 2 * win_q, x0:x0 + self.L + 2 * win_q]
        for th in thetas:
            T, V = self.template(floor, valid, th)
            if V.sum() < 50:
                continue
            R = cv2.matchTemplate(region, T, cv2.TM_CCOEFF_NORMED, mask=V)
            R = np.nan_to_num(R, nan=-1, posinf=-1, neginf=-1)
            _, mx, _, loc = cv2.minMaxLoc(R)
            if mx > best[0]:
                dx, dy = _subpix(R, loc)
                p = np.array([x0 + loc[0] + dx + self.kc - PAD, y0 + loc[1] + dy + self.kc - PAD]) * Q
                best = (mx, th, p)
        return best


def _subpix(R, loc):
    x, y = loc
    def para(a, b, c):
        d = a - 2 * b + c
        return 0.0 if d == 0 else 0.5 * (a - c) / d
    dx = para(R[y, x - 1], R[y, x], R[y, x + 1]) if 0 < x < R.shape[1] - 1 else 0.0
    dy = para(R[y - 1, x], R[y, x], R[y + 1, x]) if 0 < y < R.shape[0] - 1 else 0.0
    return dx, dy


def features(crop, geo):
    floor, colored = floor_mask(crop)
    h, w = floor.shape
    yy, xx = np.mgrid[0:h, 0:w]
    d = np.hypot(xx - geo["center"][0], yy - geo["center"][1])
    valid = ((d < geo["radius"]) & (d > 16) & ~colored).astype(np.float32)  # 16 px: the player icon
    return floor * valid, valid


# ------------------------------------------------------------------ tracking
def deg(a):
    return np.deg2rad(a)


def init_round(m: Matcher, feats, spawns, t0, n_try=12):
    """Best start over the first frames of the round: full rotation, both spawns."""
    best = (-2, None, None, None)
    for i in range(t0, min(t0 + n_try, len(feats)), 3):
        f, v = feats[i]
        for sp in spawns:
            sc, th, p = m.search(f, v, sp, deg(np.arange(0, 360, 6)), win_q=30)
            if sc > best[0]:
                best = (sc, th, p, i)
    sc, th, p, i = best
    sc, th, p = m.search(*feats[i], p, th + deg(np.arange(-6, 6.1, 1.5)), win_q=4)
    return i, th, p, sc


def track(m: Matcher, feats, i0, th0, p0, step):
    n = len(feats)
    out = {i0: (th0, p0, 1.0)}
    th, p = th0, p0
    i = i0 + step
    while 0 <= i < n:
        f, v = feats[i]
        sc, th1, p1 = m.search(f, v, p, th + deg(np.arange(-15, 15.1, 3)), win_q=12)
        if sc < 0.35:  # lost (fast flick, spectating, overlay): wider search in place
            sc2, th2, p2 = m.search(f, v, p, deg(np.arange(0, 360, 8)), win_q=24)
            if sc2 > sc:
                sc, th1, p1 = sc2, th2, p2
        if sc >= 0.25 and th1 is not None:
            sc, th1, p1 = m.search(f, v, p1, th1 + deg(np.arange(-2, 2.1, 1)), win_q=2)
            th, p = th1, p1
        out[i] = (th, p, sc)
        i += step
    return out


def smooth_round(est: dict[int, tuple]) -> dict[int, tuple]:
    idx = sorted(est)
    P = np.array([est[i][1] for i in idx])
    A = np.unwrap(np.array([est[i][0] for i in idx]))
    S = np.array([est[i][2] for i in idx])
    def med(x, k=5):
        h = k // 2
        return np.array([np.median(x[max(0, j - h):j + h + 1], axis=0) for j in range(len(x))])
    P2, A2 = med(P), med(A)
    return {i: (A2[j], P2[j], S[j]) for j, i in enumerate(idx)}


# ------------------------------------------------------------------ main run
def run() -> dict:
    frames = np.load(OUT / "minimap.npy", mmap_mode="r")
    n = len(frames)
    maps = json.loads((ROOT / "data" / "cache" / "maps.json").read_text(encoding="utf-8"))
    hav = next(x for x in maps if x["displayName"] == "Haven")
    ref = Reference(REF_PNG, hav)
    spawns = [ref.world_to_ref(c["location"]["x"], c["location"]["y"]) for c in hav["callouts"] if c["regionName"] == "Spawn"]

    t_start = time.perf_counter()
    geo = detect_geometry(frames)
    mode = detect_mode(frames, geo)
    feats = [features(frames[i], geo) for i in range(n)]
    t_feat = time.perf_counter() - t_start

    # Round boundaries come from the HUD (S2's timer votes), not from the answer key.
    crops = dict(np.load(s2_hud.OUT / "crops_1080.npz"))
    tj = json.loads((s2_hud.OUT / "digit_templates.json").read_text())
    reader = s2_hud.DigitReader(tj["labels"], np.array(tj["templates"], np.float32))
    starts = round_starts([reader.read(c) for c in crops["timer"]])

    # Scale: estimated once from the first round (coarse-to-fine over plausible zooms).
    m = Matcher(ref, geo, 0.375)
    i0 = max(0, int((starts[0] - 20) * 4))
    best = (-2, None)
    for s in np.arange(0.30, 0.47, 0.02):
        m.set_scale(s)
        sc = init_round(m, feats, spawns, i0, n_try=4)[3]
        best = max(best, (sc, s))
    for s in np.arange(best[1] - 0.015, best[1] + 0.016, 0.005):
        m.set_scale(s)
        sc = init_round(m, feats, spawns, i0, n_try=4)[3]
        best = max(best, (sc, s))
    m.set_scale(best[1])
    print(f"geometry {geo}; mode {mode}; scale {best[1]:.3f}; round starts {[round(x, 1) for x in starts]}", flush=True)

    est: dict[int, tuple] = {}
    bounds = [max(0, int((s - 25) * 4)) for s in starts] + [n]
    for k in range(len(starts)):
        a, b = bounds[k], bounds[k + 1]
        sub = feats[a:b]
        j, th, p, sc = init_round(m, sub, spawns, 0)
        fwd = track(m, sub, j, th, p, +1)
        if j > 0:
            fwd.update(track(m, sub, j, th, p, -1))
        last = max(i for i in fwd if fwd[i][2] >= 0.45) if any(v[2] >= 0.45 for v in fwd.values()) else max(fwd)
        bwd = track(m, sub, last, fwd[last][0], fwd[last][1], -1)
        comb = {i: (fwd[i] if fwd[i][2] >= bwd.get(i, (0, 0, -9))[2] else bwd[i]) for i in fwd}
        for i, v in smooth_round(comb).items():
            est[a + i] = v
        print(f"round {k + 1}/{len(starts)}: frames {a}-{b}, start score {sc:.2f}, "
              f"{time.perf_counter() - t_start:.0f}s elapsed", flush=True)
    t_total = time.perf_counter() - t_start
    th_all = np.array([v[0] for v in est.values()])
    mode["rotating"] = bool(np.degrees(np.sqrt(-2 * np.log(max(1e-9, np.hypot(np.cos(th_all).mean(), np.sin(th_all).mean()))))) > 10)

    res = {"frames": n, "geometry": geo, "mode": mode, "scale_minimap_px_per_ref_px_1080p": round(float(best[1]), 4),
           "seconds": {"features": round(t_feat, 1), "total": round(t_total, 1)},
           "ms_per_frame": round(1000 * (t_total - t_feat) / n, 1)}
    res.update(evaluate(est, ref))
    idx = np.array(sorted(est))
    np.savez(OUT / "estimates.npz", idx=idx, theta=np.array([est[i][0] for i in idx]),
             pos=np.array([est[i][1] for i in idx]), score=np.array([est[i][2] for i in idx]),
             scale=best[1], center=np.array(geo["center"]), radius=geo["radius"])
    res["ally_icons"] = evaluate_icons(frames, geo, est, ref, float(best[1]))
    (OUT / "result.json").write_text(json.dumps(res, indent=1))
    return res


def icon_positions(crop, geo, theta, pos, scale) -> dict[str, list[np.ndarray]]:
    """Ally (teal ring) and enemy (red ring) icons on the minimap -> reference-image px,
    through the same transform as your own position: g = p + R(-theta)(o - c) / s."""
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    h, s, v = (hsv[..., k].astype(int) for k in range(3))
    masks = {"ally": (h > 78) & (h < 100) & (s > 110) & (v > 140),
             "enemy": ((h < 8) | (h > 170)) & (s > 140) & (v > 150)}
    c = np.array(geo["center"])
    ct, st = math.cos(-theta), math.sin(-theta)
    out = {}
    for team, m in masks.items():
        n, _, stt, cen = cv2.connectedComponentsWithStats(m.astype(np.uint8))
        pts = []
        for j in range(1, n):
            o = cen[j]
            d = np.linalg.norm(o - c)
            if 12 <= stt[j, cv2.CC_STAT_AREA] <= 500 and 18 < d < geo["radius"]:
                rel = o - c
                pts.append(pos + np.array([ct * rel[0] - st * rel[1], st * rel[0] + ct * rel[1]]) / scale)
        out[team] = pts
    return out


def evaluate_icons(frames, geo, est, ref: Reference, scale, vstart=1796508345413, offset=64_900) -> dict:
    """Allies are always on your minimap: compare mapped ally icons with their true positions at each kill."""
    raw = json.loads((ROOT / "tests" / "answer_key" / "3bb4bdbb.json").read_text())
    gs = raw["matchInfo"]["gameStartMillis"]
    errs, found, total = [], 0, 0
    for r in raw["roundResults"]:
        for ps in r["playerStats"]:
            for k in ps["kills"]:
                locs = {pl["subject"]: pl for pl in k["playerLocations"]}
                if "me" not in locs:
                    continue
                i = int(round((gs + k["gameTime"] + offset - vstart) / 1000 * 4))
                if i not in est:
                    continue
                th, p, _ = est[i]
                det = icon_positions(np.asarray(frames[i]), geo, th, p, scale)["ally"]
                for sub, pl in locs.items():
                    if not sub.startswith("ally"):
                        continue
                    total += 1
                    truth = ref.world_to_ref(pl["location"]["x"], pl["location"]["y"])
                    if det:
                        e = min(float(np.linalg.norm(d - truth)) for d in det) / 7.68
                        if e <= 5:
                            found += 1
                            errs.append(e)
    e = np.array(errs) if errs else np.array([np.nan])
    return {"ally_positions": total, "matched_within_5m": found,
            "recall_within_5m": round(found / total, 3) if total else None,
            "median_error_m_of_matched": round(float(np.nanmedian(e)), 2)}


def round_starts(reads):
    votes = []
    for i, (s, _) in enumerate(reads):
        if s and len(s) == 3 and s[1] in "012345":
            val = int(s[0]) * 60 + int(s[1:])
            if 0 < val <= 100:
                votes.append((i * 0.25 - (100 - val), val))
    votes.sort()
    out, g = [], []
    for v in votes + [(1e12, 0)]:
        if g and v[0] - g[-1][0] > 1.5:
            if len(g) >= 8 and max(x[1] for x in g) >= 50:
                out.append(float(np.median([x[0] for x in g])))
            g = []
        g.append(v)
    return out


def evaluate(est, ref: Reference, vstart=1796508345413, offset=64_900) -> dict:
    raw = json.loads((ROOT / "tests" / "answer_key" / "3bb4bdbb.json").read_text())
    gs = raw["matchInfo"]["gameStartMillis"]
    pos_err, face_err, rows = [], [], []
    for r in raw["roundResults"]:
        for ps in r["playerStats"]:
            for k in ps["kills"]:
                me = next((pl for pl in k["playerLocations"] if pl["subject"] == "me"), None)
                if me is None:
                    continue
                t = (gs + k["gameTime"] + offset - vstart) / 1000
                i = int(round(t * 4))
                if i not in est:
                    continue
                th, p, sc = est[i]
                truth = ref.world_to_ref(me["location"]["x"], me["location"]["y"])
                e_m = float(np.linalg.norm(p - truth)) / 7.68
                # Minimap "up" (0,-1) seen in reference coordinates: R(-theta) @ (0,-1).
                up = np.array([-math.sin(th), -math.cos(th)])
                phi_e = math.atan2(up[1], up[0])
                phi_t = ref.facing_to_ref(me["viewRadians"])
                d = math.degrees((phi_e - phi_t + math.pi) % (2 * math.pi) - math.pi)
                pos_err.append(e_m)
                face_err.append(d)
                rows.append({"t": round(t, 2), "round": r["roundNum"] + 1, "pos_err_m": round(e_m, 2),
                             "facing_err_deg": round(d, 1), "score": round(float(sc), 3)})
    pe, fe = np.array(pos_err), np.array(face_err)
    # The facing convention (where viewRadians = 0 points) is a fixed property of Riot's data;
    # report the raw error and, separately, the error after removing one global circular offset.
    off = math.degrees(math.atan2(np.mean(np.sin(np.deg2rad(fe))), np.mean(np.cos(np.deg2rad(fe)))))
    fe_c = (fe - off + 180) % 360 - 180
    stat = lambda x: {"median": round(float(np.median(x)), 2), "p75": round(float(np.percentile(x, 75)), 2),
                      "p90": round(float(np.percentile(x, 90)), 2)}  # noqa: E731
    return {"samples": len(pe), "position_error_m": stat(pe),
            "position_within_2m": round(float(np.mean(pe <= 2)), 3), "position_within_5m": round(float(np.mean(pe <= 5)), 3),
            "facing_error_deg_raw": stat(np.abs(fe)), "facing_global_offset_deg": round(off, 1),
            "facing_error_deg_after_offset": stat(np.abs(fe_c)),
            "facing_within_20deg": round(float(np.mean(np.abs(fe_c) <= 20)), 3), "per_kill": rows}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["extract", "run"])
    ap.add_argument("video", nargs="?")
    a = ap.parse_args()
    if a.cmd == "extract":
        extract(a.video)
    else:
        res = run()
        print(json.dumps({k: v for k, v in res.items() if k != "per_kill"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Registers minimap crops against the map: one model for every minimap mode.

Model: a minimap pixel o and a map-image pixel g are related by

    o = c + k * R(theta) @ (g - p)

with c the ring centre (crop px), k the zoom (crop px per image px), theta the map's rotation on
screen and p the image point under the ring centre. Per mode:
- rotating + centered (S3): p is your position and theta your facing; both change every frame;
- fixed + centered: theta is constant within a round (one value, or one per side); p moves;
- non-centered: p changes slowly or not at all (a fixed, non-centered map is static) and your
  position is your icon mapped through the same transform (icons.py).

Matching warps the frame's "map floor" features into map orientation and scale around c, then
correlates them with the map's floor image. Frame to frame: a local search at 1/8 of the image
(rotation and position predicted from the last frames, sub-pixel and parabolic peaks), then one
position refinement at 1/4. When the local match fails, the whole map is searched at 1/16 and the
best candidates are confirmed at 1/8, so a window can start anywhere and a lost track is found
again. In centered modes the ring centre is where you stand, so candidates off the floor are
ruled out; on the v0.1 match that removed the wrong locks S3's wider local search fell into.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import cv2
import numpy as np

from .geometry import Geometry
from .reference import LEVELS, MapRef

GLOBAL_Q, COARSE, FINE = LEVELS
GOOD = 0.50          # a confident match (wrong places on the v0.1 match scored up to ~0.47)
OK = 0.35            # good enough to follow
LOST = 0.25          # below this the estimate isn't used


@dataclass
class Est:
    theta: float              # radians
    p: np.ndarray             # image px under the ring centre
    score: float
    kind: str = "track"       # track | global | lost | interp | hold

    def copy(self, **kw) -> Est:
        d = {"theta": self.theta, "p": self.p.copy(), "score": self.score, "kind": self.kind}
        d.update(kw)
        return Est(**d)


def _subpix(R: np.ndarray, loc: tuple[int, int]) -> tuple[float, float]:
    x, y = loc

    def para(a, b, c):
        d = a - 2 * b + c
        return 0.0 if d == 0 else float(np.clip(0.5 * (a - c) / d, -0.5, 0.5))

    dx = para(R[y, x - 1], R[y, x], R[y, x + 1]) if 0 < x < R.shape[1] - 1 else 0.0
    dy = para(R[y - 1, x], R[y, x], R[y + 1, x]) if 0 < y < R.shape[0] - 1 else 0.0
    return dx, dy


def deg(a) -> np.ndarray:
    return np.deg2rad(np.asarray(a, float))


def angdiff(a: float, b: float) -> float:
    return (a - b + math.pi) % (2 * math.pi) - math.pi


class Matcher:
    """Matching at one zoom k for one geometry and map."""

    def __init__(self, ref: MapRef, geo: Geometry, k: float):
        self.ref, self.geo, self.k = ref, geo, k
        self.c = np.array(geo.center, float)
        self.L = {q: int(math.ceil(2 * geo.radius / (k * q))) + 3 for q in LEVELS}
        self.calls = 0
        # Centered modes: the ring centre is where you stand, so it must be on (or next to) the floor.
        self.walk_prior = bool(geo.centered)

    def warp(self, feat: tuple[np.ndarray, np.ndarray], q: int, theta: float) -> tuple[np.ndarray, np.ndarray]:
        """The frame's features in map orientation, at 1/q image px, centred on the ring centre."""
        floor, valid = feat
        L = self.L[q]
        kc = (L - 1) / 2
        ct, st = math.cos(theta), math.sin(theta)
        s = self.k * q
        M = np.array([[s * ct, -s * st, self.c[0] - s * (ct * kc - st * kc)],
                      [s * st, s * ct, self.c[1] - s * (st * kc + ct * kc)]], np.float32)
        flags = cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP
        T = cv2.warpAffine(floor, M, (L, L), flags=flags)
        V = cv2.warpAffine(valid, M, (L, L), flags=flags, borderValue=0)
        return T, V

    def score_map(self, region: np.ndarray, T: np.ndarray, V: np.ndarray) -> np.ndarray | None:
        # Correlation over the valid pixels: invalid template pixels are set to the valid mean, so
        # they add nothing to the numerator. (OpenCV's masked mode was 2.5x slower and, on the v0.1
        # match, less reliable: small overlaps at the map's edge scored high.)
        Vb = V > 0.5
        if int(Vb.sum()) < 40:
            return None
        Tm = np.where(Vb, T, T[Vb].mean()).astype(np.float32)
        if Tm.std() < 1e-4:
            return None
        self.calls += 1
        R = cv2.matchTemplate(region, Tm, cv2.TM_CCOEFF_NORMED)
        return np.nan_to_num(R, nan=-1.0, posinf=-1.0, neginf=-1.0)

    def _window(self, q: int, p: np.ndarray, win: int) -> tuple[np.ndarray, int, int]:
        img = self.ref.floor[q]
        pad, L = self.ref.pad(q), self.L[q]
        kc = (L - 1) / 2
        pq = p / q + pad
        x0 = int(round(pq[0] - kc - win))
        y0 = int(round(pq[1] - kc - win))
        x0 = max(0, min(x0, img.shape[1] - L - 2 * win - 1))
        y0 = max(0, min(y0, img.shape[0] - L - 2 * win - 1))
        return img[y0:y0 + L + 2 * win, x0:x0 + L + 2 * win], x0, y0

    def _allowed(self, q: int, x0: int, y0: int, shape: tuple[int, int]) -> np.ndarray | None:
        if not self.walk_prior:
            return None
        ic = int(round((self.L[q] - 1) / 2))
        A = self.ref.walk[q][y0 + ic:y0 + ic + shape[0], x0 + ic:x0 + ic + shape[1]]
        return A if A.shape == shape else None

    def _pos(self, q: int, x0: int, y0: int, loc, R) -> np.ndarray:
        kc = (self.L[q] - 1) / 2
        dx, dy = _subpix(R, loc)
        return np.array([x0 + loc[0] + dx + kc - self.ref.pad(q), y0 + loc[1] + dy + kc - self.ref.pad(q)]) * q

    def search(self, feat, q: int, p: np.ndarray, thetas: Sequence[float], win: int, kind: str = "track") -> Est:
        """Best rotation and position over `thetas` x a +-win (matching px) window around p."""
        region, x0, y0 = self._window(q, p, win)
        best = Est(0.0, np.asarray(p, float).copy(), -2.0, kind)
        scores, allowed = [], None
        for th in thetas:
            R = self.score_map(region, *self.warp(feat, q, th))
            if R is None:
                scores.append(-2.0)
                continue
            if self.walk_prior:
                allowed = self._allowed(q, x0, y0, R.shape) if allowed is None else allowed
                if allowed is not None:
                    R = np.where(allowed, R, -1.0).astype(np.float32)
            _, mx, _, loc = cv2.minMaxLoc(R)
            scores.append(mx)
            if mx > best.score:
                best = Est(float(th), self._pos(q, x0, y0, loc, R), float(mx), kind)
        if len(thetas) >= 3 and best.score > -2:      # parabolic peak in rotation
            j = int(np.argmax(scores))
            if 0 < j < len(thetas) - 1:
                a, b, c = scores[j - 1], scores[j], scores[j + 1]
                d = a - 2 * b + c
                if d < 0:
                    best.theta += float(np.clip(0.5 * (a - c) / d, -0.5, 0.5)) * (thetas[j + 1] - thetas[j])
        return best

    def candidates(self, feat, thetas: Sequence[float], top: int = 4) -> list[Est]:
        """The best few (rotation, position) anywhere on the map, at 1/16, well apart."""
        q = GLOBAL_Q
        img = self.ref.floor[q]
        pad, L = self.ref.pad(q), self.L[q]
        n = img.shape[0] - 2 * pad
        m = 0 if self.walk_prior else L // 2
        x0 = max(0, pad - L + 1 - m)
        x1 = min(img.shape[1], pad + n + L - 1 + m)
        region = img[x0:x1, x0:x1]
        allowed = None
        found: list[Est] = []
        for th in thetas:
            R = self.score_map(region, *self.warp(feat, q, th))
            if R is None:
                continue
            if self.walk_prior:
                allowed = self._allowed(q, x0, x0, R.shape) if allowed is None else allowed
                if allowed is not None:
                    R = np.where(allowed, R, -1.0).astype(np.float32)
            for _ in range(2):                      # two peaks per rotation
                _, mx, _, loc = cv2.minMaxLoc(R)
                if mx <= 0:
                    break
                found.append(Est(float(th), self._pos(q, x0, x0, loc, R), float(mx), "global"))
                cv2.circle(R, loc, 3, -1.0, -1)
        found.sort(key=lambda e: -e.score)
        out: list[Est] = []
        for e in found:
            if all(np.linalg.norm(e.p - o.p) > 4 * q or abs(angdiff(e.theta, o.theta)) > deg(20) for o in out):
                out.append(e)
            if len(out) >= top:
                break
        return out


@dataclass
class Params:
    coarse_span: float = 12.0     # degrees either side of the predicted rotation
    coarse_step: float = 3.0
    coarse_win: int = 5           # 1/8 px either side of the predicted position (5 m on Haven)
    fine_win: int = 1             # 1/4 px either side of the coarse result
    global_step: float = 6.0
    global_every: int = 4         # while lost, search the whole map every n-th frame (1 s at 4 fps)


class Tracker:
    """Tracks one window of consecutive frames."""

    def __init__(self, m: Matcher, fixed_theta: float | None = None, static: bool = False,
                 params: Params | None = None):
        self.m = m
        self.fixed_theta = fixed_theta     # fixed minimap: rotation known for this round
        self.static = static               # fixed, non-centered: the map doesn't move at all
        self.P = params or Params()

    def _thetas(self, center: float, span: float, step: float) -> list[float]:
        if self.fixed_theta is not None:
            return [self.fixed_theta]
        return list(center + deg(np.arange(-span, span + 1e-6, step)))

    def _all_thetas(self) -> list[float]:
        return self._thetas(0.0, 180 - self.P.global_step / 2, self.P.global_step)

    def refine(self, feat, e: Est) -> Est:
        f = self.m.search(feat, FINE, e.p, [e.theta], self.P.fine_win, e.kind)
        if f.score < -1:
            return e
        f.theta = e.theta
        return f

    def relocate(self, feat, spawns: Sequence[np.ndarray] = ()) -> Est:
        """Anywhere on the map: spawns first (cheap), then the whole map at 1/16, confirmed at 1/8."""
        P = self.P
        best = Est(0.0, np.zeros(2), -2.0, "global")
        for sp in spawns:
            e = self.m.search(feat, COARSE, np.asarray(sp, float), self._all_thetas(), 12, "global")
            best = e if e.score > best.score else best
        if best.score < GOOD:
            for c in self.m.candidates(feat, self._all_thetas()):
                e = self.m.search(feat, COARSE, c.p, self._thetas(c.theta, P.global_step, P.coarse_step), 3, "global")
                best = e if e.score > best.score else best
        return self.refine(feat, best) if best.score >= LOST else best

    def step(self, feat, prev: Est, pred_theta: float, pred_p: np.ndarray, allow_global: bool = True) -> Est:
        P = self.P
        if self.static:
            e = self.m.search(feat, FINE, prev.p, [prev.theta], 1)
            return e if e.score > prev.score - 0.2 else prev.copy(score=e.score, kind="hold")
        e = self.m.search(feat, COARSE, pred_p, self._thetas(pred_theta, P.coarse_span, P.coarse_step), P.coarse_win)
        if e.score < OK and allow_global:
            g = self.relocate(feat)
            if g.score >= GOOD and g.score > e.score:
                return g
        return self.refine(feat, e) if e.score >= LOST else e

    def run(self, feats: Sequence, start: Est | None = None, spawns: Sequence[np.ndarray] = (),
            tries: int = 3) -> list[Est]:
        """Estimates for every frame of the window. Without a start, the best of `tries` located
        frames near the window's start seeds a forward and a backward pass."""
        n = len(feats)
        if n == 0:
            return []
        if start is None:
            cands = []
            for i in range(0, min(n, 4 * tries), 4):
                e = self.relocate(feats[i], spawns)
                cands.append((e, i))
                if e.score >= 0.65:
                    break
            start, i0 = max(cands, key=lambda c: c[0].score)
        else:
            i0 = 0
        out: list[Est | None] = [None] * n
        out[i0] = start
        self._pass(feats, out, i0, +1)
        if i0 > 0:
            self._pass(feats, out, i0, -1)
        self._rescue(feats, out)
        return out  # type: ignore[return-value]

    def _pass(self, feats, out, i0, d) -> None:
        prev = out[i0]
        vel_t, vel_p = 0.0, np.zeros(2)
        lost = 0
        i = i0 + d
        while 0 <= i < len(feats):
            # whole-map search after two weak frames in a row, then every `global_every` frames
            # (a single weak frame is left to the backward rescue pass)
            e = self.step(feats[i], prev, prev.theta + vel_t, prev.p + vel_p,
                          allow_global=lost >= 1 and (lost - 1) % self.P.global_every == 0)
            if e.score >= OK:
                good_prev = prev.score >= OK
                vel_t = 0.5 * vel_t + 0.5 * angdiff(e.theta, prev.theta) if good_prev else 0.0
                vel_p = 0.5 * vel_p + 0.5 * (e.p - prev.p) if good_prev else np.zeros(2)
                prev, lost = e, 0
            elif e.score >= LOST:
                prev, lost = e, lost + 1
                vel_t, vel_p = 0.0, np.zeros(2)
            else:
                e = prev.copy(score=e.score, kind="lost")   # unknown frame; search from the last estimate
                vel_t, vel_p = 0.0, np.zeros(2)
                lost += 1
            out[i] = e
            i += d

    def _rescue(self, feats, out) -> None:
        """Runs of weak frames are re-tracked backwards from the next confident frame; the better
        estimate per frame wins (S3's forward/backward pass, but only where it's needed)."""
        n = len(out)
        i = 0
        while i < n:
            if out[i].score >= GOOD:
                i += 1
                continue
            j = i
            while j < n and out[j].score < GOOD:
                j += 1
            if j < n:                       # weak run i..j-1, confident frame j
                prev = out[j]
                for k in range(j - 1, i - 1, -1):
                    e = self.step(feats[k], prev, prev.theta, prev.p, allow_global=False)
                    if e.score > out[k].score:
                        out[k] = e
                    if e.score >= OK:
                        prev = e
            i = j + 1


def smooth(est: Sequence[Est], k: int = 5) -> list[Est]:
    """Running median of position and (unwrapped) rotation over usable frames; unusable frames are
    filled from their neighbours."""
    n = len(est)
    if n == 0:
        return []
    ok = np.array([e.score >= LOST and e.kind != "lost" for e in est])
    P = np.array([e.p for e in est], float)
    A = np.unwrap(np.array([e.theta for e in est], float))
    idx = np.arange(n)
    if ok.sum() >= 2:
        for dim in range(2):
            P[~ok, dim] = np.interp(idx[~ok], idx[ok], P[ok, dim])
        A[~ok] = np.interp(idx[~ok], idx[ok], A[ok])
    h = k // 2
    out = []
    for j in range(n):
        lo, hi = max(0, j - h), min(n, j + h + 1)
        sel = ok[lo:hi]
        if sel.any():
            p = np.median(P[lo:hi][sel], axis=0)
            a = float(np.median(A[lo:hi][sel]))
        else:
            p, a = P[j], A[j]
        out.append(Est(a, p, est[j].score, est[j].kind if ok[j] else "interp"))
    return out

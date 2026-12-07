"""The post-match minimap job.

1. **Setup** (once per match; cached in layout.json): the minimap geometry from sampled live-round
   crops, then the map and zoom, recognised from the first round's start frames (you're in spawn)
   against every map's minimap image. No Riot data: the map comes from the minimap itself.
2. **One job per round**: decode only the round's windows of the native minimap stream (cropped to
   the ring by ffmpeg), track, smooth, read the icons, and map everything into world coordinates.
3. **Rounds in parallel** in worker processes at below-normal priority with one thread each; every
   worker checks the pause signal once per frame, so post-match work stops while a match is live.

`MinimapJob` takes rounds as they become final, so the orchestrator (and `replay`) can submit a
round as soon as the HUD pass has passed its end, overlapping the HUD pass and the tracking.
"""

from __future__ import annotations

import math
import os
import time
from concurrent.futures import Future, ProcessPoolExecutor
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import numpy as np

from ...core import priority
from ...core.pause import PauseSignal
from ...gamedata import maps as gm
from . import geometry as G
from . import icons as I
from .reference import MapRef
from .tracker import GOOD, LOST, Est, Matcher, Tracker, smooth
from .windows import RoundPlan

# The minimap shows a position about half a second after Riot's data records it there: on the
# v0.1 match the error at kill moments is smallest with the minimap read 0.5 s later. Positions
# are reported at frame time minus this lag. (Fitted on development data only.)
LAG_S = 0.0
NEW_MATCH_GAP_S = 120.0       # a gap this long between rounds means a new match (new map)
ZOOMS_REF = tuple(round(0.26 + 0.02 * i, 3) for i in range(17))   # minimap px per image px at 1080p


@dataclass
class Setup:
    """Everything a round job needs (picklable)."""
    files: list[str]
    fps: int
    t0: float                         # events-clock time of the recording's frame 0
    crop: tuple[int, int, int, int]   # x, y, w, h of the ring's box in the minimap stream
    geo: dict                         # Geometry, relative to the crop
    map_uuid: str
    k: float                          # crop px per map-image px
    rotating: bool | None
    lag_s: float = LAG_S


@dataclass
class RoundResult:
    round: int
    frames: list[dict] = field(default_factory=list)
    seconds: float = 0.0
    decode_s: float = 0.0
    n: int = 0


def default_workers() -> int:
    return max(1, min(priority.POSTMATCH_WORKERS, (os.cpu_count() or 2) - 1))


# -- worker side -----------------------------------------------------------------------------------
_PAUSE: PauseSignal | None = None


def _init_worker(pause: PauseSignal | None) -> None:
    global _PAUSE
    _PAUSE = pause
    priority.lower_this_process()
    priority.cap_threads(1)
    import cv2

    cv2.setNumThreads(1)


@lru_cache(maxsize=4)
def _map(uuid: str) -> tuple[gm.MapInfo, MapRef]:
    info = next(m for m in gm.load_maps(offline=True) if m.uuid == uuid)
    return info, MapRef.load(info, offline=True)


def _checkpoint() -> None:
    if _PAUSE is not None:
        _PAUSE.checkpoint()


def track_round(setup: Setup, plan: RoundPlan) -> RoundResult:
    """Worker: track one round's windows (also callable in-process)."""
    from ..sources import Recording, stream_frames

    t_start = time.perf_counter()
    info, ref = _map(setup.map_uuid)
    geo = G.Geometry.from_json(setup.geo)
    rec = Recording([Path(f) for f in setup.files], (0, 0), setup.t0, None, setup.fps)
    crop_wh = (setup.crop[3], setup.crop[2])
    masks = G.Masks(geo, crop_wh)
    kern = I.IconKernels(geo.radius)
    m = Matcher(ref, geo, setup.k)
    spawns = [np.array(s) for s in info.spawns()]
    res = RoundResult(plan.round)
    decode = 0.0
    prev_end: tuple[float, Est] | None = None
    fixed_theta = None
    for a, b in plan.windows:
        idx, crops, feats = [], [], []
        t_dec = time.perf_counter()
        for i, f in stream_frames(rec, "minimap", a - setup.t0, b - setup.t0, crop=setup.crop):
            _checkpoint()
            idx.append(i)
            crops.append(f)
            feats.append(G.features(f, masks))
        decode += time.perf_counter() - t_dec
        if not feats:
            continue
        tr = Tracker(m, fixed_theta=fixed_theta, static=not geo.map_moves)
        start = None
        if prev_end is not None and a - prev_end[0] <= 2.0 and prev_end[1].score >= GOOD:
            start = prev_end[1]
        near_spawn = abs(a - plan.start) < 1.5
        est = tr.run(feats, start=start, spawns=spawns if near_spawn else ())
        if setup.rotating is False and fixed_theta is None:
            good = [e.theta for e in est if e.score >= GOOD]
            if good:
                fixed_theta = float(np.angle(np.mean(np.exp(1j * np.array(good)))))
        est = smooth(est)
        prev_end = (idx[-1] / setup.fps + setup.t0, est[-1])
        for i, f, e in zip(idx, crops, est, strict=True):
            _checkpoint()
            res.frames.append(_frame(i, f, e, setup, geo, info, kern))
    res.n = len(res.frames)
    res.decode_s = round(decode, 2)
    res.seconds = round(time.perf_counter() - t_start, 2)
    return res


def _frame(i: int, crop: np.ndarray, e: Est, setup: Setup, geo: G.Geometry, info: gm.MapInfo,
           kern: I.IconKernels) -> dict:
    t = setup.t0 + i / setup.fps - setup.lag_s
    teams = ("ally", "enemy") if geo.centered else ("ally", "enemy", "me")
    icons = I.detect(crop, geo, teams, kern) if e.score >= LOST else []
    me = e.p
    facing = -math.pi / 2 - e.theta if setup.rotating is not False else None
    if not geo.centered:
        mine = max((ic for ic in icons if ic.team == "me"), key=lambda ic: ic.score, default=None)
        me = I.to_map(mine.xy, geo, setup.k, e.theta, e.p) if mine else None
        if setup.rotating is False:
            facing = I.heading_to_map(mine.heading, e.theta) if mine and mine.heading is not None else None
    out = {"i": i, "t": round(t, 3), "score": round(e.score, 3), "kind": e.kind,
           "theta": round(e.theta, 4), "p": [round(float(e.p[0]), 1), round(float(e.p[1]), 1)]}
    if me is not None and e.score >= LOST:
        wx, wy = info.img_to_world(float(me[0]), float(me[1]))
        out["me"] = {"img": [round(float(me[0]), 1), round(float(me[1]), 1)],
                     "world_m": [round(wx / 100, 2), round(wy / 100, 2)],
                     "callout": info.nearest_callout(float(me[0]), float(me[1]))}
        if facing is not None:
            out["me"]["facing_img"] = round(facing, 3)
            out["me"]["view_rad"] = round(info.img_to_facing(facing) % (2 * math.pi), 3)
    for team in ("ally", "enemy"):
        pts = []
        for ic in icons:
            if ic.team != team:
                continue
            g = I.to_map(ic.xy, geo, setup.k, e.theta, e.p)
            d = {"img": [round(float(g[0]), 1), round(float(g[1]), 1)], "score": round(ic.score, 2)}
            if ic.heading is not None:
                d["facing_img"] = round(I.heading_to_map(ic.heading, e.theta), 3)
            pts.append(d)
        if pts:
            out[team] = pts
    return out


# -- setup -----------------------------------------------------------------------------------------
def ring_crop(geo: G.Geometry, stream_wh: tuple[int, int], margin: float = 4.0) -> tuple[tuple[int, int, int, int], G.Geometry]:
    """The ring's bounding box (even, inside the stream) and the geometry relative to it."""
    W, H = stream_wh
    cx, cy = geo.center
    r = geo.radius + margin
    x0, y0 = max(0, int(cx - r)) & ~1, max(0, int(cy - r)) & ~1
    x1, y1 = min(W, int(math.ceil(cx + r))), min(H, int(math.ceil(cy + r)))
    w, h = (x1 - x0) & ~1, (y1 - y0) & ~1
    ih = (geo.icon_home[0] - x0, geo.icon_home[1] - y0) if geo.icon_home else None
    rel = G.Geometry((cx - x0, cy - y0), geo.radius, geo.centered, geo.map_moves, geo.rotating, ih,
                     geo.confidence, dict(geo.notes))
    return (x0, y0, w, h), rel


def _stage1_task(uuid: str, zooms: list[float], frames: list, geo_json: dict, px_per_ref: float) -> list[tuple[float, float]]:
    """Worker: (score, zoom) of one map for the first recognition stage."""
    from .tracker import deg

    try:
        _, ref = _map(uuid)
    except Exception:  # noqa: BLE001 - no image (offline, removed map): skip it
        return []
    geo = G.Geometry.from_json(geo_json)
    th = list(deg(np.arange(0, 360, 10)))
    out = []
    for z in zooms:
        _checkpoint()
        m = Matcher(ref, geo, z * px_per_ref)
        vals = []
        for f in frames:
            c = m.candidates(f, th, top=1)
            vals.append(c[0].score if c else -1.0)
        out.append((float(np.mean(vals)) if vals else -2.0, z))
    return out


def recognise_map(feats_by_frame: list, geo: G.Geometry, px_per_ref: float, maps: list[gm.MapInfo],
                  zoom_hint: dict | None = None, top: int = 3, log=None, pool=None) -> dict:
    """The map and zoom that best explain early live-round frames. Every (map, zoom) is scored by
    the mean over a few frames of the best whole-map match at 1/16; the best few are re-scored at
    1/8 on more frames and a finer zoom grid. Returns {"map": uuid, "name", "k", "zoom_ref",
    "score", "ranking"}."""
    def zooms_for(info: gm.MapInfo) -> list[float]:
        z = set()
        if zoom_hint:
            if info.uuid in (zoom_hint.get("by_map") or {}):
                z0 = zoom_hint["by_map"][info.uuid]
                z.update(round(z0 * f, 4) for f in (0.97, 1.0, 1.03))
            else:
                # Another map's zoom: the minimap may keep its scale per metre or per map-image
                # pixel (unknown until two maps are measured), so try around both.
                if zoom_hint.get("world"):
                    z0 = zoom_hint["world"] / info.px_per_m
                    z.update(round(z0 * f, 4) for f in (0.94, 0.97, 1.0, 1.03, 1.06))
                if zoom_hint.get("by_map"):
                    z0 = float(np.median(list(zoom_hint["by_map"].values())))
                    z.update(round(z0 * f, 4) for f in (0.97, 1.0, 1.03))
        return sorted(z) or list(ZOOMS_REF[::2])

    def score(ref, zoom, frames) -> float:
        """Mean relocation score (whole map, confirmed at 1/8 and refined at 1/4)."""
        tr = Tracker(Matcher(ref, geo, zoom * px_per_ref))
        vals = [tr.relocate(f).score for f in frames]
        return float(np.mean(vals)) if vals else -2.0

    coarse_frames = feats_by_frame[:: max(1, len(feats_by_frame) // 3)][:3]
    fine_frames = feats_by_frame[::2]
    for info in maps:                      # make sure every image is cached before workers read it
        try:
            gm.minimap_png(info)
        except Exception:  # noqa: BLE001
            pass
    if pool is not None:
        futs = {info.uuid: pool.submit(_stage1_task, info.uuid, zooms_for(info), coarse_frames, geo.to_json(), px_per_ref)
                for info in maps}
        by_map = {u: f.result() for u, f in futs.items()}
    else:
        by_map = {info.uuid: _stage1_task(info.uuid, zooms_for(info), coarse_frames, geo.to_json(), px_per_ref)
                  for info in maps}
    stage1 = []
    for info in maps:
        for sc, z in by_map.get(info.uuid, []):
            stage1.append((sc, info, None, z))
    stage1.sort(key=lambda r: -r[0])
    best = None
    seen = set()
    for s1, info, _, z in stage1:
        if len(seen) >= top:
            break
        if (info.uuid, z) in seen:
            continue
        seen.add((info.uuid, z))
        ref = _map(info.uuid)[1]
        step = 0.02 if not zoom_hint else 0.01
        for dz in (-step, 0.0, step):
            s = score(ref, z + dz, fine_frames)
            if best is None or s > best[0]:
                best = (s, info, z + dz)
    if best is None:
        raise RuntimeError("no map images available")
    s, info, z = best
    # final zoom polish around the winner
    ref = _map(info.uuid)[1]
    s = score(ref, z, feats_by_frame)
    for dz in (-0.01, -0.005, 0.005, 0.01):
        s2 = score(ref, z + dz, feats_by_frame)
        if s2 > s:
            s, z = s2, z + dz
    return {"map": info.uuid, "name": info.name, "k": z * px_per_ref, "zoom_ref": round(z, 4), "score": round(s, 3),
            "ranking": [(r[1].name, round(r[3], 3), round(r[0], 3)) for r in stage1[:5]]}


class _Segment:
    """Rounds of one match (one map): they share a setup."""

    def __init__(self) -> None:
        self.plans: list[RoundPlan] = []
        self.setup: Setup | None = None
        self.started = False
        self.future: Future | None = None

    @property
    def live_s(self) -> float:
        return sum(p.end - p.start for p in self.plans)


class MinimapJob:
    """Collects round plans; each match segment is set up on a background thread once its first
    round is in (so the HUD pass never waits), then its rounds run in parallel worker processes."""

    MIN_SETUP_LIVE_S = 40.0

    def __init__(self, rec, layout, pause: PauseSignal | None = None, workers: int | None = None,
                 maps: list[gm.MapInfo] | None = None, cache: dict | None = None, map_uuid: str | None = None,
                 ff=None, log=None):
        import threading
        from concurrent.futures import ThreadPoolExecutor

        self.rec, self.layout = rec, layout
        self.pause = pause
        self.workers = default_workers() if workers is None else workers
        self.maps = maps
        self.cache = cache if cache is not None else {}
        self.forced_map = map_uuid
        self.ff = ff
        self.log = log or (lambda *_: None)
        self.futures: list[tuple[RoundPlan, Future]] = []
        self.results: list[RoundResult] = []
        self.setups: list[dict] = []          # one per match segment
        self.segments: list[_Segment] = []
        self._last_end: float | None = None
        self._pool: ProcessPoolExecutor | None = None
        self._lock = threading.Lock()
        self._setup_exec = ThreadPoolExecutor(1, thread_name_prefix="minimap-setup")
        self.timing = {"setup_s": 0.0}
        self.stream_wh: tuple[int, int] | None = None
        self.errors: list[str] = []

    # -- public
    def add(self, plan: RoundPlan) -> None:
        with self._lock:
            if not self.segments or (self._last_end is not None and plan.start - self._last_end > NEW_MATCH_GAP_S):
                self.segments.append(_Segment())
            self._last_end = plan.end
            seg = self.segments[-1]
            if seg.setup is not None:
                self._submit(seg.setup, plan)
                return
            seg.plans.append(plan)
            if not seg.started and seg.live_s >= self.MIN_SETUP_LIVE_S:
                self._start(seg)

    def finish(self) -> dict:
        with self._lock:
            for seg in self.segments:
                if not seg.started and seg.plans:
                    self._start(seg)
        for seg in self.segments:
            if seg.future is not None:
                try:
                    seg.future.result()
                except Exception as e:  # noqa: BLE001 - a failed setup loses that match's minimap, not the run
                    self.errors.append(f"setup: {type(e).__name__}: {e}")
        self._setup_exec.shutdown()
        for plan, fut in self.futures:
            try:
                self.results.append(fut.result())
            except Exception as e:  # noqa: BLE001
                self.errors.append(f"round {plan.round}: {type(e).__name__}: {e}")
        if self._pool is not None:
            self._pool.shutdown()
        self.results.sort(key=lambda r: r.round)
        rotating = G.rotating_from_thetas([[f["theta"] for f in r.frames if f["score"] >= GOOD] for r in self.results])
        if rotating is not None:
            self.cache["rotating"] = rotating
        return {"setups": self.setups, "rotating": rotating, "errors": self.errors,
                "rounds": [{"round": r.round, "frames": r.n, "seconds": r.seconds, "decode_s": r.decode_s}
                           for r in self.results],
                "frames": [f for r in self.results for f in r.frames], "timing": self.timing,
                "cache": self.cache}

    # -- internals
    def _start(self, seg: _Segment) -> None:
        seg.started = True
        seg.future = self._setup_exec.submit(self._run_setup, seg)

    def _run_setup(self, seg: _Segment) -> None:
        if self.pause is not None:
            self.pause.checkpoint()
        with self._lock:
            plans = list(seg.plans)
        setup = self._make_setup(plans)
        with self._lock:
            seg.setup = setup
            pend, seg.plans = seg.plans, []
            for p in pend:
                self._submit(setup, p)

    def _pool_get(self) -> ProcessPoolExecutor | None:
        if self.workers <= 0:
            return None
        if self._pool is None:
            import multiprocessing as mp

            self._pool = ProcessPoolExecutor(self.workers, mp_context=mp.get_context("spawn"),
                                             initializer=_init_worker, initargs=(self.pause,))
        return self._pool

    def _submit(self, setup: Setup, plan: RoundPlan) -> None:
        pool = self._pool_get()
        f: Future
        if pool is None:
            global _PAUSE
            _PAUSE = self.pause
            f = Future()
            try:
                f.set_result(track_round(setup, plan))
            except Exception as e:  # noqa: BLE001
                f.set_exception(e)
        else:
            f = pool.submit(track_round, setup, plan)
        self.futures.append((plan, f))

    def _sample(self, plans: list[RoundPlan], per_round_s: float = 25.0, step: int = 4) -> list[np.ndarray]:
        from ..sources import stream_frames

        out = []
        for p in plans[:6]:
            a = p.start + 1.0
            b = min(p.end, a + per_round_s)
            for i, f in stream_frames(self.rec, "minimap", a - self.rec.t0, b - self.rec.t0, ff=self.ff):
                if self.pause is not None:
                    self.pause.checkpoint()
                if i % step == 0:
                    out.append(f)
        return out

    def _make_setup(self, plans: list[RoundPlan]) -> Setup:
        t0 = time.perf_counter()
        from ..sources import probe_video_streams, stream_frames
        from ...core import ffmpeg as ffm

        ff = self.ff or ffm.resolve()
        if self.stream_wh is None:
            st = probe_video_streams(ff.ffprobe, self.rec.files[0])
            mm = next(s for s in st if (s.get("tags") or {}).get("title") == "minimap")
            self.stream_wh = (int(mm["width"]), int(mm["height"]))
        px_per_ref = self.layout.px_per_ref      # the minimap's size is its own setting, not the HUD scale
        geo = None
        cached = self.cache.get("geometry")
        if cached:
            geo = G.Geometry.from_json(cached).scaled(px_per_ref)
        if geo is None:
            geo = G.detect(self._sample(plans))
            self.cache["geometry"] = geo.scaled(1 / px_per_ref).to_json()
        crop, rel = ring_crop(geo, self.stream_wh)
        maps = self.maps if self.maps is not None else [m for m in gm.load_maps() if m.playable]
        # Early live-round frames (the buy menu hides the minimap until the barriers drop).
        masks = G.Masks(rel, (crop[3], crop[2]))
        feats = []
        for p in plans[:2]:
            a = p.start + 4.0 - self.rec.t0
            b = min(p.end, p.start + 30.0) - self.rec.t0
            for i, f in stream_frames(self.rec, "minimap", a, b, crop=crop, ff=ff):
                if self.pause is not None:
                    self.pause.checkpoint()
                if i % 6 == 0:
                    feats.append(G.features(f, masks))
        feats = feats[:16]
        zoom_hint = self.cache.get("zoom")
        if self.forced_map:
            maps = [m for m in maps if m.uuid == self.forced_map]
        mres = recognise_map(feats, rel, px_per_ref, maps, zoom_hint, log=self.log, pool=self._pool_get())
        z = self.cache.setdefault("zoom", {"by_map": {}, "world": None})
        z["by_map"][mres["map"]] = mres["zoom_ref"]
        info = next(m for m in maps if m.uuid == mres["map"])
        z["world"] = round(mres["zoom_ref"] * info.px_per_m, 4) if z["world"] is None else z["world"]
        setup = Setup([str(f) for f in self.rec.files], self.rec.fps, self.rec.t0, crop, rel.to_json(),
                      mres["map"], mres["k"], self.cache.get("rotating"))
        self.setups.append({"from_round": plans[0].round, "map": mres, "geometry": rel.to_json(), "crop": list(crop),
                            "seconds": round(time.perf_counter() - t0, 2)})
        self.timing["setup_s"] += time.perf_counter() - t0
        self.log(f"minimap setup: {mres['name']} zoom {mres['zoom_ref']} score {mres['score']} "
                 f"({time.perf_counter() - t0:.1f} s)")
        return setup


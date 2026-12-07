"""Minimap (Phase 3b) on synthetic minimaps: every mode, icons, map recognition, windows, the
post-match job and pausing. No game, no network: maps are procedural (tests/minimap_synth.py)."""

from __future__ import annotations

import json
import math
import subprocess
import threading
import time

import cv2
import numpy as np
import pytest

import minimap_synth as S
from valcoach.clipper.moments import windows as moment_windows
from valcoach.core import ffmpeg as ffm
from valcoach.core.gate import Gate, State
from valcoach.core.pause import PauseSignal, follow_gate
from valcoach.events.analyze import merge
from valcoach.events.model import Event, MatchEvents
from valcoach.gamedata import maps as gm
from valcoach.hud.layout import Layout
from valcoach.hud.minimap import geometry as G
from valcoach.hud.minimap import icons as I
from valcoach.hud.minimap import windows as W
from valcoach.hud.minimap.reference import MapRef
from valcoach.hud.minimap.run import MinimapJob, recognise_map, ring_crop
from valcoach.hud.minimap.tracker import Matcher, Tracker, angdiff, smooth
from valcoach.hud.sources import Recording, stream_frames

SHAPE, C, R, K = (300, 280), (140.0, 150.0), 110.0, 0.25


@pytest.fixture(scope="module")
def synth():
    info, floor = S.make_map(1)
    return info, floor, MapRef.from_floor(info, floor.astype(np.float32) / 255)


def scene(floor, mode: str, n: int = 32, seed: int = 2):
    """Frames and truth (theta, p, your map position, your facing in map coordinates)."""
    rot, cen = mode.startswith("rotating"), mode.endswith("centered")
    path = S.walk(floor, n, seed=seed)
    anchor = np.array(path[0]) + (60, -40)
    frames, truth = [], []
    for j, g in enumerate(path):
        th = 0.3 + (0.09 * j if rot else 0.0)
        face = (-math.pi / 2 - th) if rot else 1.0 + 0.05 * j
        p = g if cen else tuple(anchor)
        icon = None
        if not cen:
            ct, st = math.cos(th), math.sin(th)
            icon = (C[0] + K * (ct * (g[0] - p[0]) - st * (g[1] - p[1])), C[1] + K * (st * (g[0] - p[0]) + ct * (g[1] - p[1])))
        frames.append(S.render(floor, SHAPE, C, R, K, th, p, icon=icon, my_heading=face + th, seed=j))
        truth.append((th, np.array(p, float), np.array(g, float), face))
    return frames, truth


# -- geometry ---------------------------------------------------------------------------------------
def test_geometry_finds_the_ring_and_a_centered_moving_map(synth):
    _, floor, _ = synth
    frames, _ = scene(floor, "rotating-centered", 30)
    geo = G.detect(frames)
    assert geo.centered and geo.map_moves
    assert math.dist(geo.center, C) < 2.0 and abs(geo.radius - R) < 5.0


def test_geometry_finds_a_fixed_free_map(synth):
    _, floor, _ = synth
    frames, _ = scene(floor, "fixed-free", 30)
    geo = G.detect(frames)
    assert not geo.centered and not geo.map_moves


def test_geometry_round_trips_and_scales():
    geo = G.Geometry((10.0, 20.0), 30.0, True, True, False, (11.0, 21.0), 0.5, {"x": 1})
    back = G.Geometry.from_json(json.loads(json.dumps(geo.to_json())))
    assert back == geo and back.mode == "fixed-centered"
    assert geo.scaled(2.0).center == (20.0, 40.0) and geo.scaled(2.0).radius == 60.0


def test_rotation_spread_tells_rotating_from_fixed():
    rng = np.random.default_rng(0)
    assert G.rotating_from_thetas([rng.uniform(-3, 3, 40)]) is True
    assert G.rotating_from_thetas([np.full(40, 1.2) + rng.normal(0, 0.01, 40)]) is False
    assert G.rotating_from_thetas([[0.1, 0.2]]) is None


# -- tracker: every mode ---------------------------------------------------------------------------
@pytest.mark.parametrize("mode", ["rotating-centered", "fixed-centered", "fixed-free", "rotating-free"])
def test_tracker_follows_every_minimap_mode(synth, mode):
    info, floor, ref = synth
    frames, truth = scene(floor, mode)
    centered = mode.endswith("centered")
    geo = G.Geometry(C, R - 2, centered, mode != "fixed-free")
    masks = G.Masks(geo, SHAPE)
    feats = [G.features(f, masks) for f in frames]
    tr = Tracker(Matcher(ref, geo, K), static=not geo.map_moves)
    est = smooth(tr.run(feats))
    pos_err, face_err = [], []
    for f, e, (th, p, g, face) in zip(frames, est, truth, strict=True):
        mine = max((ic for ic in I.detect(f, geo, ("me",)) if ic.team == "me"), key=lambda ic: ic.score, default=None)
        me = e.p if centered else I.to_map(mine.xy, geo, K, e.theta, e.p)
        if mode.startswith("rotating"):
            facing = -math.pi / 2 - e.theta                               # the map turns with you
        else:
            facing = I.heading_to_map(mine.heading, e.theta) if mine and mine.heading is not None else None
        pos_err.append(np.linalg.norm(me - g) / info.px_per_m)
        if facing is not None:
            face_err.append(abs(math.degrees(angdiff(facing, face))))
    assert np.median(pos_err) < 0.6 and max(pos_err) < 2.0          # metres
    assert len(face_err) >= 0.75 * len(frames) and np.median(face_err) < 8.0


def test_tracker_relocates_after_a_jump(synth):
    """A teleport (or a lost stretch) is found again by the whole-map search."""
    _, floor, ref = synth
    a, ta = scene(floor, "rotating-centered", 12, seed=3)
    b, tb = scene(floor, "rotating-centered", 12, seed=9)
    geo = G.Geometry(C, R - 2, True, True)
    masks = G.Masks(geo, SHAPE)
    est = Tracker(Matcher(ref, geo, K)).run([G.features(f, masks) for f in a + b])
    late = [np.linalg.norm(e.p - t[1]) for e, t in zip(est[16:], tb[4:], strict=True)]
    assert np.median(late) < 8.0                                       # image px


# -- icons -----------------------------------------------------------------------------------------
def test_icons_by_ring_centre_split_touching_icons_and_read_headings(synth):
    _, floor, _ = synth
    p = S.walk(floor, 1, seed=4)[0]
    allies = [((p[0] + 120, p[1] + 10), 0.0), ((p[0] + 120, p[1] + 90), math.pi / 2),   # 20 px apart on screen
              ((p[0] - 150, p[1] - 60), -2.0)]
    img = S.render(floor, SHAPE, C, R, K, 0.0, p, allies=allies)
    geo = G.Geometry(C, R - 2, True, True)
    found = [ic for ic in I.detect(img, geo, ("ally",)) if ic.team == "ally"]
    assert len(found) == 3
    for g, face in allies:
        o = (C[0] + K * (g[0] - p[0]), C[1] + K * (g[1] - p[1]))
        ic = min(found, key=lambda ic: math.dist(ic.xy, o))
        assert math.dist(ic.xy, o) < 1.5
        assert abs(math.degrees(angdiff(ic.heading, face))) < 20
        assert np.linalg.norm(I.to_map(ic.xy, geo, K, 0.0, np.array(p)) - g) < 6


# -- map recognition --------------------------------------------------------------------------------
def test_recognise_map_finds_the_map_and_zoom(synth, tmp_path):
    maps = [S.make_map(s, f"M{s}") for s in (5, 6, 7)]
    gm_dir = gm.cache_dir()
    S.save_map(gm_dir, maps)
    info, floor = maps[1]
    frames, _ = scene(floor, "rotating-centered", 6, seed=1)
    geo = G.Geometry(C, R - 2, True, True)
    masks = G.Masks(geo, SHAPE)
    feats = [G.features(f, masks) for f in frames]
    res = recognise_map(feats, geo, 1.0, [m for m, _ in maps], zoom_hint={"by_map": {}, "world": K * info.px_per_m})
    assert res["map"] == info.uuid and abs(res["zoom_ref"] - K) / K < 0.03


# -- windows and moments ---------------------------------------------------------------------------
def _events(*evs) -> MatchEvents:
    m = MatchEvents()
    for kind, t in evs:
        m.add(Event(kind, t))
    return m


def test_moment_windows_merge():
    assert moment_windows([Event("my_kill", 50), Event("my_kill", 60), Event("plant", 70)]) == [(30.0, 64.0)]
    assert moment_windows([Event("round_start", 0), Event("my_death", 100)]) == [(0.0, 8.0), (80.0, 104.0)]


def test_round_plan_windows_stay_inside_live_alive_time():
    ev = _events(("round_start", 100), ("my_kill", 130), ("my_death", 150), ("round_end", 170),
                 ("round_start", 220), ("round_end", 300))
    plans = W.plan(ev)
    assert [p.round for p in plans] == [1, 2]
    p1, p2 = plans
    assert p1.windows == [(100.0, 108.0), (110.0, 150.0)]           # start window; kill+death windows end at death
    assert p2.windows == [(220.0, 228.0), (288.0, 300.0)]           # opening and the round's end
    full = W.plan(ev, full=True)
    assert full[0].windows == [(100.0, 150.0)] and full[1].windows == [(220.0, 300.0)]


def test_revive_reopens_the_alive_time_and_missing_end_is_capped():
    ev = _events(("round_start", 0), ("my_death", 30), ("revive", 40), ("my_kill", 50))
    (p,) = W.plan(ev, full=True)
    assert p.end == W.ROUND_MAX_S and p.windows == [(0.0, 30.0), (40.0, W.ROUND_MAX_S)]


# -- pause -----------------------------------------------------------------------------------------
def test_pause_signal_blocks_until_resumed_and_follows_the_gate():
    sig = PauseSignal()
    g = Gate()
    cb = follow_gate(sig, g)
    assert not sig.paused
    g.set(State.LIVE)
    assert sig.paused and sig.checkpoint(timeout=0.05) is False
    threading.Timer(0.1, lambda: g.set(State.POST_MATCH)).start()
    t0 = time.perf_counter()
    assert sig.checkpoint(timeout=5) is True and time.perf_counter() - t0 >= 0.05
    assert 0.05 <= sig.paused_s < 5 and not sig.paused          # wall time paused, counted once
    g.unsubscribe(cb)
    g.set(State.LIVE)
    assert not sig.paused


# -- archives and the job --------------------------------------------------------------------------
@pytest.fixture(scope="module")
def ff():
    try:
        f = ffm.resolve()
    except ffm.FFmpegMissing:
        pytest.skip("ffmpeg not installed")
    if f.ffprobe is None:
        pytest.skip("ffprobe not installed")
    return f


def _encode(ff, frames, path):
    H, W_ = frames[0].shape[:2]
    p = subprocess.Popen([str(ff.ffmpeg), "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24",
                          "-s", f"{W_}x{H}", "-r", "4", "-i", "-", "-c:v", "libx264", "-crf", "4", "-g", "4", "-pix_fmt", "yuv444p",
                          "-metadata:s:v:0", "title=minimap", str(path)], stdin=subprocess.PIPE)
    p.communicate(b"".join(f.tobytes() for f in frames))
    assert p.returncode == 0


def test_stream_frames_is_frame_exact_across_files(ff, tmp_path):
    frames = [np.full((40, 48, 3), 6 * i, np.uint8) for i in range(30)]
    _encode(ff, frames[:13], tmp_path / "hud_01_000.mkv")
    _encode(ff, frames[13:], tmp_path / "hud_01_001.mkv")
    rec = Recording([tmp_path / "hud_01_000.mkv", tmp_path / "hud_01_001.mkv"], (48, 72))
    got = list(stream_frames(rec, "minimap", 2.75, 4.0, ff=ff))           # frames 11..15, across the boundary
    assert [i for i, _ in got] == [11, 12, 13, 14, 15]
    assert [round(float(f.mean()) / 6) for _, f in got] == [11, 12, 13, 14, 15]
    crop = list(stream_frames(rec, "minimap", 0, 0.5, crop=(2, 4, 10, 8), ff=ff))
    assert crop[0][1].shape == (8, 10, 3) and len(crop) == 2


def test_minimap_job_tracks_windows_in_workers_and_pauses(ff, tmp_path, synth):
    info, floor, _ = synth
    S.save_map(gm.cache_dir(), [(info, floor)])
    frames, truth = scene(floor, "rotating-centered", 48, seed=5)
    pad = np.zeros((400, 320, 3), np.uint8)                                # the minimap stream is bigger than the ring
    stream = []
    for f in frames:
        q = pad.copy()
        q[20:20 + SHAPE[0], 10:10 + SHAPE[1]] = f
        stream.append(q)
    _encode(ff, stream, tmp_path / "hud_01_000.mkv")
    rec = Recording([tmp_path / "hud_01_000.mkv"], (320, 180), t0=100.0)
    geo_ref = G.Geometry((C[0] + 10, C[1] + 20), R - 2, True, True)
    cache = {"geometry": geo_ref.to_json(), "zoom": {"by_map": {info.uuid: K}, "world": K * info.px_per_m}}
    sig = PauseSignal()
    sig.pause()
    lay = Layout((320, 180), (0, 0, 320, 180))                             # 180 px high: 1/6 of reference px
    cache["geometry"] = geo_ref.scaled(1 / lay.px_per_ref).to_json()
    cache["zoom"]["by_map"][info.uuid] = K / lay.px_per_ref
    job = MinimapJob(rec, lay, pause=sig, workers=1, maps=[info], cache=cache, ff=ff)
    out = {}
    plans = [W.RoundPlan(1, 100.0, 112.0, [(100.0, 106.0), (107.0, 112.0)])]
    def work():
        for p in plans:
            job.add(p)
        out.update(job.finish())

    t = threading.Thread(target=work)
    t.start()
    time.sleep(3.0)
    assert t.is_alive()                                                    # paused: setup and the round wait
    sig.resume()
    t.join(120)
    assert not t.is_alive() and not out["errors"], out.get("errors")
    (s,) = out["setups"]
    assert s["map"]["map"] == info.uuid
    idx = [f["i"] for f in out["frames"]]
    assert idx == list(range(0, 24)) + list(range(28, 48))                 # only the windows
    errs = [math.dist(f["me"]["img"], truth[f["i"]][2]) / info.px_per_m for f in out["frames"] if "me" in f]
    assert len(errs) >= 40 and np.median(errs) < 0.6
    f0 = out["frames"][0]
    assert f0["t"] == 100.0 and f0["me"]["callout"]


def test_ring_crop_is_even_and_inside_the_stream():
    geo = G.Geometry((150.3, 160.7), 100.0, True, True, icon_home=(150.0, 161.0))
    crop, rel = ring_crop(geo, (300, 400))
    x, y, w, h = crop
    assert x % 2 == 0 and y % 2 == 0 and w % 2 == 0 and h % 2 == 0 and x + w <= 300 and y + h <= 400
    assert math.isclose(rel.center[0] + x, 150.3) and math.isclose(rel.center[1] + y, 160.7)


# -- gamedata, layout, merge -----------------------------------------------------------------------
def test_map_transforms_round_trip(synth):
    info, _, _ = synth
    u, v = info.world_to_img(1234.0, -567.0)
    assert np.allclose(info.img_to_world(u, v), (1234.0, -567.0))
    for a in (0.3, 2.0, -1.4):
        assert abs(angdiff(info.img_to_facing(info.facing_to_img(a)), a)) < 1e-9
    assert info.playable and len(info.spawns()) == 2 and info.nearest_callout(*info.spawns()[0]).endswith("Spawn")


def test_maps_load_from_the_cache_offline(synth):
    info, floor, _ = synth
    S.save_map(gm.cache_dir(), [(info, floor)])
    maps = gm.load_maps(offline=True)
    assert gm.find(maps, info.name).uuid == info.uuid and gm.find(maps, info.map_url).uuid == info.uuid
    assert gm.minimap_png(info, offline=True).exists()
    other = gm.MapInfo("x", "X", "/x", "https://example.invalid/x.png", 1e-4, -1e-4, 0.5, 0.5)
    with pytest.raises(FileNotFoundError):
        gm.minimap_png(other, offline=True)
    assert MapRef.load(info, offline=True).walk[8].any()


def test_layout_keeps_the_minimap_setup():
    lay = Layout((2560, 1440), (0, 0, 2560, 1440), minimap={"geometry": {"radius": 208}, "rotating": True})
    assert Layout.from_json(json.loads(json.dumps(lay.to_json()))).minimap == lay.minimap
    assert Layout.from_json({"screen": [1, 1], "area": [0, 0, 1, 1]}).minimap == {}


def test_merge_puts_positions_into_ticks_and_kill_events():
    ev = MatchEvents([Event("my_kill", 10.1), Event("my_death", 50.0)], [{"t": 10.0}, {"t": 11.0}, {"t": 30.0}])
    mm = {"frames": [{"t": 10.0, "me": {"world_m": [1.0, 2.0], "callout": "A Main", "view_rad": 0.5}, "ally": [{}]},
                     {"t": 11.25, "me": {"world_m": [1.5, 2.0], "callout": "A Main"}}]}
    merge(ev, mm)
    assert ev.ticks[0]["my_pos"] == [1.0, 2.0] and ev.ticks[0]["my_facing"] == 0.5 and ev.ticks[0]["allies_seen"] == 1
    assert ev.ticks[1]["my_pos"] == [1.5, 2.0] and "my_pos" not in ev.ticks[2]
    assert ev.events[0].data["my_callout"] == "A Main" and "my_pos" not in ev.events[1].data


def test_icon_kernels_scale_with_the_ring():
    small, big = I.IconKernels(104.0), I.IconKernels(277.0)
    assert big.ring.shape[0] > small.ring.shape[0] and math.isclose(small.ring.sum(), 1.0, rel_tol=1e-5)
    hsv = cv2.cvtColor(np.uint8([[S.TEAL, S.YELLOW]]), cv2.COLOR_BGR2HSV)
    assert I.team_mask(hsv, "ally")[0, 0] and I.team_mask(hsv, "me")[0, 1] and not I.team_mask(hsv, "ally")[0, 1]

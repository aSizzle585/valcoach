"""Synthetic minimaps for tests: a procedural map (no game images) rendered the way the game draws
its minimap, in any of the four modes.

- `make_map(seed)`: a 1024-px floor image of rooms and corridors plus a MapInfo with two spawns.
- `render(...)`: one minimap crop: grey floor inside a ring, coloured see-through scenery around
  it, your yellow icon (at the centre when centered) and teal ally icons, each with a facing arrow.
"""

from __future__ import annotations

import json
import math

import cv2
import numpy as np

from valcoach.gamedata.maps import Callout, MapInfo

GREY = (128, 128, 128)


def hsv_bgr(h: int, s: int, v: int) -> tuple[int, int, int]:
    px = cv2.cvtColor(np.uint8([[[h, s, v]]]), cv2.COLOR_HSV2BGR)[0, 0]
    return int(px[0]), int(px[1]), int(px[2])


YELLOW = hsv_bgr(27, 150, 235)
TEAL = hsv_bgr(88, 150, 235)


def make_map(seed: int = 0, name: str = "Synth") -> tuple[MapInfo, np.ndarray]:
    rng = np.random.default_rng(seed)
    floor = np.zeros((1024, 1024), np.uint8)
    rooms = []
    for _ in range(14):
        w, h = rng.integers(60, 180, 2)
        x, y = rng.integers(150, 874 - w), rng.integers(150, 874 - h)
        floor[y:y + h, x:x + w] = 255
        rooms.append((x + w // 2, y + h // 2))
    for (x0, y0), (x1, y1) in zip(rooms, rooms[1:], strict=False):     # corridors between rooms
        cv2.line(floor, (int(x0), int(y0)), (int(x1), int(y0)), 255, int(rng.integers(18, 34)))
        cv2.line(floor, (int(x1), int(y0)), (int(x1), int(y1)), 255, int(rng.integers(18, 34)))
    for _ in range(10):                                                 # pillars and walls inside rooms
        x, y = rng.integers(150, 870, 2)
        cv2.rectangle(floor, (int(x), int(y)), (int(x + rng.integers(10, 40)), int(y + rng.integers(10, 40))), 0, -1)
    xm, xa, ya = 7.5e-5, 0.5, 0.5
    info = MapInfo(f"{name.lower()}-uuid-{seed}", name, f"/Game/Maps/{name}/{name}", f"https://example.invalid/{name}.png",
                   xm, -xm, xa, ya, ())
    spawns = [rooms[0], rooms[-1]]
    callouts = tuple(Callout(f"{'Attacker' if i == 0 else 'Defender'} Side Spawn", "Spawn", *info.img_to_world(*sp))
                     for i, sp in enumerate(spawns))
    callouts += tuple(Callout(f"Room {i}", f"Room {i}", *info.img_to_world(*r)) for i, r in enumerate(rooms[1:-1]))
    info = MapInfo(info.uuid, info.name, info.map_url, info.icon_url, info.x_mult, info.y_mult, info.x_add,
                   info.y_add, callouts)
    return info, floor


def save_map(folder, infos_floors) -> None:
    """Writes maps.json and the minimap images where gamedata/maps.py caches them."""
    folder.mkdir(parents=True, exist_ok=True)
    data = []
    for info, floor in infos_floors:
        rgba = np.dstack([np.full_like(floor, 128)] * 3 + [floor])
        cv2.imwrite(str(folder / f"{info.uuid}_displayicon.png"), rgba)
        data.append({"uuid": info.uuid, "displayName": info.name, "mapUrl": info.map_url, "displayIcon": info.icon_url,
                     "xMultiplier": info.x_mult, "yMultiplier": info.y_mult, "xScalarToAdd": info.x_add,
                     "yScalarToAdd": info.y_add,
                     "callouts": [{"regionName": c.region, "superRegionName": None, "location": {"x": c.x, "y": c.y}}
                                  for c in info.callouts]})
    (folder / "maps.json").write_text(json.dumps(data), encoding="utf-8")


def draw_icon(img, xy, color, r: float, heading: float | None) -> None:
    x, y = xy
    cv2.circle(img, (int(round(x)), int(round(y))), int(round(r * 0.75)), (70, 60, 90), -1, cv2.LINE_AA)   # portrait
    cv2.circle(img, (int(round(x)), int(round(y))), int(round(r)), color, max(1, int(round(r / 4))), cv2.LINE_AA)
    if heading is not None:
        tip = (x + 1.55 * r * math.cos(heading), y + 1.55 * r * math.sin(heading))
        a = (x + r * math.cos(heading + 0.55), y + r * math.sin(heading + 0.55))
        b = (x + r * math.cos(heading - 0.55), y + r * math.sin(heading - 0.55))
        cv2.fillPoly(img, [np.round([tip, a, b]).astype(np.int32)], color, cv2.LINE_AA)


def render(floor: np.ndarray, shape: tuple[int, int], center: tuple[float, float], radius: float, k: float,
           theta: float, p: tuple[float, float], icon: tuple[float, float] | None = None,
           my_heading: float | None = None, allies=(), seed: int = 0) -> np.ndarray:
    """A minimap crop. `p` is the map-image point under the ring centre; `icon` is your icon's crop
    position (default: the centre); `my_heading` its screen heading (default: up, as on a rotating
    minimap); `allies` = [(map xy, map facing angle)]."""
    H, W = shape
    rng = np.random.default_rng(seed)
    # see-through scenery: dark, low-saturation warm texture (measured on v0.1: S ~80, V ~70)
    bg = np.empty((H, W, 3), np.uint8)
    bg[...] = hsv_bgr(14, 70, 80)
    noise = cv2.GaussianBlur(rng.integers(0, 60, (H, W)).astype(np.float32), (0, 0), 6)
    bg = np.clip(bg.astype(np.float32) + noise[..., None] - 30, 0, 255).astype(np.uint8)
    ct, st = math.cos(-theta), math.sin(-theta)
    M = np.array([[ct / k, -st / k, p[0] - (ct * center[0] - st * center[1]) / k],
                  [st / k, ct / k, p[1] - (st * center[0] + ct * center[1]) / k]], np.float32)
    fl = cv2.warpAffine(floor, M, (W, H), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP) > 127
    img = bg.copy()
    img[fl] = GREY
    yy, xx = np.mgrid[0:H, 0:W]
    outside = np.hypot(xx - center[0], yy - center[1]) > radius
    img[outside] = (bg[outside] * 0.6).astype(np.uint8)
    cv2.circle(img, (int(center[0]), int(center[1])), int(radius), (150, 150, 150), 1, cv2.LINE_AA)
    r_icon = 8.0 * radius / 208.0
    ctf, stf = math.cos(theta), math.sin(theta)
    for g, face in allies:
        o = (center[0] + k * (ctf * (g[0] - p[0]) - stf * (g[1] - p[1])),
             center[1] + k * (stf * (g[0] - p[0]) + ctf * (g[1] - p[1])))
        if math.dist(o, center) < radius - r_icon:
            draw_icon(img, o, TEAL, r_icon, face + theta)
    draw_icon(img, icon or center, YELLOW, r_icon, -math.pi / 2 if my_heading is None else my_heading)
    return img


def walk(floor: np.ndarray, n: int, seed: int = 0, step: float = 6.0) -> list[tuple[float, float]]:
    """A path of n points that stays on the floor (map-image px)."""
    rng = np.random.default_rng(seed)
    ys, xs = np.nonzero(floor > 127)
    j = rng.integers(len(xs))
    pos = np.array([xs[j], ys[j]], float)
    ang = rng.uniform(0, 2 * math.pi)
    out = []
    for _ in range(n):
        for _ in range(20):
            nxt = pos + step * np.array([math.cos(ang), math.sin(ang)])
            if 0 <= nxt[0] < 1024 and 0 <= nxt[1] < 1024 and floor[int(nxt[1]), int(nxt[0])] > 127:
                pos = nxt
                break
            ang += rng.uniform(0.5, 2.5)
        ang += rng.normal(0, 0.15)
        out.append((float(pos[0]), float(pos[1])))
    return out

"""Map data from valorant-api.com: each map's minimap image and its world <-> image transform.

valorant-api.com is a public community site for static game data (not Riot's API); requests carry
nothing about you. Both the map list and each map's minimap image (`displayIcon`, 1024 px, the
map floor in its alpha channel) are cached in `%LOCALAPPDATA%\\ValCoach\\cache\\gamedata\\` and
re-used offline. Coordinates:

- world (x, y) in centimetres -> image px:  u = (y * xMultiplier + xScalarToAdd) * 1024,
                                            v = (x * yMultiplier + yScalarToAdd) * 1024
- image px per metre = |xMultiplier| * 1024 * 100 (7.68 on Haven)
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path

BASE = "https://valorant-api.com/v1"
CACHE_TTL_S = 30 * 24 * 3600
IMAGE_PX = 1024


@dataclass(frozen=True)
class Callout:
    name: str
    region: str
    x: float
    y: float


@dataclass(frozen=True)
class MapInfo:
    uuid: str
    name: str
    map_url: str
    icon_url: str
    x_mult: float
    y_mult: float
    x_add: float
    y_add: float
    callouts: tuple[Callout, ...] = field(default_factory=tuple)

    @property
    def px_per_m(self) -> float:
        return abs(self.x_mult) * IMAGE_PX * 100

    def world_to_img(self, x: float, y: float) -> tuple[float, float]:
        return ((y * self.x_mult + self.x_add) * IMAGE_PX, (x * self.y_mult + self.y_add) * IMAGE_PX)

    def img_to_world(self, u: float, v: float) -> tuple[float, float]:
        return ((v / IMAGE_PX - self.y_add) / self.y_mult, (u / IMAGE_PX - self.x_add) / self.x_mult)

    def facing_to_img(self, view_rad: float) -> float:
        """A world facing angle (Riot's `viewRadians`) as an angle in image coordinates (x right, y down)."""
        return math.atan2(math.cos(view_rad) * self.y_mult, math.sin(view_rad) * self.x_mult)

    def img_to_facing(self, phi: float) -> float:
        """Inverse of `facing_to_img`."""
        return math.atan2(math.cos(phi) / self.x_mult, math.sin(phi) / self.y_mult)

    def spawns(self) -> list[tuple[float, float]]:
        """Spawn callouts in image px (attacker and defender)."""
        return [self.world_to_img(c.x, c.y) for c in self.callouts if c.region == "Spawn"]

    def nearest_callout(self, u: float, v: float) -> str | None:
        """The callout nearest to an image position, e.g. "A Main"."""
        if not self.callouts:
            return None
        pts = [(c, self.world_to_img(c.x, c.y)) for c in self.callouts]
        c, _ = min(pts, key=lambda cp: math.hypot(cp[1][0] - u, cp[1][1] - v))
        return c.name

    @property
    def playable(self) -> bool:
        """Standard maps: a minimap image, a transform and spawn callouts (not the Range or TDM arenas)."""
        return bool(self.icon_url) and self.x_mult != 0 and len(self.spawns()) >= 2

    @classmethod
    def from_api(cls, m: dict) -> MapInfo:
        callouts = []
        for c in m.get("callouts") or []:
            loc = c.get("location") or {}
            label = " ".join(p for p in (c.get("superRegionName"), c.get("regionName")) if p)
            callouts.append(Callout(label, c.get("regionName") or "", float(loc.get("x", 0)), float(loc.get("y", 0))))
        return cls(m.get("uuid", ""), m.get("displayName", ""), m.get("mapUrl", ""), m.get("displayIcon") or "",
                   float(m.get("xMultiplier") or 0), float(m.get("yMultiplier") or 0),
                   float(m.get("xScalarToAdd") or 0), float(m.get("yScalarToAdd") or 0), tuple(callouts))


def cache_dir() -> Path:
    from ..core import paths

    d = paths.cache_dir() / "gamedata"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _get(url: str) -> bytes:
    import httpx

    r = httpx.get(url, timeout=20, follow_redirects=True)
    r.raise_for_status()
    return r.content


def load_maps(folder: Path | None = None, offline: bool = False) -> list[MapInfo]:
    """Every map in the cached list (downloaded when missing or a month old, unless offline)."""
    folder = folder or cache_dir()
    f = folder / "maps.json"
    fresh = f.exists() and time.time() - f.stat().st_mtime < CACHE_TTL_S
    if not fresh and not offline:
        try:
            data = json.loads(_get(BASE + "/maps"))["data"]
            folder.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(data), encoding="utf-8")
        except Exception:  # noqa: BLE001 - offline or the site is down: use the cache if any
            if not f.exists():
                raise
    return [MapInfo.from_api(m) for m in json.loads(f.read_text(encoding="utf-8"))]


def find(maps: list[MapInfo], key: str) -> MapInfo | None:
    """A map by display name, map URL ("/Game/Maps/Triad/Triad") or uuid."""
    k = key.lower()
    return next((m for m in maps if k in (m.name.lower(), m.map_url.lower(), m.uuid.lower())), None)


def minimap_png(m: MapInfo, folder: Path | None = None, offline: bool = False) -> Path:
    """The map's minimap image (downloaded once)."""
    folder = folder or cache_dir()
    f = folder / f"{m.uuid}_displayicon.png"
    if not f.exists():
        if offline:
            raise FileNotFoundError(f"no cached minimap image for {m.name}")
        data = _get(m.icon_url)
        tmp = f.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(f)
    return f

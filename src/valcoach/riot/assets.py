"""Static game assets (agent / map / weapon names, map callouts) from valorant-api.com.

valorant-api.com is a public community site for static game data; requests carry
nothing about you. Responses are cached on disk for a week.
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

BASE = "https://valorant-api.com/v1"
CACHE_TTL_S = 7 * 24 * 3600


@dataclass
class Callout:
    name: str  # e.g. "A Main"
    x: float
    y: float


@dataclass
class MapInfo:
    name: str
    callouts: list[Callout] = field(default_factory=list)

    def nearest_callout(self, x: float, y: float) -> str | None:
        if not self.callouts:
            return None
        best = min(self.callouts, key=lambda c: math.hypot(c.x - x, c.y - y))
        return best.name


class Assets:
    def __init__(self, agents: dict[str, str], maps: dict[str, MapInfo], weapons: dict[str, str]):
        self.agents = agents  # uuid(lower) -> name
        self.maps = maps  # mapUrl -> MapInfo
        self.weapons = weapons  # uuid(lower) -> name

    @classmethod
    def empty(cls) -> "Assets":
        return cls({}, {}, {})

    @classmethod
    def load(cls, cache_dir: Path, offline: bool = False) -> "Assets":
        try:
            agents_raw = _cached(cache_dir, "agents", "/agents?isPlayableCharacter=true", offline)
            maps_raw = _cached(cache_dir, "maps", "/maps", offline)
            weapons_raw = _cached(cache_dir, "weapons", "/weapons", offline)
        except (httpx.HTTPError, OSError, ValueError):
            return cls.empty()
        agents = {a["uuid"].lower(): a["displayName"] for a in agents_raw}
        weapons = {w["uuid"].lower(): w["displayName"] for w in weapons_raw}
        maps: dict[str, MapInfo] = {}
        for m in maps_raw:
            callouts = []
            for c in m.get("callouts") or []:
                loc = c.get("location") or {}
                label = " ".join(p for p in (c.get("superRegionName"), c.get("regionName")) if p)
                callouts.append(Callout(label, float(loc.get("x", 0)), float(loc.get("y", 0))))
            if m.get("mapUrl"):
                maps[m["mapUrl"]] = MapInfo(m["displayName"], callouts)
        return cls(agents, maps, weapons)

    def agent(self, character_id: str) -> str:
        return self.agents.get((character_id or "").lower(), "Unknown agent")

    def map(self, map_url: str) -> MapInfo:
        if map_url in self.maps:
            return self.maps[map_url]
        # "/Game/Maps/Ascent/Ascent" -> "Ascent" when assets are unavailable
        return MapInfo(map_url.rstrip("/").split("/")[-1] or "Unknown map")

    def weapon(self, damage_type: str, damage_item: str) -> str:
        dt = (damage_type or "").lower()
        if dt == "bomb":
            return "Spike"
        if dt == "melee":
            return "Knife"
        if dt == "fall":
            return "Fall damage"
        if dt == "ability":
            return f"ability ({damage_item or 'unknown'})"
        return self.weapons.get((damage_item or "").lower(), damage_item or "unknown weapon")


def _cached(cache_dir: Path, name: str, path: str, offline: bool) -> list[dict]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    f = cache_dir / f"{name}.json"
    if f.exists() and (offline or time.time() - f.stat().st_mtime < CACHE_TTL_S):
        return json.loads(f.read_text(encoding="utf-8"))
    if offline:
        raise OSError(f"no cached {name}")
    r = httpx.get(BASE + path, timeout=15)
    r.raise_for_status()
    data = r.json()["data"]
    f.write_text(json.dumps(data), encoding="utf-8")
    return data

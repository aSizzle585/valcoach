"""Read-only access to the Riot Client's own localhost API.

This talks to the HTTP server the Riot Client runs on 127.0.0.1 (the same one its
UI uses). It never touches the VALORANT game process.
"""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

LOCKFILE_PATH = Path(os.environ.get("LOCALAPPDATA", "")) / "Riot Games" / "Riot Client" / "Config" / "lockfile"


@dataclass(frozen=True)
class Lockfile:
    name: str
    pid: int
    port: int
    password: str
    protocol: str


@dataclass(frozen=True)
class Tokens:
    access_token: str
    entitlement: str
    puuid: str


@dataclass(frozen=True)
class PresenceState:
    session_loop_state: str | None  # MENUS / PREGAME / INGAME
    queue_id: str | None
    provisioning_flow: str | None  # Matchmaking / CustomGame / ShootingRange ...
    map_path: str | None
    ally_score: int | None
    enemy_score: int | None
    raw: dict[str, Any]

    @property
    def in_game(self) -> bool:
        return (self.session_loop_state or "").upper() == "INGAME"

    @property
    def score(self) -> tuple[int, int] | None:
        if self.ally_score is None or self.enemy_score is None:
            return None
        return (self.ally_score, self.enemy_score)


def read_lockfile(path: Path = LOCKFILE_PATH) -> Lockfile | None:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except (FileNotFoundError, PermissionError, OSError):
        return None
    parts = text.split(":")
    if len(parts) < 5:
        return None
    name, pid, port, password, protocol = parts[:5]
    try:
        return Lockfile(name, int(pid), int(port), password, protocol)
    except ValueError:
        return None


def _find_key(obj: Any, key: str) -> Any:
    """Depth-first search for `key` anywhere in nested dicts/lists.

    Riot has reshaped the presence JSON before (flat keys vs. nested
    matchPresenceData/partyPresenceData), so we don't rely on exact nesting.
    """
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            found = _find_key(v, key)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = _find_key(v, key)
            if found is not None:
                return found
    return None


def _as_int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def decode_private_presence(private_b64: str) -> dict[str, Any]:
    padded = private_b64 + "=" * (-len(private_b64) % 4)
    return json.loads(base64.b64decode(padded).decode("utf-8"))


def parse_presence(private: dict[str, Any]) -> PresenceState:
    # Older format used partyOwnerMatchScore*; some builds use matchScore* names.
    ally = _find_key(private, "partyOwnerMatchScoreAllyTeam")
    if ally is None:
        ally = _find_key(private, "matchScoreAllyTeam")
    enemy = _find_key(private, "partyOwnerMatchScoreEnemyTeam")
    if enemy is None:
        enemy = _find_key(private, "matchScoreEnemyTeam")
    return PresenceState(
        session_loop_state=_find_key(private, "sessionLoopState"),
        queue_id=_find_key(private, "queueId"),
        provisioning_flow=_find_key(private, "provisioningFlow"),
        map_path=_find_key(private, "matchMap"),
        ally_score=_as_int(ally),
        enemy_score=_as_int(enemy),
        raw=private,
    )


class LocalClient:
    def __init__(self, lockfile: Lockfile, timeout: float = 3.0):
        self.lockfile = lockfile
        # The Riot Client serves a self-signed certificate on localhost only.
        self._http = httpx.Client(
            base_url=f"https://127.0.0.1:{lockfile.port}",
            auth=("riot", lockfile.password),
            verify=False,
            timeout=timeout,
        )

    @classmethod
    def from_lockfile(cls, path: Path = LOCKFILE_PATH) -> "LocalClient | None":
        lf = read_lockfile(path)
        return cls(lf) if lf else None

    def close(self) -> None:
        self._http.close()

    def _get(self, path: str) -> Any:
        r = self._http.get(path)
        r.raise_for_status()
        return r.json()

    def tokens(self) -> Tokens:
        data = self._get("/entitlements/v1/token")
        return Tokens(access_token=data["accessToken"], entitlement=data["token"], puuid=data["subject"])

    def sessions(self) -> dict[str, Any]:
        return self._get("/product-session/v1/external-sessions")

    def my_presence(self, puuid: str) -> PresenceState | None:
        data = self._get("/chat/v4/presences")
        for p in data.get("presences", []):
            if p.get("puuid") == puuid and p.get("product") == "valorant" and p.get("private"):
                try:
                    return parse_presence(decode_private_presence(p["private"]))
                except (ValueError, json.JSONDecodeError):
                    return None
        return None

"""Riot match data for YOUR OWN finished matches (pd.{shard}.a.pvp.net).

Only called after a match ends. About 2-3 requests per match, with backoff on 429.
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import httpx

from .local import Tokens

SHOOTER_LOG = Path(os.environ.get("LOCALAPPDATA", "")) / "VALORANT" / "Saved" / "Logs" / "ShooterGame.log"

# Base64 of {"platformType":"PC","platformOS":"Windows",...}; the commonly documented value.
CLIENT_PLATFORM = (
    "ew0KCSJwbGF0Zm9ybVR5cGUiOiAiUEMiLA0KCSJwbGF0Zm9ybU9TIjogIldpbmRvd3MiLA0KCSJwbGF0Zm9ybU9TVmVyc2lvbiI6"
    "ICIxMC4wLjE5MDQyLjEuMjU2LjY0Yml0IiwNCgkicGxhdGZvcm1DaGlwc2V0IjogIlVua25vd24iDQp9"
)

VERSION_RE = re.compile(r"release-\d+\.\d+-shipping-\d+-\d+")
GLZ_RE = re.compile(r"https://glz-(.+?)-1\.(.+?)\.a\.pvp\.net")
DEPLOYMENT_RE = re.compile(r"-ares-deployment=(\w+)")


@dataclass(frozen=True)
class ShardInfo:
    region: str
    shard: str


def detect_shard(log_path: Path = SHOOTER_LOG, sessions: dict | None = None) -> ShardInfo | None:
    try:
        text = log_path.read_text(encoding="utf-8", errors="ignore")
        m = GLZ_RE.search(text)
        if m:
            return ShardInfo(region=m.group(1), shard=m.group(2))
    except OSError:
        pass
    for sess in (sessions or {}).values():
        for arg in (sess.get("launchConfiguration") or {}).get("arguments") or []:
            m = DEPLOYMENT_RE.search(arg)
            if m:
                return ShardInfo(region=m.group(1), shard=m.group(1))
    return None


def detect_client_version(log_path: Path = SHOOTER_LOG, sessions: dict | None = None) -> str | None:
    """Client version, e.g. 'release-09.10-shipping-11-3134537'.

    Tries ShooterGame.log, then the local sessions endpoint, then valorant-api.com
    (a public static-assets site; nothing about you is sent).
    """
    try:
        text = log_path.read_text(encoding="utf-8", errors="ignore")
        m = VERSION_RE.search(text)
        if m:
            return m.group(0)
        branch = re.search(r"Branch: (release-[\d.]+)", text)
        build = re.search(r"Build version: (\d+)", text)
        cl = re.search(r"Changelist: (\d+)", text)
        if branch and build and cl:
            return f"{branch.group(1)}-shipping-{build.group(1)}-{cl.group(1)}"
    except OSError:
        pass
    for sess in (sessions or {}).values():
        v = sess.get("version") or ""
        if sess.get("productId") == "valorant" and VERSION_RE.fullmatch(v):
            return v
    try:
        r = httpx.get("https://valorant-api.com/v1/version", timeout=5)
        r.raise_for_status()
        v = r.json()["data"]["riotClientVersion"]
        return v if VERSION_RE.fullmatch(v) else None
    except (httpx.HTTPError, KeyError, ValueError):
        return None


class RemoteClient:
    def __init__(self, shard: str, client_version: str, tokens: Callable[[], Tokens], timeout: float = 15.0):
        self.shard = shard
        self.client_version = client_version
        self._tokens = tokens  # called per request so expired tokens refresh
        self._http = httpx.Client(base_url=f"https://pd.{shard}.a.pvp.net", timeout=timeout)

    def close(self) -> None:
        self._http.close()

    def _get(self, path: str, params: dict | None = None, retries: int = 3) -> Any:
        for attempt in range(retries + 1):
            t = self._tokens()
            r = self._http.get(
                path,
                params=params,
                headers={
                    "Authorization": f"Bearer {t.access_token}",
                    "X-Riot-Entitlements-JWT": t.entitlement,
                    "X-Riot-ClientPlatform": CLIENT_PLATFORM,
                    "X-Riot-ClientVersion": self.client_version,
                },
            )
            if r.status_code == 429 and attempt < retries:
                wait = float(r.headers.get("Retry-After", 10 * (attempt + 1)))
                time.sleep(min(wait, 120))
                continue
            r.raise_for_status()
            return r.json()
        raise RuntimeError("unreachable")

    def match_history(self, puuid: str, start: int = 0, end: int = 5, queue: str | None = None) -> list[dict]:
        params: dict[str, Any] = {"startIndex": start, "endIndex": end}
        if queue:
            params["queue"] = queue
        return self._get(f"/match-history/v1/history/{puuid}", params).get("History", [])

    def match_details(self, match_id: str) -> dict:
        return self._get(f"/match-details/v1/matches/{match_id}")

"""Where match data comes from. Swap RiotClientSource for another implementation
(screen reading, official Riot API) without touching the analysis code."""

from __future__ import annotations

from typing import Protocol

from .config import Config
from .riot.local import LocalClient
from .riot.remote import RemoteClient, detect_client_version, detect_shard


class MatchDataSource(Protocol):
    def my_puuid(self) -> str: ...
    def recent_matches(self, count: int = 5) -> list[dict]: ...
    def match_details(self, match_id: str) -> dict: ...


class SourceUnavailable(RuntimeError):
    pass


class RiotClientSource:
    """Uses the locally running Riot Client for tokens; fetches only your own matches."""

    def __init__(self, cfg: Config):
        local = LocalClient.from_lockfile()
        if local is None:
            raise SourceUnavailable("Riot Client lockfile not found - is the Riot Client running?")
        self.local = local
        sessions = {}
        try:
            sessions = local.sessions()
        except Exception:
            pass
        info = detect_shard(sessions=sessions)
        shard = cfg.riot.shard or (info.shard if info else "")
        version = cfg.riot.client_version or detect_client_version(sessions=sessions)
        if not shard:
            raise SourceUnavailable("Could not detect shard; set [riot] shard in config.toml (na/eu/ap/kr)")
        if not version:
            raise SourceUnavailable("Could not detect client version; set [riot] client_version in config.toml")
        self._puuid = local.tokens().puuid
        self.remote = RemoteClient(shard, version, local.tokens)

    def my_puuid(self) -> str:
        return self._puuid

    def recent_matches(self, count: int = 5) -> list[dict]:
        return self.remote.match_history(self._puuid, 0, count)

    def match_details(self, match_id: str) -> dict:
        return self.remote.match_details(match_id)

    def close(self) -> None:
        self.remote.close()
        self.local.close()

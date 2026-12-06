"""Synthetic match-details builder (same shape as Riot's match-details JSON)."""

from __future__ import annotations

import pytest

from valcoach.analysis.timeline import MatchView
from valcoach.config import Config
from valcoach.riot.assets import Assets
from valcoach.riot.models import MatchDetails

ME = "me"
ALLIES = ["a1", "a2", "a3", "a4"]
ENEMIES = ["e1", "e2", "e3", "e4", "e5"]
GAME_START = 1_700_000_000_000


def kill(round_ms: int, killer: str, victim: str, game_ms: int | None = None, xy=(0.0, 0.0), positions=None) -> dict:
    return {
        "gameTime": game_ms if game_ms is not None else round_ms,
        "roundTime": round_ms,
        "killer": killer,
        "victim": victim,
        "victimLocation": {"x": xy[0], "y": xy[1]},
        "assistants": [],
        "playerLocations": positions or [],
        "finishingDamage": {"damageType": "Weapon", "damageItem": "vandal-uuid", "isSecondaryFireMode": False},
    }


def round_(
    num: int,
    winner: str,
    kills: list[dict],
    loadouts: dict[str, int] | None = None,
    damage: dict[str, list[tuple[str, int]]] | None = None,
    planter: str | None = None,
    code: str = "Elimination",
    game_offset: int = 0,
) -> dict:
    loadouts = loadouts or {}
    damage = damage or {}
    stats = []
    for s in [ME, *ALLIES, *ENEMIES]:
        ks = [dict(k, gameTime=k["gameTime"] + game_offset) for k in kills if k["killer"] == s]
        stats.append(
            {
                "subject": s,
                "kills": ks,
                "damage": [{"receiver": r, "damage": d, "legshots": 0, "bodyshots": 1, "headshots": 0} for r, d in damage.get(s, [])],
                "score": 0,
                "economy": {"loadoutValue": loadouts.get(s, 3900), "weapon": "vandal-uuid", "armor": "", "remaining": 500, "spent": 3900},
            }
        )
    return {
        "roundNum": num,
        "roundResult": code,
        "roundResultCode": code,
        "winningTeam": winner,
        "bombPlanter": planter,
        "plantRoundTime": 40000 if planter else 0,
        "plantSite": "A" if planter else "",
        "playerStats": stats,
        "playerEconomies": [],
    }


def make_match(rounds: list[dict], queue: str = "competitive") -> dict:
    players = [{"subject": ME, "gameName": "RealName", "tagLine": "NA1", "teamId": "Blue", "characterId": "jett"}]
    players += [{"subject": s, "gameName": f"Ally{s}", "tagLine": "x", "teamId": "Blue", "characterId": f"c{s}"} for s in ALLIES]
    players += [{"subject": s, "gameName": f"Enemy{s}", "tagLine": "x", "teamId": "Red", "characterId": f"c{s}"} for s in ENEMIES]
    for p in players:
        p["stats"] = {"score": 0, "roundsPlayed": len(rounds), "kills": 0, "deaths": 0, "assists": 0}
    return {
        "matchInfo": {
            "matchId": "match-1",
            "mapId": "/Game/Maps/Ascent/Ascent",
            "gameStartMillis": GAME_START,
            "gameLengthMillis": 30 * 60_000,
            "queueID": queue,
            "provisioningFlowID": "Matchmaking",
            "isCompleted": True,
        },
        "players": players,
        "teams": [{"teamId": "Blue", "won": False}, {"teamId": "Red", "won": True}],
        "roundResults": rounds,
    }


def view(raw: dict, cfg: Config | None = None) -> MatchView:
    cfg = cfg or Config()
    return MatchView(MatchDetails.model_validate(raw), ME, Assets.empty(), cfg.economy)


@pytest.fixture
def cfg(tmp_path) -> Config:
    c = Config()
    c.data_dir = tmp_path / "data"
    return c


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """Normal pytest runs never touch the network, a real key, or the live-match gate state."""
    import socket

    from valcoach.core.gate import State, gate

    for var in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)

    def blocked(self, *a, **k):
        raise RuntimeError("network access is blocked in tests; use a fake or a recorded fixture")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    gate.set(State.NO_GAME)
    yield
    gate.set(State.NO_GAME)


@pytest.fixture(autouse=True)
def app_home(tmp_path_factory, monkeypatch):
    """Every test gets its own app-data root, so nothing touches the real %LOCALAPPDATA%\\ValCoach."""
    home = tmp_path_factory.mktemp("valcoach_home")
    monkeypatch.setenv("VALCOACH_HOME", str(home))
    monkeypatch.delenv("VALCOACH_FFMPEG", raising=False)
    return home

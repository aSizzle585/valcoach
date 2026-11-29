"""Pydantic models for the match-details fields ValCoach uses. Unknown fields are ignored."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class _M(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class Location(_M):
    x: float = 0.0
    y: float = 0.0


class PlayerLocation(_M):
    subject: str
    view_radians: float = Field(0.0, alias="viewRadians")
    location: Location = Field(default_factory=Location)


class FinishingDamage(_M):
    damage_type: str = Field("", alias="damageType")  # Weapon / Ability / Bomb / Melee / Fall
    damage_item: str = Field("", alias="damageItem")  # weapon UUID or ability slot
    is_secondary_fire_mode: bool = Field(False, alias="isSecondaryFireMode")


class Kill(_M):
    game_time: int = Field(0, alias="gameTime")  # ms since game start
    round_time: int = Field(0, alias="roundTime")  # ms since round start
    killer: str | None = None
    victim: str
    victim_location: Location = Field(default_factory=Location, alias="victimLocation")
    assistants: list[str] = Field(default_factory=list)
    player_locations: list[PlayerLocation] = Field(default_factory=list, alias="playerLocations")
    finishing_damage: FinishingDamage = Field(default_factory=FinishingDamage, alias="finishingDamage")


class Damage(_M):
    receiver: str
    damage: int = 0
    legshots: int = 0
    bodyshots: int = 0
    headshots: int = 0


class Economy(_M):
    loadout_value: int = Field(0, alias="loadoutValue")
    weapon: str = ""
    armor: str = ""
    remaining: int = 0
    spent: int = 0


class PlayerRoundStats(_M):
    subject: str
    kills: list[Kill] = Field(default_factory=list)
    damage: list[Damage] = Field(default_factory=list)
    score: int = 0
    economy: Economy | None = None
    was_afk: bool = Field(False, alias="wasAfk")
    stayed_in_spawn: bool = Field(False, alias="stayedInSpawn")


class PlayerEconomy(Economy):
    subject: str


class RoundResult(_M):
    round_num: int = Field(alias="roundNum")
    round_result: str = Field("", alias="roundResult")
    round_result_code: str = Field("", alias="roundResultCode")  # Elimination / Detonate / Defuse / ...
    winning_team: str = Field("", alias="winningTeam")
    bomb_planter: str | None = Field(None, alias="bombPlanter")
    bomb_defuser: str | None = Field(None, alias="bombDefuser")
    plant_round_time: int = Field(0, alias="plantRoundTime")
    defuse_round_time: int = Field(0, alias="defuseRoundTime")
    plant_site: str = Field("", alias="plantSite")
    player_stats: list[PlayerRoundStats] = Field(default_factory=list, alias="playerStats")
    player_economies: list[PlayerEconomy] = Field(default_factory=list, alias="playerEconomies")


class PlayerMatchStats(_M):
    score: int = 0
    rounds_played: int = Field(0, alias="roundsPlayed")
    kills: int = 0
    deaths: int = 0
    assists: int = 0


class Player(_M):
    subject: str
    game_name: str = Field("", alias="gameName")
    tag_line: str = Field("", alias="tagLine")
    team_id: str = Field("", alias="teamId")
    character_id: str = Field("", alias="characterId")
    party_id: str = Field("", alias="partyId")
    competitive_tier: int = Field(0, alias="competitiveTier")
    stats: PlayerMatchStats | None = None


class Team(_M):
    team_id: str = Field(alias="teamId")
    won: bool = False
    rounds_played: int = Field(0, alias="roundsPlayed")
    rounds_won: int = Field(0, alias="roundsWon")


class MatchInfo(_M):
    match_id: str = Field(alias="matchId")
    map_id: str = Field("", alias="mapId")
    game_start_millis: int = Field(0, alias="gameStartMillis")  # epoch ms
    game_length_millis: int = Field(0, alias="gameLengthMillis")
    queue_id: str = Field("", alias="queueID")
    provisioning_flow_id: str = Field("", alias="provisioningFlowID")
    is_completed: bool = Field(True, alias="isCompleted")
    game_mode: str = Field("", alias="gameMode")


class MatchDetails(_M):
    match_info: MatchInfo = Field(alias="matchInfo")
    players: list[Player] = Field(default_factory=list)
    teams: list[Team] = Field(default_factory=list)
    round_results: list[RoundResult] = Field(default_factory=list, alias="roundResults")

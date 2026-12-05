"""Turns raw match details into per-round views from your perspective, and maps
game time onto recording time."""

from __future__ import annotations

import statistics
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from ..config import EconomyConfig
from ..riot.assets import Assets, MapInfo
from ..riot.models import Kill, MatchDetails, RoundResult
from .economy import player_buy_type, team_buy_type

HALF_LENGTH = {"swiftplay": 4, "spikerush": 3}
DEFAULT_HALF = 12


def fmt_ms(ms: int) -> str:
    s = max(0, ms) // 1000
    return f"{s // 60}:{s % 60:02d}"


@dataclass
class KillView:
    game_ms: int
    round_ms: int
    killer: str | None
    victim: str
    assistants: list[str]
    weapon: str
    damage_type: str
    victim_xy: tuple[float, float]
    positions: dict[str, tuple[float, float, float]]  # puuid -> (x, y, view_radians)


@dataclass
class RoundView:
    num: int
    my_side: str  # "attack" / "defense"
    won: bool
    result_code: str
    is_pistol: bool
    kills: list[KillView]
    plant_ms: int
    defuse_ms: int
    plant_site: str
    planter: str | None
    defuser: str | None
    my_loadout: int
    my_weapon: str
    my_remaining: int
    my_buy: str
    team_loadout: int
    enemy_loadout: int
    team_buy: str
    enemy_buy: str
    my_damage: int
    my_headshots: int
    my_bodyshots: int
    my_legshots: int
    present: dict[str, set[str]] = field(default_factory=dict)  # team -> puuids in round
    me: str = ""

    @property
    def my_death(self) -> KillView | None:
        return next((k for k in self.kills if k.victim == self.me), None)

    @property
    def my_kills(self) -> list[KillView]:
        return [k for k in self.kills if k.killer == self.me]

    @property
    def start_game_ms(self) -> int | None:
        """Game time when the round clock started, worked out from any kill."""
        return self.kills[0].game_ms - self.kills[0].round_ms if self.kills else None

    @property
    def end_game_ms(self) -> int | None:
        """Game time the round ended, when the data pins it down: the last kill of an
        elimination, or the defuse. None for other endings (detonation, time-out)."""
        code = (self.result_code or "").lower()
        if code == "elimination" and self.kills:
            return self.kills[-1].game_ms
        if code == "defuse" and self.defuse_ms and self.start_game_ms is not None:
            return self.start_game_ms + self.defuse_ms
        return None


class MatchView:
    def __init__(self, details: MatchDetails, me: str, assets: Assets, econ: EconomyConfig):
        self.details = details
        self.me = me
        self.assets = assets
        self.players = {p.subject: p for p in details.players}
        if me not in self.players:
            raise ValueError("Your PUUID is not in this match")
        self.my_team = self.players[me].team_id
        team_ids = sorted({p.team_id for p in details.players})
        self.enemy_team = next((t for t in team_ids if t != self.my_team), "")
        info = details.match_info
        self.queue = info.queue_id or ("custom" if "custom" in info.provisioning_flow_id.lower() else "")
        self.half = HALF_LENGTH.get(self.queue, DEFAULT_HALF)
        self.map: MapInfo = assets.map(info.map_id)
        self.game_start_ms = info.game_start_millis
        self.first_attackers = infer_first_attackers(details.round_results, self.players, self.half, team_ids)
        self.rounds = [self._round(r, econ) for r in sorted(details.round_results, key=lambda r: r.round_num)]

    # -- helpers ---------------------------------------------------------------
    def team_of(self, puuid: str | None) -> str:
        p = self.players.get(puuid or "")
        return p.team_id if p else ""

    def is_ally(self, puuid: str | None) -> bool:
        return self.team_of(puuid) == self.my_team

    def agent(self, puuid: str | None) -> str:
        p = self.players.get(puuid or "")
        return self.assets.agent(p.character_id) if p else "Unknown"

    def label(self, puuid: str | None) -> str:
        """Anonymized name: 'You (Jett)', 'Ally Sova', 'Enemy Reyna'. Never a real name."""
        if not puuid:
            return "Unknown"
        if puuid == self.me:
            return f"You ({self.agent(puuid)})"
        return f"{'Ally' if self.is_ally(puuid) else 'Enemy'} {self.agent(puuid)}"

    def callout(self, x: float, y: float) -> str:
        return self.map.nearest_callout(x, y) or f"({x:.0f}, {y:.0f})"

    @property
    def score(self) -> tuple[int, int]:
        mine = sum(1 for r in self.rounds if r.won)
        return mine, len(self.rounds) - mine

    @property
    def result(self) -> str:
        a, b = self.score
        return "Win" if a > b else "Loss" if b > a else "Draw"

    def side_for(self, team: str, round_num: int) -> str:
        attackers = self.first_attackers if half_parity(round_num, self.half) == 0 else self._other(self.first_attackers)
        return "attack" if team == attackers else "defense"

    def _other(self, team: str) -> str:
        return self.enemy_team if team == self.my_team else self.my_team

    # -- round construction ----------------------------------------------------
    def _round(self, r: RoundResult, econ: EconomyConfig) -> RoundView:
        kills: list[Kill] = [k for ps in r.player_stats for k in ps.kills]
        kills.sort(key=lambda k: (k.round_time, k.game_time))
        kvs = [
            KillView(
                game_ms=k.game_time,
                round_ms=k.round_time,
                killer=k.killer,
                victim=k.victim,
                assistants=list(k.assistants),
                weapon=self.assets.weapon(k.finishing_damage.damage_type, k.finishing_damage.damage_item),
                damage_type=k.finishing_damage.damage_type,
                victim_xy=(k.victim_location.x, k.victim_location.y),
                positions={pl.subject: (pl.location.x, pl.location.y, pl.view_radians) for pl in k.player_locations},
            )
            for k in kills
        ]
        econ_by: dict[str, tuple[int, str, int]] = {}
        for ps in r.player_stats:
            if ps.economy:
                econ_by[ps.subject] = (ps.economy.loadout_value, ps.economy.weapon, ps.economy.remaining)
        for pe in r.player_economies:
            econ_by.setdefault(pe.subject, (pe.loadout_value, pe.weapon, pe.remaining))

        present: dict[str, set[str]] = {}
        for ps in r.player_stats:
            present.setdefault(self.team_of(ps.subject), set()).add(ps.subject)

        team_loadout = sum(v[0] for s, v in econ_by.items() if self.team_of(s) == self.my_team)
        enemy_loadout = sum(v[0] for s, v in econ_by.items() if self.team_of(s) == self.enemy_team)
        is_pistol = r.round_num in (0, self.half)
        my_loadout, my_weapon_id, my_remaining = econ_by.get(self.me, (0, "", 0))

        mine = next((ps for ps in r.player_stats if ps.subject == self.me), None)
        dmg = [d for d in (mine.damage if mine else []) if self.team_of(d.receiver) != self.my_team]
        return RoundView(
            num=r.round_num,
            my_side=self.side_for(self.my_team, r.round_num),
            won=r.winning_team == self.my_team,
            result_code=r.round_result_code or r.round_result,
            is_pistol=is_pistol,
            kills=kvs,
            plant_ms=r.plant_round_time,
            defuse_ms=r.defuse_round_time,
            plant_site=r.plant_site,
            planter=r.bomb_planter,
            defuser=r.bomb_defuser,
            my_loadout=my_loadout,
            my_weapon=self.assets.weapon("weapon", my_weapon_id) if my_weapon_id else "none",
            my_remaining=my_remaining,
            my_buy=player_buy_type(my_loadout, econ),
            team_loadout=team_loadout,
            enemy_loadout=enemy_loadout,
            team_buy=team_buy_type(team_loadout, econ, is_pistol),
            enemy_buy=team_buy_type(enemy_loadout, econ, is_pistol),
            my_damage=sum(d.damage for d in dmg),
            my_headshots=sum(d.headshots for d in dmg),
            my_bodyshots=sum(d.bodyshots for d in dmg),
            my_legshots=sum(d.legshots for d in dmg),
            present=present,
            me=self.me,
        )


def half_parity(round_num: int, half: int) -> int:
    """0 = first-half sides, 1 = swapped. Overtime alternates starting with first-half sides."""
    if round_num < half:
        return 0
    if round_num < 2 * half:
        return 1
    return (round_num - 2 * half) % 2


def infer_first_attackers(rounds: list[RoundResult], players: dict, half: int, team_ids: list[str]) -> str:
    """Vote using plants (planter's team attacks) and defuses (defuser's team defends)."""
    team_of = {s: p.team_id for s, p in players.items()}
    others = {t: next((o for o in team_ids if o != t), t) for t in team_ids}
    votes: Counter[str] = Counter()
    for r in rounds:
        attacker = None
        if r.bomb_planter and r.bomb_planter in team_of:
            attacker = team_of[r.bomb_planter]
        elif r.bomb_defuser and r.bomb_defuser in team_of:
            attacker = others.get(team_of[r.bomb_defuser])
        if attacker:
            votes[attacker if half_parity(r.round_num, half) == 0 else others.get(attacker, attacker)] += 1
    if votes:
        return votes.most_common(1)[0][0]
    return "Red" if "Red" in team_ids else (team_ids[0] if team_ids else "")


# -- recording alignment -----------------------------------------------------------


@dataclass
class Segment:
    path: Path
    start_epoch_ms: int
    duration_s: float | None = None

    def contains(self, epoch_ms: int) -> bool:
        if epoch_ms < self.start_epoch_ms:
            return False
        return self.duration_s is None or epoch_ms <= self.start_epoch_ms + self.duration_s * 1000


@dataclass
class ScoreEvent:
    t_epoch_ms: int
    ally: int
    enemy: int


# Riot's presence shows the new score a few seconds after a round really ends.
# Measured on a live Swiftplay match (2026-12-05): 2-6 s including the 2 s
# polling lag, median ~5 s. This is the part beyond half a poll.
SCORE_DELAY_MS = 4000

# gameStartMillis is set around agent select, so kill game times run behind the
# wall clock by agent select + loading: 64.6 s in that Swiftplay match, more in
# competitive. Anything beyond this means the events belong to another match.
MAX_OFFSET_MS = 5 * 60_000


def estimate_offset_ms(
    match: MatchView, score_events: list[ScoreEvent], poll_ms: int = 2000, delay_ms: int = SCORE_DELAY_MS
) -> tuple[int | None, int]:
    """Constant offset between (gameStartMillis + kill.gameTime) and local wall clock.

    The watcher sees the score total reach round_num + 1 shortly after each round
    ends. For every round whose end the data pins down (elimination or defuse):
    offset = score seen - round end - Riot's score delay - half a poll. Median over rounds.
    Returns (offset_ms, samples); offset_ms is None when no round was usable or
    the median is implausible.
    """
    first_seen: dict[int, int] = {}
    for ev in sorted(score_events, key=lambda e: e.t_epoch_ms):
        first_seen.setdefault(ev.ally + ev.enemy, ev.t_epoch_ms)
    diffs = []
    for r in match.rounds:
        seen = first_seen.get(r.num + 1)
        if r.end_game_ms is None or seen is None:
            continue
        diffs.append(seen - (match.game_start_ms + r.end_game_ms) - delay_ms - poll_ms // 2)
    if not diffs:
        return None, 0
    med = int(statistics.median(diffs))
    if abs(med) > MAX_OFFSET_MS:
        return None, len(diffs)
    return med, len(diffs)


def choose_offset(
    match: MatchView, score_events: list[ScoreEvent], ingame_start_ms: int | None, poll_ms: int = 2000
) -> tuple[int, str]:
    """Picks the video alignment offset. Returns (offset_ms, how it was found).

    1. From the watcher's score log (accurate to about a second).
    2. Else from when the watcher saw the match start: game time 0 is close to
       that moment (1.3 s after it in the first live test).
    3. Else 0, which is about a minute off; the user can pass --offset-ms.
    """
    off, n = estimate_offset_ms(match, score_events, poll_ms)
    if off is not None:
        return off, f"offset {off / 1000:.1f}s from {n} round(s) of score changes"
    why = f"{n} score change(s) gave an implausible offset" if n else "no usable score changes"
    if ingame_start_ms is not None and abs(ingame_start_ms - match.game_start_ms) <= MAX_OFFSET_MS:
        off = ingame_start_ms - match.game_start_ms
        return off, f"{why}; using when the watcher saw the match start (offset {off / 1000:.1f}s)"
    return 0, f"{why} and no watcher session; assuming 0 offset, so clips may be ~1 min early (use --offset-ms)"


def to_video_time(
    game_ms: int, game_start_ms: int, offset_ms: int, segments: list[Segment]
) -> tuple[Segment, float] | None:
    epoch = game_start_ms + game_ms + offset_ms
    for seg in segments:
        if seg.contains(epoch):
            return seg, (epoch - seg.start_epoch_ms) / 1000.0
    return None

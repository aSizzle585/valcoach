"""Rule-based, explainable bad-round detection from your perspective."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..config import ScoringConfig
from .timeline import MatchView, RoundView, fmt_ms


@dataclass
class RoundFlag:
    round_num: int
    score: float
    codes: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    focus_game_ms: int | None = None  # your death, else the round's last kill
    traded: bool | None = None
    max_advantage: int = 0


@dataclass
class Highlight:
    round_num: int
    text: str


def was_traded(match: MatchView, r: RoundView, window_ms: int) -> bool | None:
    death = r.my_death
    if death is None or not death.killer:
        return None
    for k in r.kills:
        if (
            k.victim == death.killer
            and k.killer
            and k.killer != match.me
            and match.is_ally(k.killer)
            and death.round_ms <= k.round_ms <= death.round_ms + window_ms
        ):
            return True
    return False


def alive_after_kills(match: MatchView, r: RoundView):
    """Yields (allies_alive, enemies_alive, kill) after each kill.

    Tracks who is alive (not just counts) so revives (Sage, Clove) aren't
    double-counted: a revived player dying again doesn't shrink their team twice,
    and a "dead" player who gets a kill must have been revived.
    """
    alive = starting_players(match, r)
    for k in r.kills:
        killer_team = match.team_of(k.killer)
        if k.killer and killer_team in alive:
            alive[killer_team].add(k.killer)
        victim_team = match.team_of(k.victim)
        if victim_team in alive:
            alive[victim_team].discard(k.victim)
        yield len(alive[match.my_team]), len(alive[match.enemy_team]), k


def starting_players(match: MatchView, r: RoundView) -> dict[str, set[str]]:
    """Players on each team at round start (falls back to the match roster)."""
    return {
        team: set(r.present.get(team) or {s for s, p in match.players.items() if p.team_id == team})
        for team in (match.my_team, match.enemy_team)
    }


def max_advantage(match: MatchView, r: RoundView) -> int:
    start = starting_players(match, r)
    best = len(start[match.my_team]) - len(start[match.enemy_team])
    for ally, enemy, _ in alive_after_kills(match, r):
        best = max(best, ally - enemy)
    return best


def score_round(match: MatchView, r: RoundView, cfg: ScoringConfig) -> RoundFlag:
    w = cfg.weights
    flag = RoundFlag(round_num=r.num, score=0.0)

    def add(code: str, reason: str) -> None:
        flag.score += w.get(code, 1.0)
        flag.codes.append(code)
        flag.reasons.append(reason)

    death = r.my_death
    if death is not None:
        flag.focus_game_ms = death.game_ms
        killer = match.label(death.killer)
        if r.kills and r.kills[0].victim == match.me:
            add("first_death", f"First death of the round ({fmt_ms(death.round_ms)}, {r.my_side})")
        flag.traded = was_traded(match, r, cfg.trade_window_ms)
        if flag.traded is False:
            add("untraded_death", f"Untraded: no teammate killed {killer} within {cfg.trade_window_ms / 1000:.0f}s")
        if r.my_damage < cfg.low_damage:
            add("low_damage_death", f"Dealt {r.my_damage} damage before dying")
        if death.round_ms < cfg.early_death_ms:
            add("early_death", f"Died {death.round_ms // 1000}s into the round")
        if r.my_loadout >= cfg.expensive_loadout and not r.my_kills and r.my_damage < 75:
            add("expensive_death", f"Died with a {r.my_loadout:,}-credit loadout ({r.my_weapon}) and no impact")
    elif r.kills:
        flag.focus_game_ms = r.kills[-1].game_ms

    flag.max_advantage = max_advantage(match, r)
    if not r.won and flag.max_advantage >= cfg.lost_advantage_margin:
        add("lost_advantage", f"Team was up {flag.max_advantage} players at one point and lost the round")

    if not r.is_pistol:
        if r.my_buy == "full" and r.team_buy in ("eco", "semi-eco"):
            add("bought_alone", f"Full-bought ({r.my_weapon}) while the team was on {r.team_buy}")
        if r.my_buy in ("eco", "half") and r.team_buy == "full-buy" and r.my_remaining >= 2900:
            add(
                "saved_while_team_bought",
                f"Stayed on {r.my_buy} with {r.my_remaining:,} credits unspent while the team full-bought",
            )

    if r.won:
        flag.score *= cfg.won_round_multiplier
    return flag


def select_bad_rounds(match: MatchView, cfg: ScoringConfig) -> tuple[list[RoundFlag], list[RoundFlag]]:
    """Returns (flagged rounds sorted by round number, all round flags)."""
    flags = [score_round(match, r, cfg) for r in match.rounds]
    eligible = [f for f in flags if f.score >= cfg.min_score]
    top = sorted(eligible, key=lambda f: f.score, reverse=True)[: cfg.max_flagged_rounds]
    return sorted(top, key=lambda f: f.round_num), flags


def highlights(match: MatchView) -> list[Highlight]:
    """Good moments, so the coaching isn't only negative."""
    out: list[Highlight] = []
    for r in match.rounds:
        n = len(r.my_kills)
        if n >= 3:
            out.append(Highlight(r.num, f"{n}-kill round ({r.my_weapon})"))
        if r.won and r.my_death is None:
            for ally, enemy, _ in alive_after_kills(match, r):
                if ally == 1 and enemy >= 2:
                    out.append(Highlight(r.num, f"Won a 1v{enemy} clutch"))
                    break
    return out

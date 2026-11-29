"""Builds the anonymized coaching packet. No real player names or IDs leave your PC."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

from ..analysis.scoring import Highlight, RoundFlag
from ..analysis.timeline import MatchView, RoundView, fmt_ms


@dataclass
class FrameRef:
    path: Path
    offset_s: float


@dataclass
class RoundMedia:
    clip: Path | None = None
    frames: list[FrameRef] = field(default_factory=list)


def _timeline(m: MatchView, r: RoundView) -> list[str]:
    events: list[tuple[int, str]] = []
    for k in r.kills:
        where = m.callout(*k.victim_xy)
        killer_pos = k.positions.get(k.killer or "")
        kw = f", killer at {m.callout(killer_pos[0], killer_pos[1])}" if killer_pos else ""
        events.append((k.round_ms, f"{fmt_ms(k.round_ms)} {m.label(k.killer)} killed {m.label(k.victim)} "
                                   f"with {k.weapon} (victim at {where}{kw})"))
    if r.plant_ms:
        events.append((r.plant_ms, f"{fmt_ms(r.plant_ms)} Spike planted on {r.plant_site or '?'} by {m.label(r.planter)}"))
    if r.defuse_ms:
        events.append((r.defuse_ms, f"{fmt_ms(r.defuse_ms)} Spike defused by {m.label(r.defuser)}"))
    return [e for _, e in sorted(events, key=lambda e: e[0])]


def _death_snapshot(m: MatchView, r: RoundView) -> dict | None:
    d = r.my_death
    if d is None:
        return None
    me_x, me_y = d.victim_xy
    killer = d.positions.get(d.killer or "")
    allies, enemies = [], []
    for puuid, (x, y, _view) in d.positions.items():
        if puuid in (m.me, d.victim):
            continue
        entry = {"who": m.label(puuid), "where": m.callout(x, y), "distance_m": round(math.hypot(x - me_x, y - me_y) / 100)}
        (allies if m.is_ally(puuid) else enemies).append(entry)
    return {
        "time": fmt_ms(d.round_ms),
        "killer": m.label(d.killer),
        "weapon": d.weapon,
        "your_location": m.callout(me_x, me_y),
        "killer_location": m.callout(killer[0], killer[1]) if killer else None,
        "distance_to_killer_m": round(math.hypot(killer[0] - me_x, killer[1] - me_y) / 100) if killer else None,
        "allies_alive": allies,
        "enemies_alive": enemies,
    }


def _overview_line(m: MatchView, r: RoundView, f: RoundFlag, flagged: bool) -> str:
    d = r.my_death
    died = f"died {fmt_ms(d.round_ms)} to {m.label(d.killer)}" if d else "survived"
    if d and f.traded is not None:
        died += " (traded)" if f.traded else " (untraded)"
    if "first_death" in f.codes:
        died += " first-death"
    return (
        f"R{r.num + 1} {r.my_side} {'W' if r.won else 'L'} ({r.result_code}) | "
        f"you {r.my_buy} {r.my_loadout} {r.my_weapon} | team {r.team_buy} vs enemy {r.enemy_buy} | "
        f"K{len(r.my_kills)} dmg {r.my_damage} | {died}" + (" | FLAGGED" if flagged else "")
    )


def build_packet(
    m: MatchView,
    selected: list[RoundFlag],
    all_flags: list[RoundFlag],
    highs: list[Highlight],
    media: dict[int, RoundMedia],
) -> dict:
    me = m.players[m.me]
    stats = me.stats
    total_dmg = sum(r.my_damage for r in m.rounds)
    flag_by = {f.round_num: f for f in all_flags}
    sel_nums = {f.round_num for f in selected}
    a, b = m.score
    rounds_by = {r.num: r for r in m.rounds}

    flagged = []
    for f in selected:
        r = rounds_by[f.round_num]
        shots = r.my_headshots + r.my_bodyshots + r.my_legshots
        rm = media.get(r.num)
        flagged.append(
            {
                "round": r.num + 1,
                "side": r.my_side,
                "result": ("Won" if r.won else "Lost") + f" ({r.result_code})",
                "detector_score": round(f.score, 2),
                "detector_reasons": f.reasons,
                "economy": {
                    "you": {"buy": r.my_buy, "loadout": r.my_loadout, "weapon": r.my_weapon, "credits_left": r.my_remaining},
                    "team_buy": r.team_buy, "team_loadout": r.team_loadout,
                    "enemy_buy": r.enemy_buy, "enemy_loadout": r.enemy_loadout,
                },
                "your_kills": len(r.my_kills),
                "your_damage": r.my_damage,
                "your_headshot_pct": round(100 * r.my_headshots / shots) if shots else None,
                "traded": f.traded,
                "max_player_advantage": f.max_advantage,
                "timeline": _timeline(m, r),
                "your_death": _death_snapshot(m, r),
                "frame_offsets_s": [fr.offset_s for fr in rm.frames] if rm else [],
            }
        )

    return {
        "match": {
            "map": m.map.name,
            "mode": m.queue or "unknown",
            "result": f"{m.result} {a}-{b}",
            "your_agent": m.agent(m.me),
            "your_kda": f"{stats.kills}/{stats.deaths}/{stats.assists}" if stats else None,
            "your_adr": round(total_dmg / len(m.rounds)) if m.rounds else None,
            "first_half_side": m.side_for(m.my_team, 0),
            "rounds": len(m.rounds),
        },
        "rounds_overview": [_overview_line(m, r, flag_by[r.num], r.num in sel_nums) for r in m.rounds],
        "flagged_rounds": flagged,
        "highlights": [f"R{h.round_num + 1}: {h.text}" for h in highs],
    }

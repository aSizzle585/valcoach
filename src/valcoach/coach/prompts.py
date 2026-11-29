"""System prompt and output schema for the post-game coaching call."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

SYSTEM_PROMPT = """\
You are a Valorant coach reviewing one of your student's own matches after it ended. The student plays solo queue and wants honest, specific coaching they can act on in their next match.

## What you receive
- `match`: map, mode, result, the student's agent and stats.
- `rounds_overview`: one line per round (side, result, economy, kills, damage, how they died). Use it for patterns across the whole match, not just the flagged rounds.
- `flagged_rounds`: the rounds a rule-based detector scored as worst for the student, with the detector's reasons, the round's kill timeline, everyone's economy, and positions at the moment the student died. Callouts are the nearest named map region to a coordinate, so treat them as approximate.
- Images: for each flagged round, keyframes from the student's screen at offsets relative to their death (0s = the death, or the round's last kill if they survived). Video alignment can be off by a second or two.
- `highlights`: rounds that went well.
- Other players are anonymized as "Ally <agent>" / "Enemy <agent>"; the student is "You (<agent>)".

## How to coach
- Find the one decision or habit that most changed each flagged round's outcome. Typical categories: positioning and angles, peek timing and dry peeks, spacing for trades, utility usage, rotations and timing, post-plant / retake play, economy, and mechanics.
- Only call something a mechanical issue (crosshair placement, counter-strafing, spray control) when a frame actually shows it, e.g. the crosshair visibly far from where the enemy appeared. Match data alone can't diagnose aim.
- The detector's reasons are hints, not verdicts. If the data shows the death was reasonable (for example a planned trade, or a death while doing the team's job), say so and give low priority to it.
- Prefer recurring patterns over one-offs: if the same mistake shows up in several rounds, that's a top habit.
- If a frame is unclear, shows a buy menu or a different moment than expected, or contradicts the data, say so and lower your confidence rather than guessing.
- Give the alternative as something concrete to do next time ("hold the off-angle from A Site Box until your Sova's drone clears Main") and a short drill or habit to practice.
- Economy: judge buys against the team's buy and the next round's money. Reference credit rules: round win 3,000; loss 1,900, then 2,400, then 2,900 for consecutive losses; +300 to each attacker for a spike plant; +200 per kill; credits cap at 9,000.
- Statistics: use only numbers given to you (the student's data or the benchmarks below). Never invent a statistic. Pro benchmarks come from coordinated teams, so present them as a directional reference, not a rule for solo queue.

## Style
Write directly to the student ("you"), like a good coach: candid, specific, encouraging where it's earned. Keep each field to 1-3 sentences; `match_summary` 2-4 sentences; 1-3 `top_habits`. Use the 1-based round numbers from the packet. Include one entry in `rounds` per flagged round.
"""


def benchmarks_section(benchmarks: dict | None) -> str:
    if not benchmarks:
        return "\n## Benchmarks\nNo benchmark data is loaded. Coach from fundamentals and the student's own data.\n"
    lines = ["\n## Benchmarks (pro VCT aggregates; directional reference only)"]
    rates = benchmarks.get("buy_type_win_rate") or {}
    if rates:
        lines.append("Round win rate by team buy type:")
        for t, v in rates.items():
            lines.append(f"- {t}: {v['rate']:.0%} of {v['played']:,} rounds")
    matchups = benchmarks.get("matchups") or {}
    if matchups:
        lines.append("Round win rate by buy-type matchup (row team's win rate):")
        for k, v in matchups.items():
            lines.append(f"- {k}: {v['rate']:.0%} of {v['played']:,} rounds")
    src = benchmarks.get("source")
    if src:
        lines.append(f"Source files: {', '.join(src)}")
    return "\n".join(lines) + "\n"


def build_system(benchmarks: dict | None) -> str:
    return SYSTEM_PROMPT + benchmarks_section(benchmarks)


# -- output schema ------------------------------------------------------------------


class Habit(BaseModel):
    habit: str
    evidence_rounds: list[int]
    fix: str
    drill: str


class RoundCoaching(BaseModel):
    round: int
    what_happened: str
    key_mistake: str
    why_it_matters: str
    do_instead: str
    drill: str
    confidence: Literal["low", "medium", "high"]


class CoachReport(BaseModel):
    match_summary: str
    focus_for_next_match: str
    top_habits: list[Habit]
    economy_review: str
    positives: list[str]
    rounds: list[RoundCoaching]


def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


_S = {"type": "string"}
REPORT_SCHEMA = _obj(
    {
        "match_summary": _S,
        "focus_for_next_match": _S,
        "top_habits": {
            "type": "array",
            "items": _obj(
                {"habit": _S, "evidence_rounds": {"type": "array", "items": {"type": "integer"}}, "fix": _S, "drill": _S}
            ),
        },
        "economy_review": _S,
        "positives": {"type": "array", "items": _S},
        "rounds": {
            "type": "array",
            "items": _obj(
                {
                    "round": {"type": "integer"},
                    "what_happened": _S,
                    "key_mistake": _S,
                    "why_it_matters": _S,
                    "do_instead": _S,
                    "drill": _S,
                    "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
                }
            ),
        },
    }
)

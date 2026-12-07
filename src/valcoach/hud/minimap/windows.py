"""Which frames the minimap tracker reads: windows around protected moments, live rounds only, and
only while you're alive (after your death the minimap follows the teammate you spectate).

`plan(events)` turns the HUD pass's events into one job per round: the round's span and the
merged windows inside it. `full=True` tracks every alive live-round frame instead (the accuracy
harness uses it to measure against every kill in the answer key).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ...clipper.moments import PROTECT, windows

ROUND_MAX_S = 145.0      # 100 s clock + 45 s spike: a round can't run longer
MIN_WINDOW_S = 1.0


@dataclass
class RoundPlan:
    round: int
    start: float                                  # live round: clock start ...
    end: float                                    # ... to round end (or your death)
    windows: list[tuple[float, float]] = field(default_factory=list)

    @property
    def seconds(self) -> float:
        return sum(b - a for a, b in self.windows)


def _alive_spans(start: float, end: float, deaths: list[float], revives: list[float]) -> list[tuple[float, float]]:
    spans, t, alive = [], start, True
    marks = sorted([(d, "death") for d in deaths] + [(r, "revive") for r in revives])
    for tm, kind in marks:
        if not start <= tm <= end:
            continue
        if kind == "death" and alive:
            spans.append((t, tm))
            alive = False
        elif kind == "revive" and not alive:
            t, alive = tm, True
    if alive:
        spans.append((t, end))
    return [(a, b) for a, b in spans if b - a > 0]


def plan(events, full: bool = False, protect: dict = PROTECT) -> list[RoundPlan]:
    """`events`: events.model.MatchEvents (or anything with `.of(kind)`)."""
    starts = sorted(e.t for e in events.of("round_start"))
    ends = sorted(e.t for e in events.of("round_end"))
    deaths = [e.t for e in events.of("my_death")]
    revives = [e.t for e in events.of("revive")]
    moments = [e for e in events.events if e.kind in protect]
    out = []
    for k, s in enumerate(starts):
        nxt = starts[k + 1] if k + 1 < len(starts) else float("inf")
        end = min([x for x in ends if s < x <= nxt] or [min(nxt, s + ROUND_MAX_S)])
        alive = _alive_spans(s, end, deaths, revives)
        if full:
            wins = alive
        else:
            near = [e for e in moments if s - protect[e.kind][0] <= e.t <= end + protect[e.kind][1]]
            wins = []
            for a, b in windows(near, protect):
                for x, y in alive:
                    lo, hi = max(a, x), min(b, y)
                    if hi - lo >= MIN_WINDOW_S:
                        wins.append((lo, hi))
        if wins:
            out.append(RoundPlan(k + 1, s, end, wins))
    return out

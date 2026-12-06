"""Events: what happened when, on the recorder's clock (seconds).

An event's time is the midpoint between the last frame without it and the first frame with it
(`first_seen - 0.5 / fps`), so the HUD rate's half-frame bias doesn't accumulate in any event type.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

LIVE_KINDS = ("round_start", "round_end", "my_kill", "my_death")


@dataclass(frozen=True)
class Event:
    kind: str
    t: float
    data: dict = field(default_factory=dict)
    conf: float = 1.0

    def to_json(self) -> dict:
        d = asdict(self)
        d["t"] = round(self.t, 3)
        return d


@dataclass
class MatchEvents:
    events: list[Event] = field(default_factory=list)
    ticks: list[dict] = field(default_factory=list)      # 1 Hz post-match timeline

    def of(self, kind: str) -> list[Event]:
        return [e for e in self.events if e.kind == kind]

    def add(self, e: Event) -> Event:
        self.events.append(e)
        return e

    def sort(self) -> None:
        self.events.sort(key=lambda e: e.t)

    def to_json(self) -> dict:
        return {"events": [e.to_json() for e in sorted(self.events, key=lambda e: e.t)], "ticks": self.ticks}

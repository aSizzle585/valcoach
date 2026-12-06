"""Events builder: HUD views in, events out. One builder serves both uses:

- **live** (`full=False`): only the readers needed to protect segments (top bar + kill feed) and
  only kills, deaths and round boundaries (plants come free with the top bar);
- **post-match batch** (`full=True`): also the bottom bar and the combat report, a 1 Hz timeline,
  buy-phase credits, combat reports, ultimate-ready and ability use.

`feed(view)` returns the events it can confirm at that frame, so the orchestrator (Phase 4) can
protect segments as they happen. `finish()` returns everything.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from ..hud.layout import View
from ..hud.readers import killfeed, timer_score
from .killfeed import SlotTracker
from .model import Event, MatchEvents
from .rounds import RoundTracker


@dataclass
class Reading:
    t: float
    index: int
    top: timer_score.TopBar
    feed: list = field(default_factory=list)
    bottom: object | None = None
    combat: object | None = None


class Builder:
    def __init__(self, fps: float = 4.0, full: bool = False):
        self.fps, self.full = fps, full
        self.half = 0.5 / fps
        self.rounds = RoundTracker(fps)
        self.kills = SlotTracker("kill", window=int(2 * fps), hold=2)
        self.deaths = SlotTracker("death", window=int(2 * fps), hold=2)
        self.out = MatchEvents()
        self.post = None
        if full:
            from .postmatch import PostMatch

            self.post = PostMatch(fps)
        self._t: dict[int, float] = {}

    def read(self, view: View) -> Reading:
        rd = Reading(view.t, view.index, timer_score.read(view), killfeed.entries(view.ref("killfeed")))
        if self.full:
            from ..hud.readers import bottom, combat

            rd.bottom = bottom.read(view)
            rd.combat = combat.read(view)
        return rd

    def feed(self, view: View) -> list[Event]:
        return self.feed_reading(self.read(view))

    def feed_reading(self, rd: Reading) -> list[Event]:
        new = self.rounds.feed(rd.t, rd.top)
        self._t[rd.index] = rd.t
        if len(self._t) > 64:
            for k in sorted(self._t)[:-32]:
                del self._t[k]
        for kind, tr in (("my_kill", self.kills), ("my_death", self.deaths)):
            for i in tr.feed(rd.index, rd.feed):
                t = self._t.get(i, rd.t - (rd.index - i) / self.fps) - self.half
                new.append(Event(kind, t, {"round": self.rounds.round}))
        if self.post is not None:
            new += self.post.feed(rd, new, self.rounds)
        for e in new:
            self.out.add(e)
        return new

    def finish(self) -> MatchEvents:
        if self.post is not None:
            for e in self.post.finish(self.out):
                self.out.add(e)
            self.out.ticks = self.post.ticks
        self.out.sort()
        return self.out


def build_from_views(views: Iterable[View], full: bool = True, fps: float = 4.0, keep_readings: bool = False
                     ) -> tuple[MatchEvents, list[Reading] | None]:
    b = Builder(fps, full)
    readings: list[Reading] | None = [] if keep_readings else None
    for v in views:
        rd = b.read(v)
        b.feed_reading(rd)
        if readings is not None:
            readings.append(_light(rd))
    return b.finish(), readings


def _light(rd: Reading) -> Reading:
    """Readings kept for scoring hold only the small fields."""
    return Reading(rd.t, rd.index, rd.top, rd.feed, rd.bottom, None)

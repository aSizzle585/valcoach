"""Round state machine: round starts, ends (with the winner), and plants, from the top bar.

- **Round start** (the round clock starting, i.e. the end of the buy phase): every timer read votes
  for `start = t - (ROUND_TIME - value) + DISPLAY_FLOOR`. A round is a tight cluster of votes that includes values
  >= 50 (the buy-phase countdown never gets there) from at least 3 different values (a running
  clock; a display frozen after a defuse votes for a start that slides with time). Single frames are
  noisy (the translucent box shows the scene behind it); the cluster isn't. Emitted once the
  cluster has `MIN_VOTES` votes, at the cluster's median.
  The clock shows whole seconds rounded down (value v is on screen while v..v+1 s remain), so a
  read dates the start half a second early on average: `DISPLAY_FLOOR` adds it back. Measured on
  the development match: without it every other event (kills, deaths, plants, ends) landed
  +0.5..0.8 s after the start-aligned answer key; with it they land within about 0.3 s.
- **Round end**: evidence is the score changing (+1 on exactly one side, read the same on two frames
  in a row: that also says who won) or the end-of-round countdown (<= 8 s, two frames in a row).
  The HUD reacts up to ~2 s late or reads badly in that moment, so the end is dated midway between
  the last frame the round was visibly still running (the clock matching the round start, or the
  spike icon) and the first frame of evidence. When the countdown comes first, the end waits up to
  `WAIT_FOR_SCORE` s for the score to say who won.
- **Plant**: the spike icon replaces the timer. It fades in, so it can show for one frame, vanish
  for a few, then stay: two spike frames within `PLANT_WINDOW` s, dated at the first.

Incremental: `feed(t, topbar)` returns the events it can confirm now; batch = feed every frame.
"""

from __future__ import annotations

import statistics
from collections import deque

from ..hud.readers.timer_score import TopBar
from .model import Event

ROUND_TIME = 100.0
DISPLAY_FLOOR = 0.5
CLUSTER_GAP = 1.5         # votes whose start estimates are closer than this belong together
MIN_VOTES = 8
MIN_DISTINCT = 3
MIN_TOP_VALUE = 50
END_COUNTDOWN = 8         # the end-of-round countdown starts at ~7 s
STABLE = 2                # frames a new score / countdown must be read the same in a row
WAIT_FOR_SCORE = 3.0
PLANT_WINDOW = 1.25
MAX_GAP = 2.5             # longer than this between "running" and "evidence": date by the evidence


class RoundTracker:
    def __init__(self, fps: float = 4.0):
        self.half = 0.5 / fps
        self.votes: deque = deque()          # (start_estimate, value, t)
        self.starts: list[float] = []
        self.in_round = False
        self.round = 0
        self.score: tuple[int, int] | None = None
        self._cand_score: tuple[tuple[int, int], int, float] | None = None   # (score, frames, first t)
        self.planted = False
        self._spikes: deque = deque()
        self._last_running: float | None = None
        self._countdown: tuple[int, float] = (0, 0.0)
        self._ending: dict | None = None     # countdown seen, waiting for the score

    # -- round start ---------------------------------------------------------------------------
    def _round_start(self, t: float, top: TopBar) -> Event | None:
        if top.timer_s is None or not (0 < top.timer_s <= ROUND_TIME):
            return None
        self.votes.append((t - (ROUND_TIME - top.timer_s) + DISPLAY_FLOOR, top.timer_s, t))
        while self.votes and self.votes[0][2] < t - 30:
            self.votes.popleft()
        est = self.votes[-1][0]
        vals = sorted(v[0] for v in self.votes)
        i = vals.index(est)
        lo = hi = i
        while lo > 0 and vals[lo] - vals[lo - 1] <= CLUSTER_GAP:
            lo -= 1
        while hi < len(vals) - 1 and vals[hi + 1] - vals[hi] <= CLUSTER_GAP:
            hi += 1
        group = [v for v in self.votes if vals[lo] <= v[0] <= vals[hi]]
        if (len(group) < MIN_VOTES or max(v[1] for v in group) < MIN_TOP_VALUE
                or len({v[1] for v in group}) < MIN_DISTINCT):
            return None
        start = statistics.median(v[0] for v in group)
        if any(abs(start - s) < 10 for s in self.starts):
            return None
        self.starts.append(start)
        self.round += 1
        self.in_round, self.planted, self._ending = True, False, None
        self._spikes.clear()
        self._last_running = None
        self._countdown = (0, 0.0)
        return Event("round_start", start, {"round": self.round}, conf=min(1.0, len(group) / 20))

    # -- round end -----------------------------------------------------------------------------
    def _end_time(self, evidence_t: float) -> float:
        lr = self._last_running
        if lr is None or not (0 < evidence_t - lr <= MAX_GAP):
            return evidence_t - self.half
        return (lr + evidence_t) / 2

    def _emit_end(self, evidence_t: float, won: bool | None, how: str) -> Event:
        self.in_round, self._ending = False, None
        return Event("round_end", self._end_time(evidence_t),
                     {"round": self.round, "won": won, "score": list(self.score or ()), "how": how,
                      "planted": self.planted})

    def _score_change(self, t: float, top: TopBar) -> tuple[tuple[int, int], float] | None:
        """A new score read the same on STABLE frames in a row: (delta, first t), once."""
        sc = top.score
        if sc[0] is None or sc[1] is None:
            return None
        if self.score is None:
            self.score = sc
            return None
        if sc == self.score:
            self._cand_score = None
            return None
        if self._cand_score and self._cand_score[0] == sc:
            self._cand_score = (sc, self._cand_score[1] + 1, self._cand_score[2])
        else:
            self._cand_score = (sc, 1, t)
        new, n, first = self._cand_score
        d = (new[0] - self.score[0], new[1] - self.score[1])
        if n >= STABLE and d in ((1, 0), (0, 1)):
            self.score, self._cand_score = new, None
            return d, first
        if n >= 4 * STABLE:  # a different score, stable: resync without an event (misread or reconnect)
            self.score, self._cand_score = new, None
        return None

    # -- the one entry point -------------------------------------------------------------------
    def feed(self, t: float, top: TopBar) -> list[Event]:
        out: list[Event] = []
        e = self._round_start(t, top)
        if e:
            out.append(e)
        if self.in_round and self._ending is None:
            start = self.starts[-1]
            running = top.spike or (top.timer_s is not None and top.timer_s > END_COUNTDOWN
                                    and abs(top.timer_s + DISPLAY_FLOOR - (ROUND_TIME - (t - start))) <= 1.5)
            if running:
                self._last_running = t
            # Plant: two spike frames within PLANT_WINDOW, dated at the first.
            if top.spike and not self.planted:
                self._spikes.append(t)
                while self._spikes and self._spikes[0] < t - PLANT_WINDOW:
                    self._spikes.popleft()
                if len(self._spikes) >= 2:
                    self.planted = True
                    out.append(Event("plant", self._spikes[0] - self.half, {"round": self.round}))
            # End-of-round countdown.
            short = top.timer_s is not None and top.timer_s <= END_COUNTDOWN and not top.spike
            n, first = self._countdown
            self._countdown = (n + 1, first if n else t) if short else (0, 0.0)
            if self._countdown[0] >= STABLE and self._last_running is not None:
                self._ending = {"evidence": self._countdown[1], "deadline": t + WAIT_FOR_SCORE}
        ch = self._score_change(t, top)
        if ch and self.in_round:
            d, first = ch
            ev_t = min(first, self._ending["evidence"]) if self._ending else first
            out.append(self._emit_end(ev_t, won=d == (1, 0), how="score"))
        elif self._ending and t >= self._ending["deadline"]:
            out.append(self._emit_end(self._ending["evidence"], won=None, how="countdown"))
        return out

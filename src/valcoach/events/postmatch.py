"""Post-match additions to the events: a 1 Hz timeline, buy-phase credits, combat reports,
ultimate-ready and ability use. Runs inside the batch builder, after the live trackers.

Bottom-bar values are yours only while you're alive: after your death the bar shows the player you
spectate, so they are ignored from your death until the next round starts.
"""

from __future__ import annotations

from collections import Counter

from .model import Event, MatchEvents

BUY_READ_S = 3.0            # credits after buying: reads in the first seconds of the round
REPORT_WINDOW_S = (0.75, 12.0)
STABLE = 2


class PostMatch:
    def __init__(self, fps: float = 4.0):
        self.fps = fps
        self.ticks: list[dict] = []
        self._next_tick = None
        self.alive = True
        self.round = 0
        self.round_start: float | None = None
        self._recent_credits: list[tuple[float, int]] = []   # (t, credits) while alive, last 10 s
        self._credits: list[int] = []
        self._buy_done = True
        self._deaths: list[float] = []
        self._reports: list = []           # (t, CombatReport) after the latest death
        self._ult = (None, 0)              # (ready?, frames in a row)
        self._ult_ready = False
        self._charges: list[tuple] = []

    def _flush_report(self) -> list[Event]:
        if not self._reports:
            return []
        rep, _ = Counter((r.dealt, r.taken) for _, r in self._reports).most_common(1)[0]
        t = self._reports[0][0]
        self._reports = []
        deaths = sum(1 for d in self._deaths if self.round_start is not None and d >= self.round_start)
        return [Event("combat_report", t, {"round": self.round, "dealt": list(rep[0]), "taken": list(rep[1]),
                                           "dealt_total": sum(rep[0]), "taken_total": sum(rep[1]),
                                           "deaths_in_round": deaths})]

    def feed(self, rd, new_events: list[Event], rounds) -> list[Event]:
        out: list[Event] = []
        for e in new_events:
            if e.kind == "round_start":
                out += self._flush_report()
                self.round, self.round_start, self.alive = e.data["round"], e.t, True
                # The start is confirmed seconds late: take the reads already seen since then.
                self._credits = [c for tc, c in self._recent_credits if e.t <= tc <= e.t + BUY_READ_S]
                self._buy_done = False
                self._charges = []
            elif e.kind == "my_death":
                out += self._flush_report()
                self.alive = False
                self._deaths.append(e.t)
        t = rd.t
        b = rd.bottom
        if b is not None and b.credits is not None and self.alive:
            self._recent_credits.append((t, b.credits))
            self._recent_credits = [x for x in self._recent_credits if x[0] >= t - 10]
        # Buy phase: the credits you kept, read in the first seconds of the round.
        if not self._buy_done and self.round_start is not None:
            if b is not None and b.credits is not None and self.alive and t <= self.round_start + BUY_READ_S:
                self._credits.append(b.credits)
            if t > self.round_start + BUY_READ_S:
                self._buy_done = True
                if self._credits:
                    v = Counter(self._credits).most_common(1)[0][0]
                    out.append(Event("buy_phase", self.round_start, {"round": self.round, "credits_after_buy": v}))
        # Combat report: shown while you're dead.
        if self._deaths and not self.alive and rd.combat is not None:
            since = t - self._deaths[-1]
            if REPORT_WINDOW_S[0] <= since <= REPORT_WINDOW_S[1]:
                self._reports.append((t, rd.combat))
        if b is not None and self.alive and rounds.in_round:
            # Ultimate ready (stable).
            r = b.ult_ready if b.ult_points is not None else None
            if r is not None:
                prev, n = self._ult
                self._ult = (r, n + 1 if prev == r else 1)
                if self._ult[1] == STABLE and r != self._ult_ready:
                    self._ult_ready = r
                    if r:
                        out.append(Event("ult_ready", t - (STABLE - 0.5) / self.fps, {"round": self.round}))
            # Ability use: a slot's lit charges drop by one and stay down.
            if all(c is not None for c in b.charges):
                self._charges.append((t, b.charges))
                self._charges = self._charges[-(STABLE + 1):]
                if len(self._charges) == STABLE + 1:
                    (_, before), *after = self._charges
                    for k in range(len(before)):
                        if all(a[1][k] == before[k] - 1 for a in after):
                            out.append(Event("util_used", after[0][0] - 0.5 / self.fps,
                                             {"round": self.round, "slot": "CQE"[k]}))
                            self._charges = self._charges[-1:]
                            break
        # 1 Hz timeline.
        if self._next_tick is None:
            self._next_tick = float(int(t))
        if t >= self._next_tick:
            self._next_tick = float(int(t)) + 1.0
            top = rd.top
            self.ticks.append({
                "t": round(t, 2), "round": self.round, "in_round": rounds.in_round, "planted": rounds.planted,
                "round_clock": top.timer_s, "allies_alive": top.allies_alive, "enemies_alive": top.enemies_alive,
                "alive": self.alive,
                "health": b.health if (b and self.alive) else None,
                "credits": b.credits if (b and self.alive) else None,
                "charges": list(b.charges) if (b and self.alive) else None,
                "ult_points": b.ult_points if (b and self.alive) else None,
                "ult_max": b.ult_max if (b and self.alive) else None,
            })
        return out

    def finish(self, events: MatchEvents) -> list[Event]:
        return self._flush_report()


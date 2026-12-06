"""events/: the round state machine, the builder and the post-match additions, on synthetic reads."""

from __future__ import annotations

import math
import random

import pytest

from valcoach.events.builder import Builder, Reading
from valcoach.events.rounds import WAIT_FOR_SCORE, RoundTracker
from valcoach.hud.readers.bottom import Bottom
from valcoach.hud.readers.combat import CombatReport
from valcoach.hud.readers.killfeed import Entry
from valcoach.hud.readers.timer_score import TopBar

FPS = 4


def top(timer=None, score=(0, 0), spike=False, alive=(5, 5)):
    return TopBar(timer, None, 1.0, spike, score, *alive)


def match(start=30.0, end=75.0, won=True, plant=None, drop=0.3, frozen=None, score_readable=True, seed=1):
    """A buy phase, one round from `start` to `end`, the end countdown, the next buy phase.
    The clock shows whole seconds rounded down; `drop` of the reads fail (the translucent box)."""
    rng = random.Random(seed)
    out = []
    after = (1, 0) if won else (0, 1)
    for i in range(int(120 * FPS)):
        t = i / FPS
        if t < start:
            tm, sc, sp = math.floor(start - t), (0, 0), False                # buy phase countdown
        elif t < end:
            sp = plant is not None and t >= plant and not (plant + 0.25 <= t < plant + 1.0)  # fade-in flicker
            tm, sc = (None if sp else math.floor(100 - (t - start))), (0, 0)
        elif frozen and t < end + 3:
            tm, sc, sp = frozen, after, False                                 # a display frozen after the end
        else:
            tm, sc, sp = max(0, math.floor(7 - (t - end))), after, False      # end-of-round countdown
        if t >= end and not score_readable:
            sc = (None, None)
        if rng.random() < drop:
            tm = None
        out.append((t, top(tm, sc, sp)))
    return out


def run(frames):
    rt = RoundTracker(FPS)
    return [e for t, tb in frames for e in rt.feed(t, tb)]


def test_round_start_end_and_winner():
    ev = run(match())
    kinds = [e.kind for e in ev]
    assert kinds == ["round_start", "round_end"]
    assert ev[0].t == pytest.approx(30.0, abs=0.3)
    assert ev[1].t == pytest.approx(75.0, abs=0.3) and ev[1].data["won"] is True and ev[1].data["how"] == "score"
    lost = run(match(won=False))
    assert lost[1].data["won"] is False and lost[1].data["score"] == [0, 1]


def test_a_frozen_display_is_not_a_round():
    # After a defuse the clock can freeze: each frame then votes for a start 0.25 s later.
    ev = run(match(frozen=72))
    assert [e.kind for e in ev] == ["round_start", "round_end"]


def test_countdown_ends_the_round_when_the_score_is_unreadable():
    ev = run(match(score_readable=False, drop=0.0))
    end = [e for e in ev if e.kind == "round_end"]
    assert len(end) == 1 and end[0].data["won"] is None and end[0].data["how"] == "countdown"
    assert end[0].t == pytest.approx(75.0, abs=0.3)


def test_the_countdown_waits_for_the_score_to_name_the_winner():
    assert WAIT_FOR_SCORE >= 2
    frames = match(drop=0.0)
    # The score only reads 1.5 s after the countdown appears.
    frames = [(t, top(tb.timer_s, (0, 0) if 75 <= t < 76.5 else tb.score, tb.spike)) for t, tb in frames]
    end = [e for e in run(frames) if e.kind == "round_end"][0]
    assert end.data["won"] is True and end.t == pytest.approx(75.0, abs=0.3)


def test_plant_survives_the_icon_fading_in():
    ev = run(match(plant=50.0, drop=0.0))
    plant = [e for e in ev if e.kind == "plant"]
    assert len(plant) == 1 and plant[0].t == pytest.approx(50.0 - 0.5 / FPS)
    assert [e for e in ev if e.kind == "round_end"][0].data["planted"] is True


def test_buy_phase_alone_is_not_a_round():
    frames = [(i / FPS, top(math.floor(30 - i / FPS))) for i in range(30 * FPS)]
    assert run(frames) == []


def _reading(i, tb, feed=(), b=None, c=None):
    return Reading(i / FPS, i, tb, list(feed), b, c)


def test_builder_live_subset_and_post_match_additions():
    frames = match(start=30.0, end=75.0, drop=0.0)
    b = Builder(FPS, full=True)
    me_dead = False
    for i, (t, tb) in enumerate(frames):
        feed, bot, rep = [], None, None
        if 40.0 <= t < 44.0:
            feed = [Entry(0, False, True, False)]           # your kill
        if 60.0 <= t < 66.0:
            feed = [Entry(1, True, False, True)]            # your death
            me_dead = True
        if 30.0 <= t < 60.0:
            bot = Bottom(100, 25, 850 if t < 33 else 50, (1, 1 if t < 50 else 0, 1), 7 if t < 45 else 8, 8)
        if me_dead and 62.0 <= t < 70.0:
            rep = CombatReport((64, 90), (153, 0))
        b.feed_reading(_reading(i, tb, feed, bot, rep))
    ev = b.finish()
    kill, death = ev.of("my_kill"), ev.of("my_death")
    assert len(kill) == 1 and kill[0].t == pytest.approx(40.0 - 0.5 / FPS)
    assert len(death) == 1 and death[0].t == pytest.approx(60.0 - 0.5 / FPS)
    buy = ev.of("buy_phase")
    assert len(buy) == 1 and buy[0].data["credits_after_buy"] == 850  # read before the start was confirmed
    rep = ev.of("combat_report")
    assert len(rep) == 1 and rep[0].data["dealt_total"] == 154 and rep[0].data["taken_total"] == 153
    assert [e.data["slot"] for e in ev.of("util_used")] == ["Q"]
    assert len(ev.of("ult_ready")) == 1
    # The 1 Hz timeline drops the bottom bar while you're dead (it shows the player you spectate).
    ticks = {round(tk["t"]): tk for tk in ev.ticks}
    assert ticks[35]["health"] == 100 and ticks[35]["alive"] and ticks[62]["health"] is None
    assert [e.t for e in ev.events] == sorted(e.t for e in ev.events)


def test_live_builder_skips_the_post_match_readers():
    b = Builder(FPS, full=False)
    assert b.post is None
    for i, (t, tb) in enumerate(match(drop=0.0)):
        b.feed_reading(_reading(i, tb))
    assert {e.kind for e in b.finish().events} == {"round_start", "round_end"}

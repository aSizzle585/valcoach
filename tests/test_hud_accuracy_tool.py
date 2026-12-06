"""tools/hud_accuracy.py: answer-key truth, event matching and the one-offset alignment."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import hud_accuracy as H  # noqa: E402

from valcoach.events.model import Event, MatchEvents  # noqa: E402


def test_truth_from_the_committed_answer_key():
    tr = H.load_truth(H.V01_KEY)
    assert len(tr.rounds) == 7 and len(tr.kills) == 7 and len(tr.deaths) == 7  # Clove revive: 2 deaths in a round
    assert [r.end_kind for r in tr.rounds].count("defuse") == 4
    assert all(r.score_before[0] + r.score_before[1] == r.num - 1 for r in tr.rounds)
    assert all("me" not in d["dealt"] for d in tr.damage)  # self-damage isn't damage to an enemy


def test_matching_is_one_to_one_within_tolerance():
    m = H.match_events([1.0, 1.1, 5.0, 9.0], [1.05, 5.6, 20.0], tol=1.0)
    assert (m["matched"], m["recall"], m["precision"]) == (2, 0.667, 0.5)
    assert m["missed"] == [20.0] and sorted(m["false"]) == [1.1, 9.0]


def test_one_offset_aligns_every_round_start():
    truth = [10.0, 110.0, 230.0, 340.0]
    found = [t + 64.9 + e for t, e in zip(truth, (0.1, -0.1, 0.05, 0.0))] + [500.0]
    assert H.fit_offset(found, truth) == pytest.approx(64.9, abs=0.06)
    assert H.fit_offset([], truth) is None


def test_scoring_reports_every_event_type():
    tr = H.load_truth(H.V01_KEY)
    off = 1.3
    ev = MatchEvents()
    for r in tr.rounds:
        ev.add(Event("round_start", r.start + off, {"round": r.num}))
        if r.end is not None:
            ev.add(Event("round_end", r.end + off + 0.2, {"round": r.num, "won": r.won}))
    for k in tr.kills:
        ev.add(Event("my_kill", k + off + 0.1))
    res = H.score(ev, None, tr)
    assert res["offset_s"] == pytest.approx(off, abs=0.01)
    assert res["round_starts"]["recall"] == 1.0 and res["round_ends"]["recall"] == 1.0
    assert res["my_kills"]["matched"] == 7 and res["my_deaths"]["found"] == 0
    assert res["round_won"] == {"checked": 7, "correct": 7}


def test_each_match_in_a_long_recording_is_scored_on_its_own():
    tr = H.load_truth(H.V01_KEY)
    ev, n = MatchEvents(), 0
    for off in (1.3, 3000.0):                      # the same match played twice, 50 minutes apart
        for r in tr.rounds:
            n += 1                                 # the builder numbers rounds across the whole recording
            ev.add(Event("round_start", r.start + off, {"round": n}))
            ev.add(Event("round_end", r.end + off, {"round": n, "won": r.won}))
        for k in tr.kills:
            ev.add(Event("my_kill", k + off))
    ev.sort()
    second = H.score(ev, None, tr, lo=2900, hi=3100)
    assert second["offset_s"] == pytest.approx(3000.0)
    assert second["my_kills"]["found"] == 7 and second["my_kills"]["false"] == []   # the first match isn't counted
    assert second["round_won"] == {"checked": 7, "correct": 7}
    absent = H.score(ev, None, tr, lo=1000, hi=2000)
    assert "not in this recording" in absent.get("error", "")

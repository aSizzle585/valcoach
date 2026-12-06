"""Kill-feed regression cases (hud/readers/killfeed.py + events/killfeed.py).

Fixture: v0.1 Haven recording, 639.0-641.75 s, names masked (tests/fixtures/masked/). One death
entry of yours is already on screen. The red damage vignette turns your yellow portrait orange
for three frames, then a second death entry appears. In Phase 0, counting every rise in "entries
showing your death" reported two new deaths here (the "false death"); only one happened.

Phase 3 adds tint compensation: the vignette-shifted portrait is still read (flagged `tinted`), so
the entry no longer drops out. Tinted-only reads may continue a known entry but never start one:
coral-red enemy bars overlap the shifted hues.
"""

import json
from pathlib import Path

import cv2

from valcoach.events.killfeed import SlotTracker, new_slot_events
from valcoach.hud.readers.killfeed import Entry, death_shown, entries

CASE = Path(__file__).resolve().parent / "fixtures" / "masked" / "killfeed_clove_double_death"


def _frames(tint_compensation: bool = True) -> list[list[Entry]]:
    out = []
    for f in sorted(CASE.glob("frame_*.png")):
        crop = cv2.imread(str(f))
        crop = cv2.copyMakeBorder(crop, 0, 250 - crop.shape[0], 0, 0, cv2.BORDER_CONSTANT)
        out.append(entries(crop, tint_compensation=tint_compensation))
    return out


def test_tint_compensation_keeps_the_entry_through_the_vignette():
    expected = json.loads((CASE / "expected.json").read_text())
    raw = [death_shown(f) for f in _frames(False)]
    assert raw == expected["me_victim_counts_v0"]            # the Phase 0 reads, dropout included
    comp = _frames(True)
    assert [death_shown(f) for f in comp] == [1, 1, 1, 1, 1, 1, 1, 1, 2, 2, 2, 1]
    assert [any(e.tinted for e in f) for f in comp] == [False] * 5 + [True] * 3 + [False] * 4


def test_one_new_death_with_and_without_compensation():
    expected = json.loads((CASE / "expected.json").read_text())
    lo, hi = expected["expected_new_death_frame_range"]
    for comp in (False, True):
        events = new_slot_events(_frames(comp), "death", prime=True)  # frame 0's death was already counted
        assert len(events) == expected["expected_new_deaths"]
        assert lo <= events[0] <= hi


def _feed(*slots_kinds, tinted=False):
    """One frame of synthetic entries: (slot, 'D' death | 'K' kill)."""
    return [Entry(s, k == "D", k == "K", False, tinted) for s, k in slots_kinds]


def test_slot_logic_unit_cases():
    ev = new_slot_events
    # entry readable, unreadable for 3 frames, readable again: one death, not two
    assert ev([_feed((1, "D"))] * 3 + [[]] * 3 + [_feed((1, "D"))] * 3, "death") == [0]
    # an old entry fades out while a new one appears lower down, then everything shifts up
    assert ev([_feed((0, "D"))] * 3 + [[]] * 2 + [_feed((2, "D"))] * 2 + [_feed((1, "D"))] * 3, "death") == [0, 5]
    # two kills 2 s apart while older entries shift up at the same moment
    assert ev([_feed((1, "K"))] * 4 + [_feed((0, "K"), (1, "K"))] * 4, "kill") == [0, 4]
    # a one-frame blip is not an event
    assert ev([[], _feed((0, "D")), [], []], "death") == []


def test_tinted_reads_continue_entries_but_never_start_one():
    ev = new_slot_events
    # a coral enemy bar read as "your portrait" through the vignette window: no event
    assert ev([[], _feed((0, "K"), tinted=True), _feed((0, "K"), tinted=True), _feed((0, "K"), tinted=True), []],
              "kill") == []
    # a real entry first seen under the vignette, then clean: counted, at its first sighting
    assert ev([[], _feed((0, "D"), tinted=True), _feed((0, "D"), tinted=True), _feed((0, "D"))], "death") == [1]
    # a known entry that goes tinted stays the same entry
    assert ev([_feed((0, "D"))] * 3 + [_feed((0, "D"), tinted=True)] * 3 + [_feed((0, "D"))], "death") == [0]


def test_incremental_tracker_matches_the_batch_form():
    frames = _frames(True)
    tr = SlotTracker("death")
    tr.prime(0, frames[0])
    inc = [i for k, f in enumerate(frames[1:], 1) for i in tr.feed(k, f)]
    assert inc == new_slot_events(frames, "death", prime=True)

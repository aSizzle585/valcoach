"""Kill-feed regression cases found in the Phase 0 HUD spike.

Fixture: v0.1 Haven recording, 639.0-641.75 s, names masked (tests/fixtures/masked/).
One death entry of yours is already on screen. A red damage tint hides your yellow
portrait for three frames, then a second death entry appears. Counting every rise in
"entries showing your death" reported two new deaths here (the Phase 0 "false death");
only one happened.

The reader and event logic still live in tools/spikes/s2_hud.py; these tests move to
src/valcoach/hud/ and events/ in Phase 3.
"""

import json
import sys
from pathlib import Path

import pytest

cv2 = pytest.importorskip("cv2")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "spikes"))
import s2_hud  # noqa: E402

CASE = ROOT / "tests" / "fixtures" / "masked" / "killfeed_clove_double_death"


def _frames() -> list[list[dict]]:
    out = []
    for f in sorted(CASE.glob("frame_*.png")):
        crop = cv2.imread(str(f))
        crop = cv2.copyMakeBorder(crop, 0, 250 - crop.shape[0], 0, 0, cv2.BORDER_CONSTANT)
        out.append(s2_hud.killfeed_entries(crop))
    return out


def test_tint_dropout_does_not_double_count_a_death():
    expected = json.loads((CASE / "expected.json").read_text())
    frames = _frames()
    counts = [sum(e["me_victim"] and not e["me_killer"] for e in f) for f in frames]
    assert 0 in counts[3:8], "fixture should still contain the tint dropout"
    events = s2_hud.new_slot_events(frames, "death", prime=True)  # frame 0's death was already counted
    assert len(events) == expected["expected_new_deaths"]
    lo, hi = expected["expected_new_death_frame_range"]
    assert lo <= events[0] <= hi


def _feed(*slots_kinds):
    """One frame of synthetic entries: (slot, 'D' death | 'K' kill)."""
    return [{"y": int(23 + 39 * s - 15), "me_victim": k == "D", "me_killer": k == "K"} for s, k in slots_kinds]


def test_slot_logic_unit_cases():
    ev = s2_hud.new_slot_events
    # entry readable, unreadable for 3 frames, readable again: one death, not two
    assert ev([_feed((1, "D"))] * 3 + [[]] * 3 + [_feed((1, "D"))] * 3, "death") == [0]
    # an old entry fades out while a new one appears lower down, then everything shifts up
    assert ev([_feed((0, "D"))] * 3 + [[]] * 2 + [_feed((2, "D"))] * 2 + [_feed((1, "D"))] * 3, "death") == [0, 5]
    # two kills 2 s apart while older entries shift up at the same moment
    assert ev([_feed((1, "K"))] * 4 + [_feed((0, "K"), (1, "K"))] * 4, "kill") == [0, 4]
    # a one-frame blip is not an event
    assert ev([[], _feed((0, "D")), [], []], "death") == []

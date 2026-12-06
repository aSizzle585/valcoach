"""New kill-feed entries of yours, by slot logic (Phase 0, S2).

The feed only appends at the bottom and only ever moves entries UP (when the oldest expires). Each
current entry in slot j is matched one-to-one to a known entry of the same kind that was in slot j
(stayed) or j+1 (moved up) in the most recent frame within the last `window` frames (2 s at 4 fps).
Unmatched entries are new once seen for `hold` consecutive frames. So a briefly unreadable entry
(damage vignette, revive flash) is not counted twice, and a new entry is counted even when older
ones shift up at the same moment.

Entries read only through the damage-vignette hue window (`Entry.tinted`) may *continue* a known
entry (the Phase 0 dropout) but never start one on their own: coral-red enemy bars overlap those
hues. A new entry needs an untinted read within its run; its time is still the first sighting.
"""

from __future__ import annotations

from collections.abc import Sequence

from ..hud.readers.killfeed import Entry


def _pick(kind: str):
    if kind == "death":
        return lambda e: e.me_victim and not e.me_killer
    if kind == "kill":
        return lambda e: e.me_killer and not e.me_victim
    raise ValueError(kind)


class SlotTracker:
    """Incremental: feed one frame's entries at a time; returns the frame index of each new entry."""

    def __init__(self, kind: str, window: int = 8, hold: int = 2):
        self.pick = _pick(kind)
        self.window, self.hold = window, hold
        self.last_known: set[int] = set()
        self.last_frame = -10**9
        # slot -> (consecutive frames seen while unmatched, first frame, seen untinted)
        self.pending: dict[int, tuple[int, int, bool]] = {}

    def prime(self, i: int, entries: Sequence[Entry]) -> None:
        """Treat this frame's entries as already counted (e.g. the first frame of a fixture)."""
        self.last_known = {e.slot for e in entries if self.pick(e)}
        self.last_frame = i

    def feed(self, i: int, entries: Sequence[Entry]) -> list[int]:
        mine = {}
        for e in entries:
            if self.pick(e):
                mine[e.slot] = mine.get(e.slot, True) and getattr(e, "tinted", False)
        avail = set(self.last_known) if i - self.last_frame <= self.window else set()
        known, pending, out = set(), {}, []
        for j in sorted(mine):
            src = j if j in avail else (j + 1 if (j + 1) in avail else None)
            if src is not None:
                avail.discard(src)
                known.add(j)
                continue
            prev = self.pending.get(j) or self.pending.get(j + 1)
            run, first, clean = (prev[0] + 1, prev[1], prev[2]) if prev else (1, i, False)
            clean = clean or not mine[j]
            if run >= self.hold and clean:
                out.append(first)
                known.add(j)
            else:
                pending[j] = (run, first, clean)
        self.pending = pending
        if known:
            self.last_known, self.last_frame = known, i
        return out


def new_slot_events(frames: Sequence[Sequence[Entry]], kind: str, window: int = 8, hold: int = 2,
                    prime: bool = False) -> list[int]:
    """Batch form: frame indices where a new entry of `kind` ("death" or "kill") appears."""
    tr = SlotTracker(kind, window, hold)
    out: list[int] = []
    for i, es in enumerate(frames):
        if prime and i == 0:
            tr.prime(0, es)
            continue
        out += tr.feed(i, es)
    return out

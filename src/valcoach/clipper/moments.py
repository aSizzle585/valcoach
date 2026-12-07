"""Protected moments: which events keep video and post-match analysis, and over which window.

One definition for both users:
- live (Phase 4): the recorder protects the segments covering each window;
- post-match (Phase 3b): the minimap tracker runs only inside these windows.

Windows are (seconds before, seconds after) the event.
"""

from __future__ import annotations

from collections.abc import Iterable

PROTECT: dict[str, tuple[float, float]] = {
    "my_kill": (20.0, 4.0),       # the fight and what led to it
    "my_death": (20.0, 4.0),
    "round_end": (12.0, 0.0),     # how the round finished (post-plant, retake, clutch)
    "round_start": (0.0, 8.0),    # the opening: which side and route
}


def windows(events: Iterable, protect: dict[str, tuple[float, float]] = PROTECT) -> list[tuple[float, float]]:
    """Merged (start, end) windows around every protected event (`events`: objects with kind and t)."""
    spans = sorted((e.t - protect[e.kind][0], e.t + protect[e.kind][1]) for e in events if e.kind in protect)
    out: list[list[float]] = []
    for a, b in spans:
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]

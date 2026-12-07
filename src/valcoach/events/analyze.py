"""Post-match processing of one recording: the HUD pass, then minimap tracking, overlapped.

- The HUD pass reads the top bar, kill feed and bottom bar (never the minimap stream) and builds
  every event.
- As soon as a round is final (its end is a few seconds behind the HUD pass), its minimap windows
  go to the worker pool, so tracking runs while the HUD pass continues.
- Positions and facing are merged into the 1 Hz ticks and into your kill and death events.
- Everything checks the pause signal once per frame: while a match is live, nothing advances.

The orchestrator (Phase 4) calls `analyze` from its post-match queue; `valcoach replay` and the
accuracy tools call it on saved recordings.
"""

from __future__ import annotations

import bisect
import time
from dataclasses import dataclass, field

from ..core.pause import PauseSignal
from ..hud.layout import Layout
from ..hud.minimap import windows
from .builder import Builder, Reading, _light
from .model import MatchEvents

HUD_REGIONS = ("top", "killfeed", "bottom")
FINAL_AFTER_S = 6.0      # a round's windows are final this long after its end (kills confirm, +4 s window)


@dataclass
class Analysis:
    events: MatchEvents
    readings: list[Reading] | None
    minimap: dict | None
    timing: dict = field(default_factory=dict)


def analyze(rec, layout: Layout | None = None, *, pause: PauseSignal | None = None, minimap: bool = True,
            full_minimap: bool = False, workers: int | None = None, keep_readings: bool = False,
            cache: dict | None = None, map_uuid: str | None = None, ff=None, log=None) -> Analysis:
    """`rec`: hud.sources.Recording. `cache`: the layout's minimap dict (updated in place)."""
    from ..hud.sources import archive_views

    layout = layout or Layout.default(rec.screen)
    t0 = time.perf_counter()
    b = Builder(rec.fps, full=True)
    readings: list[Reading] | None = [] if keep_readings else None
    job = None
    has_minimap = minimap and _has_stream(rec, "minimap", ff)
    if has_minimap:
        from ..hud.minimap.run import MinimapJob

        job = MinimapJob(rec, layout, pause=pause, workers=workers, cache=cache, map_uuid=map_uuid, ff=ff, log=log)
    submitted: set[int] = set()
    n_ends = -1
    p_start = pause.paused_s if pause is not None else 0.0
    for k, v in enumerate(archive_views(rec, layout, regions=HUD_REGIONS, ff=ff)):
        if pause is not None:
            pause.checkpoint()
        rd = b.read(v)
        b.feed_reading(rd)
        if readings is not None:
            readings.append(_light(rd))
        if job is not None and k % 8 == 0:
            ends = len(b.out.of("round_end"))
            if ends != n_ends or k % 80 == 0:
                n_ends = ends
                _submit_final(job, b.out, v.t, submitted, full_minimap)
    events = b.finish()
    t_hud = time.perf_counter() - t0 - ((pause.paused_s - p_start) if pause is not None else 0.0)
    mm = None
    if job is not None:
        _submit_final(job, events, float("inf"), submitted, full_minimap)
        mm = job.finish()
        merge(events, mm)
    total = time.perf_counter() - t0
    paused = (pause.paused_s - p_start) if pause is not None else 0.0
    timing = {"hud_s": round(t_hud, 1), "total_s": round(total - paused, 1), "paused_s": round(paused, 1),
              "frames": len(readings) if readings is not None else None}
    if mm is not None:
        timing["minimap_frames"] = len(mm["frames"])
        timing["minimap_worker_s"] = round(sum(r["seconds"] for r in mm["rounds"]), 1)
        timing["minimap_setup_s"] = round(mm["timing"]["setup_s"], 1)
    return Analysis(events, readings, mm, timing)


def _has_stream(rec, name: str, ff) -> bool:
    from ..core import ffmpeg as ffm
    from ..hud.sources import probe_video_streams

    ff = ff or ffm.resolve()
    try:
        return any((s.get("tags") or {}).get("title") == name for s in probe_video_streams(ff.ffprobe, rec.files[0]))
    except RuntimeError:
        return False


def _submit_final(job, events: MatchEvents, now: float, submitted: set[int], full: bool) -> None:
    for p in windows.plan(events, full=full):
        if p.round not in submitted and p.end + FINAL_AFTER_S < now:
            submitted.add(p.round)
            job.add(p)


def merge(events: MatchEvents, mm: dict) -> None:
    """Your position, callout and facing into the 1 Hz ticks and your kill/death events (nearest
    minimap frame within half a second; outside the tracked windows there is none)."""
    frames = sorted((f for f in mm["frames"] if "me" in f), key=lambda f: f["t"])
    ts = [f["t"] for f in frames]

    def at(t: float) -> dict | None:
        j = bisect.bisect_left(ts, t)
        best = min((frames[i] for i in (j - 1, j) if 0 <= i < len(frames)), key=lambda f: abs(f["t"] - t), default=None)
        return best if best is not None and abs(best["t"] - t) <= 0.5 else None

    for tick in events.ticks:
        f = at(tick["t"])
        if f:
            tick["my_pos"] = f["me"]["world_m"]
            tick["my_callout"] = f["me"]["callout"]
            if "view_rad" in f["me"]:
                tick["my_facing"] = f["me"]["view_rad"]
            tick["allies_seen"] = len(f.get("ally", []))
            tick["enemies_seen"] = len(f.get("enemy", []))
    for i, e in enumerate(events.events):
        if e.kind in ("my_kill", "my_death"):
            f = at(e.t)
            if f:
                from dataclasses import replace

                events.events[i] = replace(e, data={**e.data, "my_pos": f["me"]["world_m"], "my_callout": f["me"]["callout"]})

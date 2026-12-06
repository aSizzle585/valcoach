"""The live HUD tap: native-resolution crops at 4 fps over ffmpeg's stdout.

ffmpeg takes the crops from the full-resolution capture before any scaling or encoding, and
packs them into one raw BGR frame (a single column or a single row, whichever is smaller). This
module knows that packing, so it can cut the frame back into named crops. Frame n of an ffmpeg run
is at run time n / hud_fps: one capture, one clock.

The reader never blocks ffmpeg. If nobody consumes frames fast enough, the oldest are dropped
and counted. A stalled pipe would otherwise stall the recording itself.
"""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import IO

log = logging.getLogger("valcoach.recorder")


@dataclass(frozen=True)
class Box:
    """A crop of the source frame, in pixels (even sizes and offsets, for YUV 4:2:0 encoders)."""
    name: str
    w: int
    h: int
    x: int
    y: int


def crop_box(name: str, frac: tuple[float, float, float, float], width: int, height: int) -> Box:
    x0, y0, x1, y1 = frac
    X0, Y0 = int(x0 * width) // 2 * 2, int(y0 * height) // 2 * 2
    X1, Y1 = int(x1 * width) // 2 * 2, int(y1 * height) // 2 * 2
    if X1 <= X0 or Y1 <= Y0:
        raise ValueError(f"empty crop for {name}")
    return Box(name, X1 - X0, Y1 - Y0, X0, Y0)


def crop_boxes(regions: dict, names: Sequence[str], width: int, height: int) -> list[Box]:
    return [crop_box(n, regions[n], width, height) for n in names]


@dataclass(frozen=True)
class Placement:
    box: Box
    x: int  # position inside the packed tap frame
    y: int


@dataclass(frozen=True)
class TapLayout:
    places: tuple[Placement, ...]
    width: int
    height: int

    @property
    def frame_bytes(self) -> int:
        return self.width * self.height * 3  # bgr24

    def xstack_layout(self) -> str:
        return "|".join(f"{p.x}_{p.y}" for p in self.places)


def pack(boxes: Sequence[Box]) -> TapLayout:
    """Packs the crops into one column or one row, whichever frame is smaller."""
    if not boxes:
        raise ValueError("no tap regions")
    col_w, col_h = max(b.w for b in boxes), sum(b.h for b in boxes)
    row_w, row_h = sum(b.w for b in boxes), max(b.h for b in boxes)
    places, off = [], 0
    if col_w * col_h <= row_w * row_h:
        for b in boxes:
            places.append(Placement(b, 0, off))
            off += b.h
        return TapLayout(tuple(places), col_w, col_h)
    for b in boxes:
        places.append(Placement(b, off, 0))
        off += b.w
    return TapLayout(tuple(places), row_w, row_h)


@dataclass
class HudFrame:
    run: int          # which ffmpeg run (the supervisor restarts ffmpeg on failure)
    index: int        # frame number within the run
    t: float          # recorder clock (monotonic seconds), shared with the video segments
    crops: dict       # name -> HxWx3 uint8 BGR array (native resolution)


def split(buf: bytes | bytearray, layout: TapLayout) -> dict:
    """Cuts one packed tap frame into named crops (copies, so the buffer can be reused)."""
    import numpy as np

    frame = np.frombuffer(buf, np.uint8).reshape(layout.height, layout.width, 3)
    return {p.box.name: frame[p.y:p.y + p.box.h, p.x:p.x + p.box.w].copy() for p in layout.places}


class TapReader(threading.Thread):
    """Reads packed frames from ffmpeg's stdout and queues HudFrames, dropping the oldest when full."""

    def __init__(self, stream: IO[bytes], layout: TapLayout, run: int, hud_fps: int,
                 clock_for: Callable[[int, float], float], out: queue.Queue, on_frame=None):
        super().__init__(daemon=True, name=f"hud-tap-{run}")
        self.stream, self.layout, self.run_id, self.hud_fps = stream, layout, run, hud_fps
        self.clock_for = clock_for  # (frame index, run-relative seconds) -> recorder clock
        self.out, self.on_frame = out, on_frame
        self.frames = 0
        self.dropped = 0
        self.errors = 0

    def _read_exact(self, view: memoryview) -> bool:
        got, n = 0, len(view)
        while got < n:
            k = self.stream.readinto(view[got:])  # an unbuffered pipe returns partial reads
            if not k:
                return False
            got += k
        return True

    def run(self) -> None:
        buf = bytearray(self.layout.frame_bytes)
        view = memoryview(buf)
        try:
            while self._read_exact(view):
                idx = self.frames
                self.frames += 1
                t = self.clock_for(idx, idx / self.hud_fps)
                frame = HudFrame(self.run_id, idx, t, split(buf, self.layout))
                if self.on_frame is not None:
                    try:
                        self.on_frame(frame)
                    except Exception:  # a reader bug must never stop draining the pipe
                        self.errors += 1
                        if self.errors <= 3:
                            log.exception("HUD frame consumer failed")
                    continue
                while True:
                    try:
                        self.out.put_nowait(frame)
                        break
                    except queue.Full:
                        try:
                            self.out.get_nowait()
                            self.dropped += 1
                        except queue.Empty:
                            pass
        except (OSError, ValueError) as e:  # pipe closed under us at shutdown
            log.debug("HUD tap %s ended: %s", self.run_id, e)

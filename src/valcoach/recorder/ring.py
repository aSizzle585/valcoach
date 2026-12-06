"""The ring buffer: prune old segments, protect wanted ones by moving or copying them out.

Times are on the recorder clock (monotonic seconds) that the HUD tap uses too.

Rules:
- A segment is known only once ffmpeg lists it as complete. The one being written is never touched.
- Pruning deletes complete segments that ended more than `keep_seconds` before the newest end.
  It never deletes a segment that a pending protection still wants.
- Protecting **moves** a segment (same-drive rename) or **copies** it into the destination
  folder, and **never hard-links** it. ffmpeg reopens and truncates a segment name it reuses,
  which would silently corrupt a hard link. Names are monotonic too, so a protected file is
  safe whatever ffmpeg does next.
- A protection can reach into the future (a kill at t wants t-20 .. t+4). It stays pending and
  takes each segment as it completes, until the window is fully recorded.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

log = logging.getLogger("valcoach.recorder")
MANIFEST = "segments.jsonl"


@dataclass
class Segment:
    index: int
    path: Path
    start: float  # recorder clock
    end: float
    run: int = 0

    @property
    def duration(self) -> float:
        return self.end - self.start


@dataclass
class Protection:
    t0: float
    t1: float
    dest: Path
    mode: str = "move"      # move | copy
    label: str = ""
    taken: list[int] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)  # why parts of the window couldn't be kept
    done: bool = False


@dataclass
class Gap:
    start: float
    end: float
    reason: str


class Ring:
    def __init__(self, directory: Path, keep_seconds: float):
        self.dir = Path(directory)
        self.keep = keep_seconds
        self.segments: dict[int, Segment] = {}   # complete segments still in the ring
        self.kept: dict[int, Segment] = {}       # protected segments, with the path they now live at
        self.pending: list[Protection] = []
        self.finished: list[Protection] = []
        self.gaps: list[Gap] = []
        self.pruned = 0
        self.bytes_completed = 0
        self.newest_end = float("-inf")
        self.oldest_start = float("inf")
        self._lock = threading.RLock()

    # -- feeding -----------------------------------------------------------------------------
    def add(self, seg: Segment) -> None:
        """Registers a segment that ffmpeg has finished writing."""
        with self._lock:
            if seg.index in self.segments or seg.index in self.kept:
                return
            try:
                self.bytes_completed += seg.path.stat().st_size
            except OSError:
                pass
            self.segments[seg.index] = seg
            self.newest_end = max(self.newest_end, seg.end)
            self.oldest_start = min(self.oldest_start, seg.start)

    def add_gap(self, start: float, end: float, reason: str) -> None:
        with self._lock:
            self.gaps.append(Gap(start, end, reason))

    # -- protecting --------------------------------------------------------------------------
    def protect(self, t0: float, t1: float, dest: Path, mode: str = "move", label: str = "") -> Protection:
        if mode not in ("move", "copy"):
            raise ValueError("protect mode must be 'move' or 'copy'")
        if t1 < t0:
            t0, t1 = t1, t0
        p = Protection(t0, t1, Path(dest), mode, label)
        with self._lock:
            if t0 < self.oldest_start and self.segments:
                p.missing.append(f"window starts {self.oldest_start - t0:.1f}s before the oldest segment")
            self.pending.append(p)
            self._apply(p)
        return p

    def _manifest(self, dest: Path, seg: Segment, file: Path, label: str) -> None:
        rec = {"index": seg.index, "file": file.name, "start": round(seg.start, 4), "end": round(seg.end, 4),
               "run": seg.run, "label": label}
        with (dest / MANIFEST).open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")

    def _take(self, seg: Segment, p: Protection) -> bool:
        """Moves or copies one segment into p.dest. Returns False to retry on the next tick."""
        p.dest.mkdir(parents=True, exist_ok=True)
        target = p.dest / seg.path.name
        if target.exists() and seg.index not in self.kept:  # never overwrite something already kept
            target = p.dest / f"{seg.path.stem}_r{seg.run}{seg.path.suffix}"
        if seg.index in self.kept:  # already protected by another window
            src = self.kept[seg.index].path
            if src.parent.resolve() != p.dest.resolve():
                shutil.copyfile(src, target)  # a second destination gets its own full copy
                self._manifest(p.dest, seg, target, p.label)
            return True
        try:
            if p.mode == "copy":
                shutil.copyfile(seg.path, target)
                self._manifest(p.dest, seg, target, p.label)
                # The ring copy stays and is pruned as usual; remember where the kept copy is.
                self.kept[seg.index] = Segment(seg.index, target, seg.start, seg.end, seg.run)
                return True
            try:
                os.replace(seg.path, target)  # rename on the same drive: instant, no extra bytes
            except OSError:
                # Different drive or the file is briefly locked: copy, then drop the ring copy.
                shutil.copyfile(seg.path, target)
                try:
                    seg.path.unlink()
                except OSError:
                    pass  # pruning removes it later
            self._manifest(p.dest, seg, target, p.label)
            self.kept[seg.index] = Segment(seg.index, target, seg.start, seg.end, seg.run)
            self.segments.pop(seg.index, None)
            return True
        except OSError as e:
            log.warning("protecting %s failed, will retry: %s", seg.path.name, e)
            return False

    def _apply(self, p: Protection) -> None:
        known = {**self.kept, **self.segments}  # a segment copied (not moved) is in both
        want = [s for s in known.values() if s.end > p.t0 and s.start < p.t1 and s.index not in p.taken]
        failed = False
        for seg in sorted(want, key=lambda s: s.index):
            if self._take(seg, p):
                p.taken.append(seg.index)
            else:
                failed = True
        # Done once the whole window is recorded and every wanted segment is safely kept.
        if self.newest_end >= p.t1 and not failed:
            p.done = True

    # -- the periodic step ---------------------------------------------------------------------
    def tick(self) -> None:
        """Applies pending protections, then prunes. Call after adding newly completed segments."""
        with self._lock:
            for p in list(self.pending):
                self._apply(p)
                if p.done:
                    self.pending.remove(p)
                    self.finished.append(p)
            self.prune()

    def prune(self) -> int:
        with self._lock:
            if not self.segments:
                return 0
            horizon = self.newest_end - self.keep
            n = 0
            for idx, seg in sorted(self.segments.items()):
                if seg.end > horizon:
                    break
                if any(seg.end > p.t0 and seg.start < p.t1 for p in self.pending):
                    continue  # still wanted
                try:
                    seg.path.unlink()
                except FileNotFoundError:
                    pass
                except OSError as e:  # in use; try again next tick
                    log.debug("prune %s deferred: %s", seg.path.name, e)
                    continue
                del self.segments[idx]
                n += 1
            self.pruned += n
            if self.segments:
                self.oldest_start = min(s.start for s in self.segments.values())
            return n

    # -- facts -----------------------------------------------------------------------------------
    def span(self) -> float:
        """Seconds of video currently held in the ring."""
        with self._lock:
            return sum(s.duration for s in self.segments.values())

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "segments": len(self.segments), "span_s": round(self.span(), 2), "pruned": self.pruned,
                "kept": len(self.kept), "pending": len(self.pending), "gaps": [asdict(g) for g in self.gaps],
                "bytes_completed": self.bytes_completed,
            }


def read_manifest(dest: Path) -> list[dict]:
    """The protected segments in a destination folder, in recording order."""
    f = Path(dest) / MANIFEST
    if not f.exists():
        return []
    rows = [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line.strip()]
    uniq = {r["index"]: r for r in rows}
    return [uniq[k] for k in sorted(uniq)]

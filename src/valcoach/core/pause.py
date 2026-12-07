"""Pausing post-match work while a match is live (R2, R3).

A `PauseSignal` is a cross-process flag. Post-match loops call `checkpoint()` once per unit of work
(one frame); while paused it blocks until resumed. `follow_gate()` pauses it whenever the match
gate enters LIVE and resumes it when the match ends, so post-match processing of the last match
stops as soon as the next one starts and picks up where it left off afterwards. Worker processes
get the signal through their initializer; their ffmpeg decoders stall on the full pipe meanwhile.
"""

from __future__ import annotations

import multiprocessing as mp
import time


class PauseSignal:
    def __init__(self, ctx=None) -> None:
        self._run = (ctx or mp.get_context("spawn")).Event()
        self._run.set()
        self._acc = 0.0               # wall time spent paused (counted where pause/resume are called)
        self._since: float | None = None

    def pause(self) -> None:
        if self._since is None:
            self._since = time.perf_counter()
        self._run.clear()

    def resume(self) -> None:
        self._run.set()
        if self._since is not None:
            self._acc += time.perf_counter() - self._since
            self._since = None

    @property
    def paused_s(self) -> float:
        """Wall time this signal has been paused (however many threads waited meanwhile)."""
        return self._acc + (time.perf_counter() - self._since if self._since is not None else 0.0)

    @property
    def paused(self) -> bool:
        return not self._run.is_set()

    def checkpoint(self, timeout: float | None = None) -> bool:
        """Blocks while paused. Returns False if `timeout` passed while still paused."""
        if self._run.is_set():
            return True
        return self._run.wait(timeout)

    def __getstate__(self):
        return {"_run": self._run}

    def __setstate__(self, d):
        self._run = d["_run"]
        self._acc, self._since = 0.0, None


def follow_gate(sig: PauseSignal, gate=None):
    """Pause `sig` while the gate is LIVE. Returns the listener (pass it to gate.unsubscribe)."""
    from .gate import State
    from .gate import gate as default_gate

    g = gate or default_gate

    def on_change(state) -> None:
        if state is State.LIVE:
            sig.pause()
        else:
            sig.resume()

    g.subscribe(on_change)
    return on_change

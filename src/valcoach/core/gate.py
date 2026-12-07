"""Match-state gate (ARCHITECTURE §4). Anything that calls an API, speaks, or exports asks first.

`LIVE` means a match is in progress: nothing user-facing and no API calls. The orchestrator
(Phase 4) sets the state; until then a bare process stays in `NO_GAME`, which allows
post-match work.
"""

from __future__ import annotations

import threading
from enum import Enum


class State(str, Enum):
    NO_GAME = "NO_GAME"
    MENUS = "MENUS"
    LIVE = "LIVE"
    POST_MATCH = "POST_MATCH"


class LiveMatchError(RuntimeError):
    """Raised when post-match work is attempted while a match is live."""


class Gate:
    def __init__(self) -> None:
        self._state = State.NO_GAME
        self._lock = threading.Lock()
        self._listeners: list = []

    @property
    def state(self) -> State:
        with self._lock:
            return self._state

    def set(self, state: State) -> None:
        with self._lock:
            self._state = State(state)
            listeners = list(self._listeners)
            st = self._state
        for cb in listeners:
            cb(st)

    def subscribe(self, cb) -> None:
        """`cb(state)` on every change (and once now): post-match work pauses while LIVE."""
        with self._lock:
            self._listeners.append(cb)
            st = self._state
        cb(st)

    def unsubscribe(self, cb) -> None:
        with self._lock:
            if cb in self._listeners:
                self._listeners.remove(cb)

    @property
    def is_live(self) -> bool:
        return self.state is State.LIVE

    def require_post_match(self) -> None:
        if self.is_live:
            raise LiveMatchError("A match is live: API calls, speech and clip export wait until it ends.")


gate = Gate()


def require_post_match() -> None:
    gate.require_post_match()

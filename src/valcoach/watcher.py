"""Live watcher. Runs at below-normal priority and does almost nothing:

- every ~2s, one localhost request to the Riot Client for your presence
- on match start/end, tells OBS to start/stop recording
- logs round-score changes (used later to line up video with match data)

It never reads the game process and shows nothing during a match. Post-game work
runs in a separate IDLE-priority process.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
from rich.console import Console

from .capture.obs import OBS, OBSUnavailable
from .config import Config
from .riot.local import LocalClient, PresenceState
from .sessions import SegmentInfo, Session, now_ms

_IDLE = getattr(subprocess, "IDLE_PRIORITY_CLASS", 0)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def set_below_normal_priority() -> None:
    if os.name == "nt":
        import ctypes

        BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
        k32 = ctypes.windll.kernel32
        k32.SetPriorityClass(k32.GetCurrentProcess(), BELOW_NORMAL_PRIORITY_CLASS)


class Watcher:
    def __init__(self, cfg: Config, console: Console | None = None):
        self.cfg = cfg
        self.con = console or Console()
        self.local: LocalClient | None = None
        self.puuid: str | None = None
        self.session: Session | None = None
        self.obs: OBS | None = None
        self.last_score: tuple[int, int] | None = None
        self.missing_polls = 0

    # -- connection management -----------------------------------------------------
    def _ensure_local(self) -> bool:
        if self.local is not None:
            return True
        self.local = LocalClient.from_lockfile()
        if self.local is None:
            return False
        try:
            self.puuid = self.local.tokens().puuid
            return True
        except httpx.HTTPError:
            self._drop_local()
            return False

    def _drop_local(self) -> None:
        if self.local:
            self.local.close()
        self.local = None

    def _presence(self) -> PresenceState | None:
        try:
            return self.local.my_presence(self.puuid) if self.local and self.puuid else None
        except httpx.HTTPError:
            self._drop_local()  # Riot Client restarted -> new port/password
            return None

    # -- recording policy ------------------------------------------------------------
    def _should_record(self, p: PresenceState) -> bool:
        flow = (p.provisioning_flow or "").lower()
        if "range" in flow:
            return False
        if "custom" in flow:
            return self.cfg.watcher.record_custom_games
        q = (p.queue_id or "").lower()
        return not q or q in [x.lower() for x in self.cfg.watcher.queues]

    def _start(self, p: PresenceState) -> None:
        self.session = Session.create(self.cfg.sessions_dir, p.queue_id)
        self.session.log({"type": "state", "state": "INGAME", "queue": p.queue_id, "flow": p.provisioning_flow})
        self.last_score = None
        msg = "Match detected"
        if self.cfg.obs.manage_recording:
            try:
                self.obs = OBS(self.cfg.obs)
                rec = self.obs.start()
                self.session.segments.append(SegmentInfo(start_epoch_ms=rec.start_epoch_ms))
                self.session.save()
                msg += ", recording"
            except OBSUnavailable as e:
                self.obs = None
                self.session.log({"type": "warning", "text": str(e)})
                msg += " (OBS unavailable: no video this match)"
        self.con.print(f"[dim]{time.strftime('%H:%M:%S')}[/] {msg}")

    def _end(self) -> None:
        s = self.session
        if s is None:
            return
        if self.obs is not None:
            try:
                path = self.obs.stop()
                if s.segments:
                    s.segments[-1].path = path
            except Exception as e:  # OBS closed mid-match, etc.
                s.log({"type": "warning", "text": f"stop recording failed: {e}"})
            self.obs.close()
            self.obs = None
        s.ended_epoch_ms = now_ms()
        s.log({"type": "state", "state": "ENDED"})
        s.save()
        self.session = None
        self.con.print(f"[dim]{time.strftime('%H:%M:%S')}[/] Match over, recording saved")
        if self.cfg.watcher.auto_analyze:
            self._spawn_postgame(s.dir)

    def _spawn_postgame(self, session_dir: Path) -> None:
        log = (session_dir / "postgame.log").open("w", encoding="utf-8")
        subprocess.Popen(
            [sys.executable, "-m", "valcoach", "postgame", str(session_dir)],
            stdout=log, stderr=subprocess.STDOUT, creationflags=_IDLE | _NO_WINDOW,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        log.close()  # the child holds its own handle
        self.con.print(f"Analyzing in the background (log: {session_dir / 'postgame.log'})")

    # -- main loop ------------------------------------------------------------------
    def tick(self) -> float:
        """One poll. Returns seconds to sleep."""
        if not self._ensure_local():
            if self.session:
                self._end()  # Riot Client gone (game closed or crashed)
            return self.cfg.watcher.offline_poll_seconds
        p = self._presence()
        self.missing_polls = 0 if p is not None else self.missing_polls + 1
        in_game = bool(p and p.in_game)
        if in_game and self.session is None and self._should_record(p):
            self._start(p)
        elif not in_game and self.session is not None and (p is not None or self.missing_polls >= 15):
            self._end()  # back in menus, or presence gone for ~30s (game closed)
        if in_game and self.session is not None and p.score and p.score != self.last_score:
            self.last_score = p.score
            self.session.log({"type": "score", "ally": p.score[0], "enemy": p.score[1]})
        return self.cfg.watcher.poll_seconds

    def run(self) -> None:
        set_below_normal_priority()
        self.con.print("ValCoach watcher running. Leave this window open; Ctrl+C to stop.")
        try:
            while True:
                time.sleep(self.tick())
        except KeyboardInterrupt:
            if self.session:
                self._end()
            self.con.print("Stopped.")

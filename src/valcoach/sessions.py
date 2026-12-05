"""A session = one stretch of INGAME seen by the watcher: recording segments + events."""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .analysis.timeline import ScoreEvent, Segment


def now_ms() -> int:
    return int(time.time() * 1000)


@dataclass
class SegmentInfo:
    start_epoch_ms: int
    path: str | None = None
    managed: bool = True  # recorded by ValCoach (safe to delete after clipping)


@dataclass
class Session:
    dir: Path
    started_epoch_ms: int
    ended_epoch_ms: int | None = None
    queue: str | None = None
    segments: list[SegmentInfo] = field(default_factory=list)

    @classmethod
    def create(cls, root: Path, queue: str | None) -> "Session":
        sid = time.strftime("%Y%m%d-%H%M%S")
        d = root / sid
        d.mkdir(parents=True, exist_ok=True)
        s = cls(dir=d, started_epoch_ms=now_ms(), queue=queue)
        s.save()
        return s

    @classmethod
    def load(cls, d: Path) -> "Session":
        data = json.loads((d / "session.json").read_text(encoding="utf-8"))
        return cls(
            dir=d,
            started_epoch_ms=data["started_epoch_ms"],
            ended_epoch_ms=data.get("ended_epoch_ms"),
            queue=data.get("queue"),
            segments=[SegmentInfo(**s) for s in data.get("segments", [])],
        )

    def save(self) -> None:
        data = {
            "started_epoch_ms": self.started_epoch_ms,
            "ended_epoch_ms": self.ended_epoch_ms,
            "queue": self.queue,
            "segments": [asdict(s) for s in self.segments],
        }
        (self.dir / "session.json").write_text(json.dumps(data, indent=2), encoding="utf-8")

    def log(self, event: dict) -> None:
        with (self.dir / "events.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"t": now_ms(), **event}) + "\n")

    def events(self) -> list[dict]:
        p = self.dir / "events.jsonl"
        if not p.exists():
            return []
        return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]

    def score_events(self) -> list[ScoreEvent]:
        return [ScoreEvent(e["t"], e["ally"], e["enemy"]) for e in self.events() if e.get("type") == "score"]

    def video_segments(self) -> list[tuple[Segment, bool]]:
        out = []
        for s in self.segments:
            if s.path and Path(s.path).exists():
                out.append((Segment(Path(s.path), s.start_epoch_ms), s.managed))
        return out


def find_sessions(root: Path, start_ms: int, end_ms: int, slack_ms: int = 10 * 60_000) -> list[Session]:
    if not root.exists():
        return []
    out = []
    for d in sorted(root.iterdir()):
        if not (d / "session.json").exists():
            continue
        s = Session.load(d)
        ended = s.ended_epoch_ms or now_ms()
        if s.started_epoch_ms <= end_ms + slack_ms and ended >= start_ms - slack_ms:
            out.append(s)
    return out


def sessions_for_match(root: Path, game_start_ms: int, game_length_ms: int, min_overlap_ms: int = 30_000) -> list[Session]:
    """Watcher sessions that recorded this match (usually one; more if the game restarted).

    Riot's gameStartMillis is set around agent select, and the match ends after
    game start + game length (plus agent select and loading). So a session counts if:
    - it was still in game at least min_overlap_ms after game start. That leaves out
      the previous match's session when you queue back to back: it ended before
      this agent select began.
    - it started before game start + game length. That leaves out the next match's
      session, which can only start after this match ended.
    """
    out = []
    for s in find_sessions(root, game_start_ms, game_start_ms + game_length_ms, slack_ms=0):
        in_game_after_start = (s.ended_epoch_ms or now_ms()) - max(s.started_epoch_ms, game_start_ms)
        if in_game_after_start >= min_overlap_ms:
            out.append(s)
    return out

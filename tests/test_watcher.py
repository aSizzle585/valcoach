"""Watcher state machine with a fake Riot Client and fake OBS."""

from valcoach import watcher as w
from valcoach.capture.obs import RecordingStart
from valcoach.riot.local import PresenceState, Tokens
from valcoach.sessions import Session


def presence(state, queue="competitive", score=None, flow="Matchmaking"):
    return PresenceState(state, queue, flow, None, score[0] if score else None, score[1] if score else None, {})


class FakeLocal:
    def __init__(self, script):
        self.script = list(script)

    def tokens(self):
        return Tokens("at", "ent", "me")

    def my_presence(self, puuid):
        return self.script.pop(0)

    def close(self):
        pass


class FakeOBS:
    started = stopped = 0

    def __init__(self, cfg):
        pass

    def start(self):
        FakeOBS.started += 1
        return RecordingStart(start_epoch_ms=123)

    def stop(self):
        FakeOBS.stopped += 1
        return "C:/rec/2026-11-28 22-41-03.mkv"

    def close(self):
        pass


def run_script(cfg, monkeypatch, script):
    spawned = []
    monkeypatch.setattr(w, "OBS", FakeOBS)
    monkeypatch.setattr(w.LocalClient, "from_lockfile", classmethod(lambda cls, *a: FakeLocal(script)))
    monkeypatch.setattr(w.Watcher, "_spawn_postgame", lambda self, d: spawned.append(d))
    FakeOBS.started = FakeOBS.stopped = 0
    watcher = w.Watcher(cfg)
    for _ in range(len(script)):
        watcher.tick()
    return watcher, spawned


def test_full_match_records_scores_and_spawns_postgame(cfg, monkeypatch):
    script = [
        presence("MENUS"), presence("PREGAME"),
        presence("INGAME", score=(0, 0)), presence("INGAME", score=(0, 0)),
        presence("INGAME", score=(1, 0)), presence("INGAME", score=(1, 1)),
        presence("MENUS"),
    ]
    watcher, spawned = run_script(cfg, monkeypatch, script)
    assert FakeOBS.started == 1 and FakeOBS.stopped == 1
    assert watcher.session is None and len(spawned) == 1
    s = Session.load(spawned[0])
    assert s.ended_epoch_ms and s.segments[0].path.endswith(".mkv") and s.segments[0].start_epoch_ms == 123
    assert [(e.ally, e.enemy) for e in s.score_events()] == [(0, 0), (1, 0), (1, 1)]


def test_deathmatch_and_range_are_not_recorded(cfg, monkeypatch):
    script = [presence("INGAME", queue="deathmatch"), presence("MENUS"),
              presence("INGAME", queue="", flow="ShootingRange"), presence("MENUS")]
    _, spawned = run_script(cfg, monkeypatch, script)
    assert FakeOBS.started == 0 and spawned == []


def test_presence_glitch_does_not_end_match(cfg, monkeypatch):
    script = [presence("INGAME"), None, None, presence("INGAME"), presence("MENUS")]
    _, spawned = run_script(cfg, monkeypatch, script)
    assert FakeOBS.started == 1 and len(spawned) == 1

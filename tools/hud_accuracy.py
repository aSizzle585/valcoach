"""HUD/events accuracy harness: score detected events against an answer key (dev-only).

    .venv\\Scripts\\python tools\\hud_accuracy.py v01                 # the v0.1 development match
    .venv\\Scripts\\python tools\\hud_accuracy.py heldout             # every held-out session (testdata)
    .venv\\Scripts\\python tools\\hud_accuracy.py session <folder>    # one record_matches session

The answer key's times are game milliseconds from Riot's `gameStartMillis`, which is set around
agent select, not when the recording started. One global offset per match maps them onto the
recording's clock. It is *fitted* (the offset that lines up the most detected round starts with the
answer key's, then their median difference), reported, and then every event type is scored with
it. One parameter per match cannot hide a wrong event: the reported errors are the residuals.

Writes `<out>/hud_accuracy.json` and prints a short summary.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import statistics
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

V01_VIDEO = Path(os.environ.get("USERPROFILE", "")) / "Videos" / "2026-12-05 17-05-45.mp4"
V01_KEY = ROOT / "tests" / "answer_key" / "3bb4bdbb.json"
TESTDATA = Path(os.environ.get("LOCALAPPDATA", ".")) / "ValCoach" / "testdata"
ROUND_TIME_S = 100.0
SPIKE_TIME_S = 45.0


# -- truth ---------------------------------------------------------------------------------------
@dataclass
class TruthRound:
    num: int
    start: float                  # game seconds when the round clock started
    end: float | None             # game seconds the round ended, when the data pins it down
    end_kind: str                 # elimination | defuse | detonate | timeout | other
    plant: float | None
    won: bool
    score_before: tuple[int, int]


@dataclass
class Truth:
    rounds: list[TruthRound]
    kills: list[float]
    deaths: list[float]
    alive: list[tuple[float, int, int]] = field(default_factory=list)   # (t, allies, enemies) after each kill
    damage: list[dict] = field(default_factory=list)                     # per round: dealt/taken per enemy
    credits: list[dict] = field(default_factory=list)                    # per round: my remaining/spent

    def shifted(self, off: float) -> Truth:
        sh = lambda x: None if x is None else x + off  # noqa: E731
        return Truth([TruthRound(r.num, r.start + off, sh(r.end), r.end_kind, sh(r.plant), r.won, r.score_before)
                      for r in self.rounds],
                     [k + off for k in self.kills], [d + off for d in self.deaths],
                     [(t + off, a, e) for t, a, e in self.alive], self.damage, self.credits)


def load_truth(key: Path) -> Truth:
    """Times in game seconds (from gameStartMillis)."""
    raw = json.loads(key.read_text(encoding="utf-8"))
    me = raw["_me"]
    team = {p["subject"]: p["teamId"] for p in raw["players"]}
    mine = team[me]
    rounds, kills, deaths, alive, damage, credits = [], [], [], [], [], []
    score = [0, 0]
    for r in raw["roundResults"]:
        ks = sorted((k for ps in r["playerStats"] for k in ps.get("kills", [])), key=lambda k: k["gameTime"])
        if not ks:
            continue  # no kill: the round clock start can't be pinned down
        start = (ks[0]["gameTime"] - ks[0]["roundTime"]) / 1000
        code = (r.get("roundResultCode") or "").lower()
        plant = start + r["plantRoundTime"] / 1000 if r.get("plantRoundTime") else None
        if code == "elimination":
            end, kind = ks[-1]["gameTime"] / 1000, "elimination"
        elif code == "defuse" and r.get("defuseRoundTime"):
            end, kind = start + r["defuseRoundTime"] / 1000, "defuse"
        elif code == "detonate" and plant is not None:
            end, kind = plant + SPIKE_TIME_S, "detonate"
        elif code in ("", "surrendered"):
            end, kind = None, "other"
        else:
            end, kind = (start + ROUND_TIME_S, "timeout") if plant is None else (None, "other")
        won = r["winningTeam"] == mine
        rounds.append(TruthRound(r["roundNum"] + 1, start, end, kind, plant, won, tuple(score)))
        score[0 if won else 1] += 1
        a, e = 5, 5
        alive_set = {s for s in team}
        for k in ks:
            t = k["gameTime"] / 1000
            if k["killer"] == me:
                kills.append(t)
            if k["victim"] == me:
                deaths.append(t)
            alive_set.discard(k["victim"])
            a = sum(1 for s in alive_set if team[s] == mine)
            e = sum(1 for s in alive_set if team[s] != mine)
            alive.append((t, a, e))
        # Damage between you and enemies only (Riot also lists self-damage, e.g. your own utility).
        dealt = {d["receiver"]: d["damage"] for ps in r["playerStats"] if ps["subject"] == me
                 for d in ps.get("damage", []) if team.get(d["receiver"]) not in (None, mine)}
        taken = {ps["subject"]: d["damage"] for ps in r["playerStats"] if team[ps["subject"]] != mine
                 for d in ps.get("damage", []) if d["receiver"] == me}
        damage.append({"round": r["roundNum"] + 1, "dealt": dealt, "taken": taken})
        eco = next((e_ for e_ in r.get("playerEconomies", []) if e_["subject"] == me), None)
        if eco:
            credits.append({"round": r["roundNum"] + 1, "remaining": eco["remaining"], "spent": eco["spent"]})
    return Truth(rounds, kills, deaths, alive, damage, credits)


# -- matching ------------------------------------------------------------------------------------
def match_events(found: list[float], truth: list[float], tol: float) -> dict:
    """One-to-one greedy matching by closeness; recall/precision and the matched errors."""
    pairs = sorted((abs(f - t), i, j) for i, f in enumerate(found) for j, t in enumerate(truth))
    used_f, used_t, errs = set(), set(), []
    for d, i, j in pairs:
        if d > tol:
            break
        if i in used_f or j in used_t:
            continue
        used_f.add(i)
        used_t.add(j)
        errs.append(round(found[i] - truth[j], 2))
    tp = len(errs)
    return {"truth": len(truth), "found": len(found), "matched": tp,
            "recall": round(tp / len(truth), 3) if truth else None,
            "precision": round(tp / len(found), 3) if found else None,
            "abs_err_max": round(max((abs(e) for e in errs), default=0.0), 2),
            "abs_err_median": round(statistics.median([abs(e) for e in errs]), 2) if errs else None,
            "missed": [round(truth[j], 1) for j in range(len(truth)) if j not in used_t],
            "false": [round(found[i], 1) for i in range(len(found)) if i not in used_f]}


def fit_offset(found_starts: list[float], truth_starts: list[float], lo: float = -600, hi: float = 600) -> float | None:
    """The offset (recording time - game time) that lines up the most round starts within 1.5 s."""
    if not found_starts or not truth_starts:
        return None
    cands = [f - t for f in found_starts for t in truth_starts if lo <= f - t <= hi]
    if not cands:
        return None
    best = max(cands, key=lambda o: (sum(any(abs(f - (t + o)) <= 1.5 for f in found_starts) for t in truth_starts),
                                     -sum(min(abs(f - (t + o)) for f in found_starts) for t in truth_starts)))
    diffs = [min((f - (t + best) for f in found_starts), key=abs) for t in truth_starts]
    return best + statistics.median([d for d in diffs if abs(d) <= 1.5])


# -- scoring -------------------------------------------------------------------------------------
MARGIN_S = 30.0       # events this far outside the match's first start / last end belong to another match
MIN_ALIGNED = 0.5     # a key is "in this recording" when at least half its round starts line up


def score(events, readings, truth_game: Truth, lo: float = -600, hi: float = 600) -> dict:
    """`events`: events.builder.MatchEvents; `readings`: per-frame readings (for frame-level checks).

    Only events inside this match's time window are scored, so a recording that holds several
    matches scores each one on its own."""
    all_starts = [e.t for e in events.of("round_start")]
    off = fit_offset(all_starts, [r.start for r in truth_game.rounds], lo, hi)
    if off is None:
        return {"error": "no round starts line up: this match is not in this recording" if all_starts
                else "no round starts detected: cannot align the answer key"}
    tr = truth_game.shifted(off)
    w0 = tr.rounds[0].start - MARGIN_S
    w1 = max(r.end or r.start + ROUND_TIME_S + SPIKE_TIME_S for r in tr.rounds) + MARGIN_S
    of = lambda kind: [e for e in events.of(kind) if w0 <= e.t <= w1]  # noqa: E731
    starts = [e.t for e in of("round_start")]
    res: dict = {"offset_s": round(off, 3), "window_s": [round(w0, 1), round(w1, 1)]}
    res["round_starts"] = match_events(starts, [r.start for r in tr.rounds], tol=1.0)
    if res["round_starts"]["matched"] < MIN_ALIGNED * len(tr.rounds):
        return {"error": f"only {res['round_starts']['matched']}/{len(tr.rounds)} round starts line up: "
                "this match is not in this recording", "offset_s": res["offset_s"]}
    ends_truth = [r.end for r in tr.rounds if r.end is not None]
    res["round_ends"] = match_events([e.t for e in of("round_end")], ends_truth, tol=1.0)
    res["round_ends"]["by_kind"] = {k: sum(1 for r in tr.rounds if r.end_kind == k) for k in
                                    sorted({r.end_kind for r in tr.rounds})}
    res["plants"] = match_events([e.t for e in of("plant")], [r.plant for r in tr.rounds if r.plant], tol=1.0)
    res["my_kills"] = match_events([e.t for e in of("my_kill")], tr.kills, tol=1.5)
    res["my_deaths"] = match_events([e.t for e in of("my_death")], tr.deaths, tol=1.5)
    # Winner per round, matched by end time (round numbers count on across matches in one recording).
    ended = [e for e in of("round_end") if e.data.get("won") is not None]
    checked = correct = 0
    for r in tr.rounds:
        e = min((e for e in ended if r.end is not None and abs(e.t - r.end) <= 1.0),
                key=lambda e: abs(e.t - r.end), default=None)
        if e is not None:
            checked += 1
            correct += e.data["won"] == r.won
    res["round_won"] = {"checked": checked, "correct": correct}
    if readings is not None:
        res["frames"] = frame_level([rd for rd in readings if w0 <= rd.t <= w1], tr)
    # The builder numbers rounds from the start of the recording; map them onto this match's rounds.
    rmap = {}
    for e in of("round_start"):
        r = min(tr.rounds, key=lambda r: abs(r.start - e.t))
        if abs(r.start - e.t) <= 1.0:
            rmap[e.data.get("round")] = r.num
    renum = lambda evs: [dataclasses.replace(e, data={**e.data, "round": rmap.get(e.data.get("round"))})  # noqa: E731
                         for e in evs]
    cr = renum(of("combat_report"))
    if cr and truth_game.damage:
        res["combat_report"] = score_combat(cr, truth_game.damage)
    buys = renum(of("buy_phase"))
    if buys and truth_game.credits:
        res["credits"] = score_credits(buys, truth_game.credits)
    return res


def frame_level(readings, tr: Truth) -> dict:
    """Single-frame reads: timer within 1 s, score exact, alive counts exact (away from kills)."""
    t_ok = t_n = s_ok = s_n = a_ok = a_n = 0
    for rd in readings:
        t = rd.t
        r = next((r for r in tr.rounds if r.start - 0.5 <= t <= (r.end or r.start + ROUND_TIME_S) + 0.5), None)
        if r is None:
            continue
        stop = min(x for x in (r.plant, r.end, r.start + ROUND_TIME_S) if x is not None)
        if r.start + 1 <= t <= stop - 1:
            t_n += 1
            t_ok += rd.top.timer_s is not None and abs(rd.top.timer_s - (ROUND_TIME_S - (t - r.start))) <= 1.0
        if r.start + 2 <= t <= (r.end or r.start + 60) - 2:
            s_n += 1
            s_ok += rd.top.score == r.score_before
            near = [x for x, _, _ in tr.alive if abs(x - t) <= 1.0]
            if not near:
                prev = [(a, e) for x, a, e in tr.alive if r.start <= x < t]
                exp = prev[-1] if prev else (5, 5)
                a_n += 1
                a_ok += (rd.top.allies_alive, rd.top.enemies_alive) == exp
    f = lambda a, b: round(a / b, 3) if b else None  # noqa: E731
    return {"timer_within_1s": f(t_ok, t_n), "timer_frames": t_n, "score_exact": f(s_ok, s_n),
            "alive_exact": f(a_ok, a_n)}


def score_combat(reports, damage_truth: list[dict]) -> dict:
    """The last combat report of each round vs Riot's per-round damage between you and enemies.
    Riot's per-round stats leave out damage in a second life (Clove revive), where the HUD's report
    lists it; those rounds are counted separately."""
    by_round = {d["round"]: d for d in damage_truth}
    last = {}
    for e in reports:
        last[e.data.get("round")] = e
    rows = []
    for rnd, e in sorted(last.items(), key=lambda kv: kv[0] or 0):
        d = by_round.get(rnd)
        if not d:
            continue
        rows.append({"round": rnd, "dealt": (e.data["dealt_total"], sum(d["dealt"].values())),
                     "taken": (e.data["taken_total"], sum(d["taken"].values())),
                     "revive_round": e.data.get("deaths_in_round", 1) > 1})
    ok = lambda k: sum(1 for r in rows if r[k][0] == r[k][1])  # noqa: E731
    return {"rounds": len(rows), "dealt_exact": ok("dealt"), "taken_exact": ok("taken"), "rows": rows}


def score_credits(buys, credits_truth: list[dict]) -> dict:
    """Credits at the end of the buy phase vs Riot's 'remaining' for that round."""
    by_round = {c["round"]: c for c in credits_truth}
    rows = [(e.data.get("round"), e.data.get("credits_after_buy"), by_round[e.data["round"]]["remaining"])
            for e in buys if e.data.get("round") in by_round]
    exact = sum(1 for _, a, b in rows if a is not None and a == b)
    return {"rounds": len(rows), "exact": exact, "rows": rows}


# -- runs ----------------------------------------------------------------------------------------
def run_v01(out: Path) -> dict:
    from valcoach.events.builder import build_from_views
    from valcoach.hud.sources import video_views

    t0 = time.perf_counter()
    events, readings = build_from_views(video_views(V01_VIDEO), keep_readings=True)
    secs = time.perf_counter() - t0
    res = score(events, readings, load_truth(V01_KEY))
    res["source"] = "v0.1 Haven Swiftplay, OBS 1080p (development match, not held out)"
    res["frames_read"] = len(readings)
    res["seconds"] = round(secs, 1)
    _write(out, res)
    return res


SESSION_MAX_S = 5 * 3600.0


def session_answer_keys(folder: Path) -> list[Path]:
    """Anonymized answer keys for a held-out session, built once from its riot/ match data into
    <session>/answer_key/ (never into tests/: held-out data stays out of the repository)."""
    from make_answer_key import anonymize

    out = folder / "answer_key"
    for mdir in sorted((folder / "riot").glob("*")):
        if (mdir / "match.json").exists() and not (out / f"{mdir.name}.json").exists():
            anonymize(mdir, mdir.name, out)
    return sorted(out.glob("*.json"))


def heldout_sessions() -> list[Path]:
    return sorted(p for p in TESTDATA.glob("*") if (p / "session.json").exists()) if TESTDATA.exists() else []


def run_session(folder: Path, out: Path) -> dict:
    from valcoach.events.builder import build_from_views
    from valcoach.hud.sources import archive_views, session_recordings

    keys = session_answer_keys(folder)
    if not keys:
        return {"session": folder.name, "error": "no match data in <session>/riot/: rerun "
                "tools/record_matches.py --fetch-only <session> while the Riot Client is open"}
    results = {"session": folder.name, "matches": []}
    for n, rec in enumerate(session_recordings(folder)):
        t0 = time.perf_counter()
        events, readings = build_from_views(archive_views(rec, regions=["top", "killfeed", "bottom"]),
                                            keep_readings=True)
        secs = time.perf_counter() - t0
        for key in keys:  # every match in the session; keys whose rounds don't line up aren't in this recording
            res = score(events, readings, load_truth(key), lo=-SESSION_MAX_S, hi=SESSION_MAX_S)
            if "not in this recording" in res.get("error", ""):
                continue
            res.update({"key": key.name, "recording": n, "frames_read": len(readings),
                        "seconds": round(secs, 1)})
            results["matches"].append(res)
    _write(out, results)
    return results


def _write(out: Path, res: dict) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "hud_accuracy.json").write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")


def summary(res: dict) -> str:
    if "error" in res:
        return f"error: {res['error']}"
    L = [f"offset {res['offset_s']} s, {res.get('frames_read')} frames in {res.get('seconds')} s"]
    for k in ("round_starts", "round_ends", "plants", "my_kills", "my_deaths"):
        m = res[k]
        L.append(f"  {k}: {m['matched']}/{m['truth']} found, {m['found'] - m['matched']} false, "
                 f"max err {m['abs_err_max']} s (missed {m['missed']}, false {m['false']})")
    L.append(f"  round won/lost: {res['round_won']['correct']}/{res['round_won']['checked']}")
    if "frames" in res:
        L.append(f"  single frames: {res['frames']}")
    for k in ("combat_report", "credits"):
        if k in res:
            L.append(f"  {k}: " + json.dumps({x: y for x, y in res[k].items() if x != 'rows'}))
    return "\n".join(L)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["v01", "heldout", "session"])
    ap.add_argument("folder", nargs="?")
    a = ap.parse_args(argv)
    dev = Path(os.environ.get("LOCALAPPDATA", ".")) / "ValCoach" / "dev" / "hud_accuracy"
    if a.what == "v01":
        print(summary(run_v01(dev / "v01")))
        return 0
    folders = [Path(a.folder)] if a.what == "session" else heldout_sessions()
    if not folders:
        print(f"No held-out sessions in {TESTDATA}: record them with tools/record_matches.py first.")
        return 1
    for f in folders:
        res = run_session(f, dev / f.name)
        print(f"== {f.name}")
        for m in res.get("matches", []) or [res]:
            print(summary(m))
    return 0


if __name__ == "__main__":
    sys.exit(main())

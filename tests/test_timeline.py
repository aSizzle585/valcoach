from pathlib import Path

from conftest import GAME_START, ME, kill, make_match, round_, view

from valcoach.analysis.economy import normalize_buy_type, player_buy_type, team_buy_type
from valcoach.analysis.timeline import (
    SCORE_DELAY_MS,
    ScoreEvent,
    Segment,
    choose_offset,
    estimate_offset_ms,
    half_parity,
    to_video_time,
)
from valcoach.config import EconomyConfig
from valcoach.sessions import Session, sessions_for_match


def test_player_and_team_buy_types():
    e = EconomyConfig()
    assert [player_buy_type(v, e) for v in (800, 2000, 3300, 4700)] == ["eco", "half", "light", "full"]
    assert [team_buy_type(v, e) for v in (3000, 8000, 15000, 22000)] == ["eco", "semi-eco", "semi-buy", "full-buy"]
    assert team_buy_type(22000, e, is_pistol=True) == "pistol"


def test_normalize_dataset_labels():
    assert normalize_buy_type("Full buy") == "full-buy"
    assert normalize_buy_type("Semi-eco") == "semi-eco"
    assert normalize_buy_type("SEMI BUY") == "semi-buy"
    assert normalize_buy_type("Pistol Won") == "pistol"
    assert normalize_buy_type("Eco: 0-5k") == "eco"
    assert normalize_buy_type("banana") is None


def test_half_parity_with_overtime():
    assert [half_parity(r, 12) for r in (0, 11, 12, 23, 24, 25, 26)] == [0, 0, 1, 1, 0, 1, 0]
    assert [half_parity(r, 4) for r in (0, 3, 4, 7)] == [0, 0, 1, 1]


def test_sides_inferred_from_plants():
    # Blue (you) planted in round 1 -> Blue attacks first half, defends second.
    rounds = [round_(i, "Red", [], planter=ME if i == 1 else None) for i in range(14)]
    m = view(make_match(rounds))
    assert m.rounds[0].my_side == "attack"
    assert m.rounds[12].my_side == "defense"
    assert m.rounds[12].is_pistol


def test_swiftplay_half_length():
    rounds = [round_(i, "Red", [], planter="e1" if i == 0 else None) for i in range(6)]
    m = view(make_match(rounds, queue="swiftplay"))
    assert m.half == 4
    assert m.rounds[0].my_side == "defense"
    assert m.rounds[4].my_side == "attack" and m.rounds[4].is_pistol


def test_offset_estimated_from_score_changes():
    rounds = []
    for i in range(5):
        end_game_ms = 120_000 * (i + 1)
        rounds.append(round_(i, "Red", [kill(30_000, "e1", ME, game_ms=end_game_ms)]))
    m = view(make_match(rounds))
    true_offset = 64_600  # about what a real Swiftplay match showed
    lag = SCORE_DELAY_MS + 1000  # Riot's score delay + half a 2 s poll
    events = [ScoreEvent(GAME_START + 120_000 * (i + 1) + true_offset + lag, 0, i + 1) for i in range(5)]
    off, n = estimate_offset_ms(m, events, poll_ms=2000)
    assert n == 5
    assert off == true_offset


def test_offset_ignores_implausible_values():
    m = view(make_match([round_(0, "Red", [kill(30_000, "e1", ME, game_ms=60_000)])]))
    off, n = estimate_offset_ms(m, [ScoreEvent(GAME_START + 10 * 60_000, 0, 1)])
    assert (off, n) == (None, 1)


def _live_swiftplay_match():
    """Timings from the first live test (Haven Swiftplay, 2026-12-05), relative to
    gameStartMillis. By eye from the recording, the true offset was 64.4-64.9 s."""
    timings = [  # (code, last kill round_ms, last kill game_ms, defuse round_ms)
        ("Defuse", 44_976, 100_045, 55_238),
        ("Elimination", 59_839, 207_149, 0),
        ("Elimination", 45_765, 289_923, 0),
        ("Elimination", 36_530, 363_460, 0),
        ("Defuse", 50_542, 466_009, 61_038),
        ("Defuse", 43_728, 557_235, 54_360),
        ("Defuse", 43_515, 648_387, 58_199),
    ]
    rounds = []
    for i, (code, round_ms, game_ms, defuse_ms) in enumerate(timings):
        r = round_(i, "Red", [kill(round_ms, "e1", "a1", game_ms=game_ms)], code=code)
        r["defuseRoundTime"] = defuse_ms
        rounds.append(r)
    score_seen = [180_748, 277_735, 356_543, 431_321, 546_433, 637_375, 736_459]  # total = 1..7
    events = [ScoreEvent(GAME_START + t, 0, i + 1) for i, t in enumerate(score_seen)]
    return view(make_match(rounds, queue="swiftplay")), events


def test_offset_from_live_match_timings():
    m, events = _live_swiftplay_match()
    assert m.rounds[0].end_game_ms == 100_045 - 44_976 + 55_238  # defuse rounds count too
    off, n = estimate_offset_ms(m, events, poll_ms=2000)
    assert n == 7
    assert 63_600 <= off <= 65_900  # within ~1 s of what the video showed


def test_choose_offset_falls_back_to_watcher_start_then_zero():
    m, _ = _live_swiftplay_match()
    off, how = choose_offset(m, [], GAME_START + 63_302)
    assert off == 63_302 and "watcher saw the match start" in how
    off, how = choose_offset(m, [], None)
    assert off == 0 and "--offset-ms" in how
    off, how = choose_offset(m, [ScoreEvent(GAME_START + 3_600_000, 0, 1)], GAME_START + 63_302)
    assert off == 63_302 and "implausible" in how


def test_sessions_for_match_skips_previous_back_to_back_session(tmp_path):
    def session(name, start, end):
        d = tmp_path / name
        d.mkdir()
        s = Session(dir=d, started_epoch_ms=GAME_START + start, ended_epoch_ms=GAME_START + end)
        s.save()
        return s

    # Folder names sort in time order, like the watcher's timestamped folders.
    # Last match "ended" 10 s after this agent select began: the PC clock and Riot's differ a little.
    session("a_prev", -15 * 60_000, 10_000)
    session("b_this", 63_000, 740_000)
    session("c_next", 900_000, 1_500_000)  # next match, started after this one ended
    found = [s.dir.name for s in sessions_for_match(tmp_path, GAME_START, 665_000)]
    assert found == ["b_this"]


def test_video_time_mapping_across_segments():
    seg1 = Segment(Path("a.mkv"), GAME_START - 30_000, duration_s=600)
    seg2 = Segment(Path("b.mkv"), GAME_START + 900_000, duration_s=600)
    hit = to_video_time(60_000, GAME_START, 1_000, [seg1, seg2])
    assert hit and hit[0] is seg1 and abs(hit[1] - 91.0) < 1e-9
    hit = to_video_time(1_000_000, GAME_START, 0, [seg1, seg2])
    assert hit and hit[0] is seg2 and abs(hit[1] - 100.0) < 1e-9
    assert to_video_time(700_000, GAME_START, 0, [seg1, seg2]) is None

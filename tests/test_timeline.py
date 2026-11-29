from pathlib import Path

from conftest import GAME_START, ME, kill, make_match, round_, view

from valcoach.analysis.economy import normalize_buy_type, player_buy_type, team_buy_type
from valcoach.analysis.timeline import ScoreEvent, Segment, estimate_offset_ms, half_parity, to_video_time
from valcoach.config import EconomyConfig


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
    true_offset = 2_500
    events = [ScoreEvent(GAME_START + 120_000 * (i + 1) + true_offset + 1000, 0, i + 1) for i in range(5)]
    off, n = estimate_offset_ms(m, events, poll_ms=2000)
    assert n == 5
    assert off == true_offset


def test_offset_ignores_implausible_values():
    m = view(make_match([round_(0, "Red", [kill(30_000, "e1", ME, game_ms=60_000)])]))
    off, n = estimate_offset_ms(m, [ScoreEvent(GAME_START + 10 * 60_000, 0, 1)])
    assert (off, n) == (0, 0)


def test_video_time_mapping_across_segments():
    seg1 = Segment(Path("a.mkv"), GAME_START - 30_000, duration_s=600)
    seg2 = Segment(Path("b.mkv"), GAME_START + 900_000, duration_s=600)
    hit = to_video_time(60_000, GAME_START, 1_000, [seg1, seg2])
    assert hit and hit[0] is seg1 and abs(hit[1] - 91.0) < 1e-9
    hit = to_video_time(1_000_000, GAME_START, 0, [seg1, seg2])
    assert hit and hit[0] is seg2 and abs(hit[1] - 100.0) < 1e-9
    assert to_video_time(700_000, GAME_START, 0, [seg1, seg2]) is None

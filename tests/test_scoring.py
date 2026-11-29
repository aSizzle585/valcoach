from conftest import ALLIES, ENEMIES, ME, kill, make_match, round_, view

from valcoach.analysis.scoring import highlights, score_round, select_bad_rounds, was_traded
from valcoach.config import Config


def test_untraded_first_death_with_zero_damage_is_flagged():
    r = round_(1, "Red", [kill(12_000, "e1", ME), kill(30_000, "e2", "a1")])
    m = view(make_match([r]))
    f = score_round(m, m.rounds[0], Config().scoring)
    assert {"first_death", "untraded_death", "low_damage_death", "early_death"} <= set(f.codes)
    assert f.traded is False
    assert f.score >= Config().scoring.min_score
    assert f.focus_game_ms == 12_000


def test_traded_death_is_not_untraded():
    r = round_(1, "Red", [kill(25_000, "e1", ME), kill(26_500, "a1", "e1")], damage={ME: [("e1", 120)]})
    m = view(make_match([r]))
    assert was_traded(m, m.rounds[0], 3000) is True
    f = score_round(m, m.rounds[0], Config().scoring)
    assert "untraded_death" not in f.codes
    assert "low_damage_death" not in f.codes


def test_trade_outside_window_counts_as_untraded():
    r = round_(1, "Red", [kill(25_000, "e1", ME), kill(29_000, "a1", "e1")])
    m = view(make_match([r]))
    assert was_traded(m, m.rounds[0], 3000) is False


def test_lost_advantage_flagged_even_if_you_survived():
    kills = [kill(10_000, ME, "e1"), kill(12_000, "a1", "e2"), kill(14_000, "a2", "e3")]  # 5v2
    kills += [kill(20_000 + i * 1000, "e4", v) for i, v in enumerate(ALLIES)]  # 1v2
    kills += [kill(30_000, "e5", ME)]
    r = round_(1, "Red", kills, damage={ME: [("e1", 150)]})
    m = view(make_match([r]))
    f = score_round(m, m.rounds[0], Config().scoring)
    assert "lost_advantage" in f.codes
    assert f.max_advantage == 3


def test_revived_enemy_dying_twice_is_not_double_counted():
    # Enemy e1 dies, gets revived, dies again; e2 dies. Real low point is 5v3, not 5v2.
    kills = [kill(10_000, "a1", "e1"), kill(20_000, "a2", "e1"), kill(25_000, "a3", "e2")]
    kills += [kill(40_000 + i * 1000, "e3", v) for i, v in enumerate([ME, "a1", "a2", "a3", "a4"])]
    m = view(make_match([round_(1, "Red", kills)]))
    f = score_round(m, m.rounds[0], Config().scoring)
    assert f.max_advantage == 2


def test_revived_player_who_gets_a_kill_counts_as_alive():
    # e1 dies, is revived, then kills a1. After that kill e1 must count as alive again (5v4 -> 4v5).
    kills = [kill(10_000, "a1", "e1"), kill(20_000, "e1", "a1")]
    m = view(make_match([round_(1, "Red", kills)]))
    from valcoach.analysis.scoring import alive_after_kills

    assert [(a, e) for a, e, _ in alive_after_kills(m, m.rounds[0])] == [(5, 4), (4, 5)]


def test_bought_alone_while_team_ecos():
    loadouts = {ME: 4700, **{a: 800 for a in ALLIES}, **{e: 4000 for e in ENEMIES}}
    r = round_(3, "Red", [kill(40_000, "e1", ME)], loadouts=loadouts, damage={ME: [("e1", 140)]})
    m = view(make_match([round_(0, "Red", []), round_(1, "Red", []), round_(2, "Red", []), r]))
    f = score_round(m, m.rounds[3], Config().scoring)
    assert "bought_alone" in f.codes
    assert m.rounds[3].team_buy == "semi-eco"


def test_pistol_round_skips_economy_rules():
    loadouts = {ME: 800, **{a: 800 for a in ALLIES}}
    m = view(make_match([round_(0, "Red", [kill(40_000, "e1", ME)], loadouts=loadouts)]))
    assert m.rounds[0].is_pistol
    f = score_round(m, m.rounds[0], Config().scoring)
    assert not {"bought_alone", "saved_while_team_bought"} & set(f.codes)


def test_won_round_scores_lower():
    lost = view(make_match([round_(1, "Red", [kill(12_000, "e1", ME)])]))
    won = view(make_match([round_(1, "Blue", [kill(12_000, "e1", ME)])]))
    cfg = Config().scoring
    assert score_round(won, won.rounds[0], cfg).score == score_round(lost, lost.rounds[0], cfg).score * cfg.won_round_multiplier


def test_select_caps_and_sorts_by_round():
    rounds = [round_(i, "Red", [kill(5_000, "e1", ME)]) for i in range(8)]
    m = view(make_match(rounds))
    cfg = Config().scoring
    selected, all_flags = select_bad_rounds(m, cfg)
    assert len(all_flags) == 8
    assert len(selected) == cfg.max_flagged_rounds
    assert [f.round_num for f in selected] == sorted(f.round_num for f in selected)


def test_clutch_highlight():
    kills = [kill(5_000 + i * 1000, "e1", a) for i, a in enumerate(ALLIES)]  # you alone vs 5
    kills += [kill(30_000 + i * 1000, ME, e) for i, e in enumerate(ENEMIES)]
    m = view(make_match([round_(1, "Blue", kills)]))
    texts = [h.text for h in highlights(m)]
    assert "5-kill round (vandal-uuid)" in texts
    assert "Won a 1v5 clutch" in texts

import base64
import json

from conftest import ME, kill, make_match, round_, view

from valcoach.analysis.scoring import highlights, select_bad_rounds
from valcoach.coach.packet import build_packet
from valcoach.coach.prompts import REPORT_SCHEMA, CoachReport, build_system
from valcoach.config import Config
from valcoach.reference.benchmarks import import_benchmarks
from valcoach.riot.local import decode_private_presence, parse_presence


def _packet():
    pos = [{"subject": "e1", "viewRadians": 0, "location": {"x": 1000, "y": 0}},
           {"subject": "a1", "viewRadians": 0, "location": {"x": 0, "y": 500}}]
    r = round_(1, "Red", [kill(12_000, "e1", ME, positions=pos), kill(30_000, "e2", "a1")])
    m = view(make_match([round_(0, "Blue", []), r]))
    sel, flags = select_bad_rounds(m, Config().scoring)
    return build_packet(m, sel, flags, highlights(m), {})


def test_packet_is_anonymized():
    text = json.dumps(_packet())
    for leaked in ("RealName", "NA1", "Allya1", "Enemye1", '"me"', '"e1"'):
        assert leaked not in text
    assert "You (Unknown agent)" in text and "Enemy Unknown agent" in text


def test_packet_round_numbers_are_one_based_and_snapshot_has_distances():
    p = _packet()
    fr = p["flagged_rounds"][0]
    assert fr["round"] == 2
    snap = fr["your_death"]
    assert snap["distance_to_killer_m"] == 10
    assert snap["allies_alive"][0]["distance_m"] == 5
    assert p["rounds_overview"][1].startswith("R2 ")


def test_report_schema_matches_pydantic_model():
    assert set(REPORT_SCHEMA["required"]) == set(CoachReport.model_fields)
    assert "No benchmark data" in build_system(None)
    sys_with = build_system({"buy_type_win_rate": {"eco": {"played": 100, "won": 12, "rate": 0.12}}})
    assert "eco: 12% of 100 rounds" in sys_with


def test_presence_parsing_flat_and_nested():
    flat = {"sessionLoopState": "INGAME", "queueId": "competitive", "partyOwnerMatchScoreAllyTeam": 5,
            "partyOwnerMatchScoreEnemyTeam": 3}
    nested = {"matchPresenceData": {"sessionLoopState": "INGAME", "queueId": "unrated"},
              "partyPresenceData": {"partyOwnerMatchScoreAllyTeam": "2", "partyOwnerMatchScoreEnemyTeam": "1"}}
    for raw, q, score in ((flat, "competitive", (5, 3)), (nested, "unrated", (2, 1))):
        b64 = base64.b64encode(json.dumps(raw).encode()).decode().rstrip("=")
        p = parse_presence(decode_private_presence(b64))
        assert p.in_game and p.queue_id == q and p.score == score


def test_benchmarks_aggregate_csv(tmp_path):
    f = tmp_path / "eco_stats.csv"
    f.write_text("Team,Type,Initiated,Won\nA,Eco,40,5\nB,Eco,60,7\nA,Full buy,100,55\nA,Pistol Won,10,5\n")
    data = import_benchmarks([f], min_rounds=30)
    assert data["buy_type_win_rate"]["eco"] == {"played": 100, "won": 12, "rate": 0.12}
    assert data["buy_type_win_rate"]["full-buy"]["rate"] == 0.55
    assert "pistol" not in data["buy_type_win_rate"]


def test_benchmarks_round_level_matchups(tmp_path):
    rows = ["Match Name,Map,Round Number,Team,Type,Outcome"]
    for i in range(40):
        eco_wins = i < 8
        rows.append(f"M1,Ascent,{i},A,Eco,{'Win' if eco_wins else 'Loss'}")
        rows.append(f"M1,Ascent,{i},B,Full buy,{'Loss' if eco_wins else 'Win'}")
    f = tmp_path / "eco_rounds.csv"
    f.write_text("\n".join(rows))
    data = import_benchmarks([f], min_rounds=30)
    assert data["matchups"]["eco vs full-buy"]["rate"] == 0.2
    assert data["matchups"]["full-buy vs eco"]["rate"] == 0.8

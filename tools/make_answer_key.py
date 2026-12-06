"""Turns a v0.1 match.json into an anonymized answer key under tests/answer_key/.

- keeps only the fields ValCoach's models read
- every player id becomes a pseudonym ("me", "allyN", "enemyN")
- names, tags, party ids and the Riot match id are dropped
- game-asset UUIDs (agents, weapons, armour) become readable tokens such as
  "agent:Clove" / "weapon:Vandal" (from the cached valorant-api.com data), or
  "asset:N" when unknown, so no UUID-shaped string is left for the privacy check
  to confuse with an account or match id

    .venv\\Scripts\\python tools\\make_answer_key.py data\\matches\\<id> NAME
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from valcoach.riot.models import MatchDetails  # noqa: E402

UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def _asset_names() -> dict[str, str]:
    names: dict[str, str] = {}
    cache = ROOT / "data" / "cache"
    for kind, file in (("agent", "agents.json"), ("weapon", "weapons.json")):
        p = cache / file
        if p.exists():
            for a in json.loads(p.read_text(encoding="utf-8")):
                names[a["uuid"].lower()] = f"{kind}:{a['displayName']}"
    return names


def anonymize(match_dir: Path, name: str, out_dir: Path | None = None) -> Path:
    raw = json.loads((match_dir / "match.json").read_text(encoding="utf-8"))
    me = json.loads((match_dir / "meta.json").read_text(encoding="utf-8"))["puuid"]
    md = MatchDetails.model_validate(raw)
    my_team = next(p.team_id for p in md.players if p.subject == me)
    ids = {me: "me"}
    for p in md.players:
        ids.setdefault(p.subject, f"{'ally' if p.team_id == my_team else 'enemy'}{len(ids)}")
    data = md.model_dump(by_alias=True)
    for p in data["players"]:
        p["gameName"] = p["tagLine"] = p["partyId"] = ""
    data["matchInfo"]["matchId"] = name
    text = json.dumps(data)
    for real, fake in ids.items():
        text = text.replace(real, fake)
    assets, unknown = _asset_names(), {}

    def token(m: re.Match) -> str:
        u = m.group(0).lower()
        return assets.get(u) or unknown.setdefault(u, f"asset:{len(unknown) + 1}")

    text = UUID.sub(token, text)
    out = json.loads(text)
    out["_me"] = "me"
    dst = (out_dir or ROOT / "tests" / "answer_key") / f"{name}.json"
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(json.dumps(out, separators=(",", ":")), encoding="utf-8")
    written = dst.read_text(encoding="utf-8")
    assert me not in written and not UUID.search(written)
    return dst


if __name__ == "__main__":
    print(anonymize(Path(sys.argv[1]), sys.argv[2]))

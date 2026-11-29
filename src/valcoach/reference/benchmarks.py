"""Imports pro (VCT / vlr.gg / Kaggle) economy CSVs into data/benchmarks.json.

Two CSV shapes are understood:
- aggregate: one row per (team, buy type) with "initiated"/"played" and "won" counts
- round-level: one row per team per round with a buy type and an outcome; when
  match + round columns exist, the two teams' rows are paired into matchups
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

import pandas as pd

from ..analysis.economy import PISTOL, normalize_buy_type

TYPE_COLS = ["type", "buy type", "buy_type", "eco type", "economy type", "category"]
PLAYED_COLS = ["initiated", "played", "rounds", "rounds played", "count", "total"]
WON_COLS = ["won", "wins", "rounds won"]
OUTCOME_COLS = ["outcome", "result", "round outcome", "win", "winner"]
MATCH_COLS = ["match id", "match_id", "match name", "match", "game id"]
MAP_COLS = ["map", "map name"]
ROUND_COLS = ["round number", "round_number", "round", "round num"]


def _col(df: pd.DataFrame, names: list[str]) -> str | None:
    lower = {c.lower().strip(): c for c in df.columns}
    return next((lower[n] for n in names if n in lower), None)


def _is_win(v) -> bool:
    return str(v).strip().lower() in ("win", "won", "1", "true", "w", "yes")


def import_benchmarks(paths: list[Path], min_rounds: int = 30) -> dict:
    by_type: dict[str, list[int]] = defaultdict(lambda: [0, 0])  # played, won
    matchups: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for p in paths:
        df = pd.read_csv(p)
        tcol = _col(df, TYPE_COLS)
        if not tcol:
            raise ValueError(f"{p.name}: no buy-type column found. Columns: {list(df.columns)}")
        pcol, wcol, ocol = _col(df, PLAYED_COLS), _col(df, WON_COLS), _col(df, OUTCOME_COLS)
        df["_type"] = df[tcol].astype(str).map(normalize_buy_type)
        df = df[df["_type"].notna()]

        if pcol and wcol:  # aggregate counts
            played = pd.to_numeric(df[pcol], errors="coerce").fillna(0).astype(int)
            won = pd.to_numeric(df[wcol], errors="coerce").fillna(0).astype(int)
            for t, n, w in zip(df["_type"], played, won):
                by_type[t][0] += n
                by_type[t][1] += w
            continue

        if not (ocol or wcol):
            raise ValueError(f"{p.name}: no played/won counts or outcome column. Columns: {list(df.columns)}")
        df["_won"] = df[ocol or wcol].map(_is_win)
        for t, w in zip(df["_type"], df["_won"]):
            by_type[t][0] += 1
            by_type[t][1] += int(w)

        key_cols = [c for c in (_col(df, MATCH_COLS), _col(df, MAP_COLS), _col(df, ROUND_COLS)) if c]
        if _col(df, MATCH_COLS) and _col(df, ROUND_COLS):
            for _, g in df.groupby(key_cols):
                if len(g) != 2:
                    continue
                (ta, wa), (tb, wb) = zip(g["_type"], g["_won"])
                if PISTOL in (ta, tb) or wa == wb:
                    continue
                for mine, theirs, won in ((ta, tb, wa), (tb, ta, wb)):
                    k = f"{mine} vs {theirs}"
                    matchups[k][0] += 1
                    matchups[k][1] += int(won)

    def rates(d: dict[str, list[int]]) -> dict:
        return {k: {"played": n, "won": w, "rate": w / n} for k, (n, w) in sorted(d.items()) if n >= min_rounds}

    by_type.pop(PISTOL, None)  # both teams are on pistols; ~50% by definition
    return {"source": [p.name for p in paths], "buy_type_win_rate": rates(by_type), "matchups": rates(matchups)}


def save_benchmarks(data: dict, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, indent=2), encoding="utf-8")


def load_benchmarks(path: Path) -> dict | None:
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))

"""SQLite history: matches, per-round stats (for personal baselines later), flags, reports."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS matches (
    match_id TEXT PRIMARY KEY,
    game_start_ms INTEGER,
    map TEXT,
    queue TEXT,
    agent TEXT,
    result TEXT,
    score TEXT,
    analyzed_at INTEGER
);
CREATE TABLE IF NOT EXISTS round_stats (
    match_id TEXT,
    round_num INTEGER,
    side TEXT,
    won INTEGER,
    kills INTEGER,
    damage INTEGER,
    died INTEGER,
    first_death INTEGER,
    traded INTEGER,
    my_buy TEXT,
    team_buy TEXT,
    enemy_buy TEXT,
    bad_score REAL,
    flagged INTEGER,
    reasons TEXT,
    PRIMARY KEY (match_id, round_num)
);
CREATE TABLE IF NOT EXISTS reports (
    match_id TEXT PRIMARY KEY,
    created_at INTEGER,
    model TEXT,
    input_tokens INTEGER,
    output_tokens INTEGER,
    path TEXT
);
CREATE TABLE IF NOT EXISTS api_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL,
    provider TEXT,
    model TEXT,
    purpose TEXT,
    match_id TEXT,
    input_tokens INTEGER,
    cache_read_tokens INTEGER,
    cache_write_short_tokens INTEGER,
    cache_write_long_tokens INTEGER,
    output_tokens INTEGER,
    reasoning_tokens INTEGER,
    cost_usd REAL,
    request_id TEXT,
    duration_ms INTEGER,
    stop_reason TEXT,
    status TEXT,
    error TEXT,
    raw_usage TEXT
);
"""


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def save_match(self, match_id: str, game_start_ms: int, map_name: str, queue: str, agent: str,
                   result: str, score: str) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO matches VALUES (?,?,?,?,?,?,?,?)",
            (match_id, game_start_ms, map_name, queue, agent, result, score, int(time.time())),
        )
        self.db.commit()

    def save_rounds(self, match_id: str, rows: list[dict]) -> None:
        self.db.executemany(
            "INSERT OR REPLACE INTO round_stats VALUES "
            "(:match_id,:round_num,:side,:won,:kills,:damage,:died,:first_death,:traded,"
            ":my_buy,:team_buy,:enemy_buy,:bad_score,:flagged,:reasons)",
            [{**r, "match_id": match_id, "reasons": json.dumps(r.get("reasons", []))} for r in rows],
        )
        self.db.commit()

    def save_report(self, match_id: str, model: str, input_tokens: int, output_tokens: int, path: Path) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO reports VALUES (?,?,?,?,?,?)",
            (match_id, int(time.time()), model, input_tokens, output_tokens, str(path)),
        )
        self.db.commit()

    def save_api_call(self, row: dict) -> None:
        cols = ("ts provider model purpose match_id input_tokens cache_read_tokens cache_write_short_tokens "
                "cache_write_long_tokens output_tokens reasoning_tokens cost_usd request_id duration_ms "
                "stop_reason status error").split()
        vals = [row.get(c) for c in cols] + [json.dumps(row.get("raw_usage", {}))]
        self.db.execute(f"INSERT INTO api_calls ({','.join(cols)},raw_usage) VALUES ({','.join('?' * len(vals))})", vals)
        self.db.commit()

    def latest_match_id(self) -> str | None:
        row = self.db.execute("SELECT match_id FROM matches ORDER BY game_start_ms DESC LIMIT 1").fetchone()
        return row[0] if row else None

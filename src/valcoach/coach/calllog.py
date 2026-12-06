"""Per-call log: one row in `api_calls` (SQLite) and one line in logs/api_calls.jsonl (rule R5)."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..core.logs import redact
from ..storage import Store
from .pricing import Usage


@dataclass
class CallRecord:
    provider: str
    model: str
    purpose: str  # report | followup | count
    usage: Usage = field(default_factory=Usage)
    cost_usd: float | None = None
    request_id: str = ""
    duration_ms: int = 0
    stop_reason: str = ""
    status: str = "ok"  # ok | error
    error: str = ""
    raw_usage: dict = field(default_factory=dict)
    match_id: str = ""
    ts: float = field(default_factory=time.time)

    def as_dict(self) -> dict:
        d = {"ts": round(self.ts, 3), "provider": self.provider, "model": self.model, "purpose": self.purpose,
             "match_id": self.match_id, **self.usage.as_dict(), "total_input_tokens": self.usage.total_input,
             "cost_usd": self.cost_usd, "request_id": self.request_id, "duration_ms": self.duration_ms,
             "stop_reason": self.stop_reason, "status": self.status, "error": redact(self.error),
             "raw_usage": self.raw_usage}
        return d


class ApiCallLog:
    def __init__(self, db_path: Path | None, jsonl_path: Path | None):
        self.db_path, self.jsonl_path = db_path, jsonl_path

    def record(self, rec: CallRecord) -> None:
        row = rec.as_dict()
        if self.jsonl_path:
            self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
            with self.jsonl_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        if self.db_path:
            store = Store(self.db_path)
            try:
                store.save_api_call(row)
            finally:
                store.close()

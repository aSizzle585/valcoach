"""tools/record_matches.py's match-data download, offline: every wait is announced and bounded."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import record_matches as R  # noqa: E402


def _status(code: int, retry_after: str | None = None) -> httpx.HTTPStatusError:
    req = httpx.Request("GET", "https://pd.example/x")
    resp = httpx.Response(code, request=req, headers={"Retry-After": retry_after} if retry_after else {})
    return httpx.HTTPStatusError(str(code), request=req, response=resp)


@pytest.fixture
def sleeps(monkeypatch):
    waits: list[float] = []
    monkeypatch.setattr(R.time, "sleep", waits.append)
    return waits


def test_a_request_retries_with_a_line_for_every_wait(sleeps):
    said: list[str] = []
    errors = iter([httpx.ReadTimeout("slow"), _status(429, "300")])

    def call():
        e = next(errors, None)
        if e:
            raise e
        return {"ok": 1}

    assert R._request("Listing your recent matches", call, said.append) == {"ok": 1}
    assert sleeps == [R.FETCH_BACKOFF_S[0], R.RATE_LIMIT_MAX_WAIT_S]  # Retry-After is capped
    assert sum("attempt" in m for m in said) == 3
    assert any("no answer in" in m for m in said) and any("too many requests" in m for m in said)


def test_a_request_gives_up_after_its_attempts(sleeps):
    def call():
        raise httpx.ConnectError("refused")

    with pytest.raises(RuntimeError, match="gave up after 3 attempts"):
        R._request("Match 1 of 1", call, lambda m: None)
    assert len(sleeps) == R.FETCH_ATTEMPTS - 1
    with pytest.raises(RuntimeError, match="sign in"):
        R._request("x", lambda: (_ for _ in ()).throw(_status(403)), lambda m: None)


def test_the_announced_worst_case_bounds_every_wait():
    assert 60 < R.fetch_worst_case_s() < 15 * 60


def test_sessions_missing_match_data(tmp_path):
    for name, has in (("a", False), ("b", True)):
        d = tmp_path / name
        d.mkdir()
        (d / "session.json").write_text(json.dumps({"started_epoch_ms": 0}))
        if has:
            (d / "riot" / "12345678").mkdir(parents=True)
            (d / "riot" / "12345678" / "match.json").write_text("{}")
    (tmp_path / "not_a_session").mkdir()
    assert [p.name for p in R.sessions_missing_match_data(tmp_path)] == ["a"]

"""Record a live provider response once, replay it forever (CLAUDE.md "API budget").

dump_*  : SDK response object -> sanitized JSON dict (ids and encrypted reasoning replaced)
load_*  : that dict -> the real SDK type again, so replay tests exercise the real field names.
Fixtures live in tests/fixtures/live/ and contain only structure, token counts and the model's
text about an already-anonymized packet: no keys, no images, no account data.
"""

from __future__ import annotations

import json
from pathlib import Path

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "live"


def _clean(obj):
    if isinstance(obj, dict):
        return {k: ("ENCRYPTED" if k == "encrypted_content" else _clean(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_clean(v) for v in obj]
    return obj


def dump_openai(resp) -> dict:
    d = _clean(resp.model_dump(mode="json", exclude_none=True, by_alias=True))
    d["id"] = "resp_FIXTURE"
    return d


def dump_anthropic(msg) -> dict:
    d = _clean(msg.model_dump(mode="json", exclude_none=True, by_alias=True))
    d["id"] = "msg_FIXTURE"
    return d


def load_openai(d: dict):
    from openai.types.responses import Response

    return Response.model_validate(d)


def load_anthropic(d: dict):
    from anthropic.types.beta import BetaMessage

    return BetaMessage.model_validate(d)


def save(name: str, provider: str, model: str, note: str, responses: list[dict], extra: dict | None = None) -> Path:
    FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    p = FIXTURE_DIR / f"{name}.{provider}.json"
    p.write_text(json.dumps({"provider": provider, "model": model, "note": note, "responses": responses,
                             **(extra or {})}, indent=1), encoding="utf-8")
    return p


def exists(name: str, provider: str) -> bool:
    return (FIXTURE_DIR / f"{name}.{provider}.json").exists()


def load_all() -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(FIXTURE_DIR.glob("*.json"))] if FIXTURE_DIR.exists() else []

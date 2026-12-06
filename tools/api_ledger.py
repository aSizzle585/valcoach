"""Dev-only spend ledger for live API calls (CLAUDE.md "API budget").

The ledger is data/api_spend.csv (gitignored with data/). Every live call is a row:
date, phase, provider, model, tokens (normalized), cost, note. Check it before any live call.

Caps (USD): total development spend $3.00, per phase $0.50. The remaining $2.00 is
reserved for the Phase 8 release test, so phase "8" has its own $2.00 cap and doesn't
count toward the $3.00. If a call would pass a cap, `check()` raises LedgerLimit: stop and ask.

    python tools/api_ledger.py                       # totals
    python tools/api_ledger.py check 1 0.05          # would $0.05 more in phase 1 be allowed?

Never writes keys or prompts, only numbers and a short note.
"""

from __future__ import annotations

import csv
import sys
from datetime import datetime
from pathlib import Path

LEDGER = Path(__file__).resolve().parents[1] / "data" / "api_spend.csv"
TOTAL_CAP = 3.00
PHASE_CAP = 0.50
RELEASE_PHASE = "8"
RELEASE_CAP = 2.00
FIELDS = ["date", "phase", "provider", "model", "input_tokens", "cached_tokens", "cache_write_tokens",
          "output_tokens", "cost_usd", "note"]


class LedgerLimit(RuntimeError):
    """A live call would pass a spend cap. Stop and ask the user."""


def rows(path: Path | None = None) -> list[dict]:
    path = path or LEDGER
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def phase_total(phase: str, path: Path | None = None) -> float:
    return sum(float(r["cost_usd"]) for r in rows(path) if r["phase"] == str(phase))


def dev_total(path: Path | None = None) -> float:
    """Development spend: everything except the reserved release-test phase."""
    return sum(float(r["cost_usd"]) for r in rows(path) if r["phase"] != RELEASE_PHASE)


def check(phase: str, estimate: float, path: Path | None = None) -> None:
    """Raise LedgerLimit if `estimate` more dollars would pass the phase or total cap."""
    phase, path = str(phase), path or LEDGER
    if phase == RELEASE_PHASE:
        if phase_total(phase, path) + estimate > RELEASE_CAP:
            raise LedgerLimit(f"Phase 8 would pass its ${RELEASE_CAP:.2f} release reserve.")
        return
    if phase_total(phase, path) + estimate > PHASE_CAP:
        raise LedgerLimit(f"Phase {phase} would pass its ${PHASE_CAP:.2f} cap "
                          f"(spent ${phase_total(phase, path):.4f}, this call ~${estimate:.4f}).")
    if dev_total(path) + estimate > TOTAL_CAP:
        raise LedgerLimit(f"Development spend would pass ${TOTAL_CAP:.2f} "
                          f"(spent ${dev_total(path):.4f}, this call ~${estimate:.4f}).")


def add(phase: str, provider: str, model: str, cost_usd: float, note: str = "", *, input_tokens: int = 0,
        cached_tokens: int = 0, cache_write_tokens: int = 0, output_tokens: int = 0, path: Path | None = None) -> None:
    path = path or LEDGER
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, FIELDS)
        if new:
            w.writeheader()
        w.writerow({"date": datetime.now().strftime("%Y-%m-%d %H:%M"), "phase": str(phase), "provider": provider,
                    "model": model, "input_tokens": input_tokens, "cached_tokens": cached_tokens,
                    "cache_write_tokens": cache_write_tokens, "output_tokens": output_tokens,
                    "cost_usd": f"{cost_usd:.6f}", "note": note[:120]})


def summary(path: Path | None = None) -> str:
    by_phase: dict[str, float] = {}
    for r in rows(path):
        by_phase[r["phase"]] = by_phase.get(r["phase"], 0.0) + float(r["cost_usd"])
    lines = [f"  phase {p}: ${c:.4f}" for p, c in sorted(by_phase.items())]
    lines.append(f"development total: ${dev_total(path):.4f} of ${TOTAL_CAP:.2f} "
                 f"(release reserve ${RELEASE_CAP:.2f}, phase cap ${PHASE_CAP:.2f})")
    return "\n".join(lines)


if __name__ == "__main__":
    if len(sys.argv) >= 4 and sys.argv[1] == "check":
        try:
            check(sys.argv[2], float(sys.argv[3]))
            print("ok")
        except LedgerLimit as e:
            print(f"STOP: {e}")
            sys.exit(1)
    else:
        print(summary())

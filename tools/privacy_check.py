"""Blocks commits that would leak private data. Run by the pre-commit hook and by pytest.

Fails when a file that is (or is about to be) committed:
- is an image or video outside tests/fixtures/masked/ (checked by extension AND file signature)
- contains a UUID-shaped string (Valorant account ids and match ids look like this)
- contains a 78-character Riot-API-style PUUID token
- contains a denylisted name or id: your Riot ID, other players' names, your account id
  (and its base64 form, as Valorant writes it in logs), or a match id

The denylist is built only from LOCAL, never-committed sources:
- %LOCALAPPDATA%\\ValCoach\\dev\\privacy_denylist.txt (one entry per line, # = comment)
- data/matches/*/meta.json and match.json from v0.1 (ids, names, tags, match ids)
On a machine without them the structural checks still run and a warning is printed.
Matches are reported by rule and denylist entry number, never by printing the value.

    .venv\\Scripts\\python tools\\privacy_check.py            # everything tracked or about to be
    .venv\\Scripts\\python tools\\privacy_check.py --staged   # staged changes only (pre-commit)
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MASKED_DIR = "tests/fixtures/masked/"
DENYLIST_FILE = Path(os.environ.get("LOCALAPPDATA", "")) / "ValCoach" / "dev" / "privacy_denylist.txt"
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".ico", ".heic"}
VIDEO_EXT = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".m4v", ".wmv"}
SIGNATURES = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a", b"\x1a\x45\xdf\xa3")  # png jpg gif mkv/webm
UUID_RE = re.compile(rb"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
PUUID78_RE = re.compile(rb"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{78}(?![A-Za-z0-9_-])")
MIN_NAME = 3


def load_denylist(root: Path = ROOT, extra_file: Path = DENYLIST_FILE) -> list[tuple[bytes, str]]:
    """[(lower-cased bytes, source label)]. Never committed, never printed."""
    items: list[tuple[str, str]] = []
    if extra_file.exists():
        for line in extra_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                items.append((line, "local denylist file"))
    for meta in (root / "data" / "matches").glob("*/meta.json"):
        puuid = json.loads(meta.read_text(encoding="utf-8")).get("puuid", "")
        if puuid:
            items.append((puuid, "your account id"))
            b64 = base64.b64encode(puuid.encode()).decode()
            items += [(b64, "your account id (base64)"), (b64.rstrip("="), "your account id (base64)")]
    for match in (root / "data" / "matches").glob("*/match.json"):
        raw = json.loads(match.read_text(encoding="utf-8"))
        items.append((raw.get("matchInfo", {}).get("matchId", ""), "match id"))
        for p in raw.get("players", []):
            for key, label in (("subject", "player id"), ("gameName", "player name"), ("tagLine", "player tag"),
                               ("partyId", "party id")):
                items.append((p.get(key, ""), label))
    seen, out = set(), []
    for value, label in items:
        v = value.strip().lower().encode()
        if len(v) >= MIN_NAME and v not in seen:
            seen.add(v)
            out.append((v, label))
    return out


def scan_bytes(path: str, data: bytes, denylist: list[tuple[bytes, str]]) -> list[str]:
    """Violations for one file (path relative to the repo, forward slashes)."""
    problems = []
    ext = Path(path).suffix.lower()
    is_media = ext in IMAGE_EXT | VIDEO_EXT or data.startswith(SIGNATURES) or data[8:12] == b"WEBP"
    if is_media:
        if ext in VIDEO_EXT or data.startswith(b"\x1a\x45\xdf\xa3"):
            problems.append(f"{path}: video/recording files are never committed")
        elif not path.startswith(MASKED_DIR):
            problems.append(f"{path}: image outside {MASKED_DIR} (only name-masked fixtures may be committed)")
        return problems  # binary: the text rules below don't apply
    lines = data.split(b"\n")
    for n, line in enumerate(lines, 1):
        if UUID_RE.search(line):
            problems.append(f"{path}:{n}: UUID-shaped string (looks like an account or match id)")
        if any(_looks_like_puuid(m.group(0)) for m in PUUID78_RE.finditer(line)):
            problems.append(f"{path}:{n}: 78-character PUUID-shaped token")
        low = line.lower()
        for k, (value, label) in enumerate(denylist, 1):
            if value in low:
                problems.append(f"{path}:{n}: contains a denylisted {label} (entry #{k})")
    return problems


def _looks_like_puuid(tok: bytes) -> bool:
    """Real ids mix letters and digits with many distinct characters; '-----' dividers don't."""
    return any(c in b"0123456789" for c in tok) and any(c.isalpha() for c in tok.decode()) and len(set(tok)) > 12


def _git(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True).stdout


def files_to_check(staged: bool) -> list[tuple[str, bytes]]:
    if staged:
        names = _git("diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z").split(b"\0")
        return [(n.decode(), _git("show", f":{n.decode()}")) for n in names if n]
    names = _git("ls-files", "-z", "--cached", "--others", "--exclude-standard").split(b"\0")
    out = []
    for n in names:
        p = ROOT / n.decode()
        if n and p.is_file():
            out.append((n.decode(), p.read_bytes()))
    return out


def check(staged: bool = False) -> tuple[list[str], int, int]:
    denylist = load_denylist()
    files = files_to_check(staged)
    problems = [p for path, data in files for p in scan_bytes(path, data, denylist)]
    return problems, len(files), len(denylist)


def main() -> int:
    staged = "--staged" in sys.argv
    problems, n_files, n_deny = check(staged)
    if n_deny == 0:
        print("privacy check: WARNING no local denylist sources found; only structural checks ran")
    if problems:
        print(f"privacy check: FAILED ({len(problems)} problem(s) in {n_files} file(s))")
        for p in problems[:50]:
            print("  " + p)
        return 1
    print(f"privacy check: ok ({n_files} file(s), {n_deny} denylist entries)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

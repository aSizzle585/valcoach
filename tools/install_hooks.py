"""Installs the git pre-commit hook that runs tools/privacy_check.py on staged files.

Git doesn't version hooks, so run this once per clone:
    .venv\\Scripts\\python tools\\install_hooks.py
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOOK = """#!/bin/sh
# Installed by tools/install_hooks.py. Blocks commits that would leak images,
# recordings, Riot IDs, player names, or account/match ids.
if [ -x ./.venv/Scripts/python.exe ]; then PY=./.venv/Scripts/python.exe; else PY=python; fi
exec "$PY" tools/privacy_check.py --staged
"""


def main() -> None:
    path = ROOT / ".git" / "hooks" / "pre-commit"
    path.write_text(HOOK, encoding="utf-8", newline="\n")
    path.chmod(0o755)
    print(f"installed {path}")


if __name__ == "__main__":
    main()

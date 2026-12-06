"""The one place that builds app-data paths (R8): everything lives in %LOCALAPPDATA%\\ValCoach.

`VALCOACH_HOME` overrides the root (tests point it at a temporary folder).
"""

from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "ValCoach"


def root() -> Path:
    override = os.environ.get("VALCOACH_HOME")
    if override:
        return Path(override)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / APP_NAME
    return Path.home() / ".local" / "share" / APP_NAME  # non-Windows dev machines only


def _dir(*parts: str, create: bool = True) -> Path:
    p = root().joinpath(*parts)
    if create:
        p.mkdir(parents=True, exist_ok=True)
    return p


def bin_dir(create: bool = True) -> Path:
    """Bundled ffmpeg is extracted here once (Phase 8)."""
    return _dir("bin", create=create)


def buffer_dir(create: bool = True) -> Path:
    """The live ring of short video segments."""
    return _dir("buffer", create=create)


def matches_dir(create: bool = True) -> Path:
    return _dir("matches", create=create)


def match_dir(match_id: str, create: bool = True) -> Path:
    return _dir("matches", match_id, create=create)


def logs_dir(create: bool = True) -> Path:
    return _dir("logs", create=create)


def cache_dir(create: bool = True) -> Path:
    return _dir("cache", create=create)


def dev_dir(create: bool = True) -> Path:
    """Dev-only tools and measurements (PresentMon, A/B results). Never used by the shipped app."""
    return _dir("dev", create=create)


def layout_file() -> Path:
    """The detected HUD layout, re-checked at the start of each match (hud/layout_detect.py)."""
    return root() / "layout.json"


def replays_dir(create: bool = True) -> Path:
    """Output of `valcoach replay`."""
    return _dir("replays", create=create)

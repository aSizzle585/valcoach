"""`valcoach doctor`: checks every dependency in order and says how to fix what's missing."""

from __future__ import annotations

import os
import tempfile

import httpx
from rich.console import Console
from rich.table import Table

from .capture.obs import OBS, OBSUnavailable
from .coach.client import model_for
from .config import PROJECT_ROOT, Config
from .media.clips import FFmpegMissing, find_ffmpeg
from .riot.local import LocalClient, read_lockfile
from .riot.remote import RemoteClient, detect_client_version, detect_shard


def run_doctor(cfg: Config, console: Console) -> bool:
    t = Table(show_header=True, header_style="bold")
    t.add_column("Check")
    t.add_column("")
    t.add_column("Details", overflow="fold")
    ok_all = True

    def row(name: str, ok: bool | None, detail: str) -> None:
        nonlocal ok_all
        mark = "[green]OK[/]" if ok else "[yellow]--[/]" if ok is None else "[red]FAIL[/]"
        if ok is False:
            ok_all = False
        t.add_row(name, mark, detail)

    cfg_file = PROJECT_ROOT / "config.toml"
    row("config.toml", cfg_file.exists() or None,
        str(cfg_file) if cfg_file.exists() else "not found, using defaults (copy config.example.toml)")

    try:
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=cfg.data_dir):
            pass
        row("data dir", True, str(cfg.data_dir))
    except OSError as e:
        row("data dir", False, f"{cfg.data_dir}: {e}")

    try:
        ff, _ = find_ffmpeg(cfg.media.ffmpeg)
        row("ffmpeg", True, ff)
    except FFmpegMissing as e:
        row("ffmpeg", False, str(e))

    if cfg.obs.manage_recording:
        try:
            obs = OBS(cfg.obs)
            row("OBS websocket", True, f"{obs.version()}; recordings -> {obs.record_directory()}")
            obs.close()
        except OBSUnavailable as e:
            row("OBS websocket", False, str(e))
        except Exception as e:
            row("OBS websocket", False, f"{type(e).__name__}: {e}")
    else:
        row("OBS websocket", None, "manage_recording = false (pass --video to analyze)")

    model = model_for(cfg.coach)
    key_var = {"openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}.get(cfg.coach.provider)
    label = f"AI ({cfg.coach.provider})"
    if key_var is None:
        row(label, False, f"unknown [coach] provider {cfg.coach.provider!r}; use 'openai' or 'anthropic'")
    elif os.environ.get(key_var):
        try:
            if cfg.coach.provider == "openai":
                import openai

                m = openai.OpenAI().models.retrieve(model)
            else:
                import anthropic

                m = anthropic.Anthropic().models.retrieve(model)
            row(label, True, f"{m.id} reachable")
        except Exception as e:
            row(label, False, f"{model}: {type(e).__name__}: {e}")
    else:
        row(label, None, f"{key_var} not set (needed for coaching; `analyze --no-coach` / `--dry-run` work without)")

    lf = read_lockfile()
    if not lf:
        row("Riot lockfile", False, "not found - start the Riot Client / VALORANT, then rerun")
        console.print(t)
        return False
    row("Riot lockfile", True, f"found (port {lf.port})")

    local = LocalClient(lf)
    in_game = False
    try:
        tokens = local.tokens()
        row("Riot tokens", True, f"puuid {tokens.puuid[:8]}...")
        p = local.my_presence(tokens.puuid)
        if p is None:
            row("Presence", False, "no VALORANT presence found - is VALORANT open (not just the Riot Client)?")
        else:
            in_game = p.in_game
            keys = ", ".join(sorted(p.raw.keys()))
            good = p.session_loop_state is not None
            row("Presence", good,
                f"state={p.session_loop_state} queue={p.queue_id} score={p.score}"
                + ("" if good else f"; couldn't find sessionLoopState. Top-level keys: {keys}"))
        sessions = local.sessions()
    except httpx.ConnectError:
        row("Riot tokens", False, "lockfile is stale (Riot Client not running). Start VALORANT, then rerun doctor")
        console.print(t)
        local.close()
        return False
    except Exception as e:
        row("Riot tokens", False, f"{type(e).__name__}: {e}")
        console.print(t)
        local.close()
        return False

    shard_info = detect_shard(sessions=sessions)
    shard = cfg.riot.shard or (shard_info.shard if shard_info else "")
    version = cfg.riot.client_version or detect_client_version(sessions=sessions)
    row("Shard", bool(shard), shard or "not detected - set [riot] shard (na/eu/ap/kr)")
    row("Client version", bool(version), version or "not detected - set [riot] client_version")

    if in_game:
        row("Match history", None, "skipped: you're in a match (ValCoach only calls Riot's servers after matches)")
    elif shard and version:
        remote = RemoteClient(shard, version, local.tokens)
        try:
            hist = remote.match_history(tokens.puuid, 0, 1)
            row("Match history", True, f"latest match {hist[0]['MatchID']}" if hist else "no matches yet")
        except Exception as e:
            row("Match history", False, f"{type(e).__name__}: {e}")
        remote.close()
    local.close()
    console.print(t)
    return ok_all

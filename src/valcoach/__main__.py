"""ValCoach CLI.

  python -m valcoach doctor                 check setup
  python -m valcoach run                    watch for matches, record, analyze after each
  python -m valcoach analyze [MATCH_ID]     analyze a match (default: latest)
  python -m valcoach report [MATCH_ID]      re-render the HTML report
  python -m valcoach import-benchmarks F..  load pro economy CSVs
  python -m valcoach replay PATH            HUD readers + events on a saved recording (offline)
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from rich.console import Console

from .config import load_config


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="valcoach", description="Local Valorant bad-round recorder + AI coach")
    ap.add_argument("--config", type=Path, help="path to config.toml")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("doctor", help="check OBS, ffmpeg, Riot Client, AI API key")
    sub.add_parser("run", help="watch for matches and record/analyze automatically")

    pg = sub.add_parser("postgame", help="(internal) run by the watcher after a match")
    pg.add_argument("session_dir", type=Path)

    an = sub.add_parser("analyze", help="analyze a finished match")
    an.add_argument("match_id", nargs="?", default="latest")
    an.add_argument("--video", type=Path, help="use this recording instead of the watcher's")
    an.add_argument("--video-start-ms", type=int, help="epoch ms of the video's first frame (default: from filename)")
    an.add_argument("--offset-ms", type=int, help="override the video alignment offset")
    an.add_argument("--dry-run", action="store_true", help="build the packet and count tokens; don't call the AI")
    an.add_argument("--no-coach", action="store_true", help="clips + report without AI coaching")
    an.add_argument("--open", action="store_true", help="open the report when done")

    rp = sub.add_parser("report", help="re-render a match's HTML report")
    rp.add_argument("match_id", nargs="?", default="latest")
    rp.add_argument("--open", action="store_true")

    ib = sub.add_parser("import-benchmarks", help="import pro economy CSVs (VCT/Kaggle/vlr.gg)")
    ib.add_argument("files", nargs="+", type=Path)
    ib.add_argument("--min-rounds", type=int, default=30)

    rpl = sub.add_parser("replay", help="read the HUD and build events from a saved recording (offline)")
    rpl.add_argument("path", type=Path, help="record_matches session folder, HUD archive folder, or a video")
    rpl.add_argument("--out", type=Path, help="output folder (default: the replays folder under %%LOCALAPPDATA%%/ValCoach)")
    rpl.add_argument("--no-minimap", action="store_true", help="skip minimap tracking")
    rpl.add_argument("--full-minimap", action="store_true", help="track every alive frame, not just the windows")

    args = ap.parse_args(argv)
    if args.cmd == "replay":
        import json

        from .core import paths
        from .events.replay import replay

        out = args.out or paths.replays_dir() / (args.path.stem if args.path.is_file() else args.path.name)
        print(json.dumps(replay(args.path, out, minimap=not args.no_minimap, full_minimap=args.full_minimap), indent=1))
        return 0
    cfg = load_config(args.config)
    con = Console()

    if args.cmd == "doctor":
        from .doctor import run_doctor

        return 0 if run_doctor(cfg, con) else 1

    if args.cmd == "run":
        from .watcher import Watcher

        Watcher(cfg, con).run()
        return 0

    if args.cmd == "postgame":
        from .pipeline import Pipeline

        Pipeline(cfg, con).postgame(args.session_dir)
        return 0

    if args.cmd == "analyze":
        from .pipeline import Pipeline, PipelineError
        from .sources import SourceUnavailable

        try:
            html = Pipeline(cfg, con).analyze(
                args.match_id, video=args.video, video_start_ms=args.video_start_ms,
                offset_ms=args.offset_ms, dry_run=args.dry_run, no_coach=args.no_coach,
            )
        except (PipelineError, SourceUnavailable) as e:
            con.print(f"[red]{e}[/]")
            return 1
        if args.open:
            os.startfile(html)  # noqa: S606 - local file we just wrote
        return 0

    if args.cmd == "report":
        from .report.html import render_report
        from .storage import Store

        match_id = args.match_id
        if match_id == "latest":
            store = Store(cfg.db_path)
            match_id = store.latest_match_id()
            store.close()
            if not match_id:
                con.print("[red]No analyzed matches yet.[/]")
                return 1
        html = render_report(cfg.match_dir(match_id))
        con.print(f"Report: {html}")
        if args.open:
            os.startfile(html)  # noqa: S606
        return 0

    if args.cmd == "import-benchmarks":
        from .reference.benchmarks import import_benchmarks, save_benchmarks

        data = import_benchmarks(args.files, args.min_rounds)
        save_benchmarks(data, cfg.benchmarks_path)
        con.print(f"Saved {cfg.benchmarks_path}")
        for t, v in data["buy_type_win_rate"].items():
            con.print(f"  {t}: {v['rate']:.0%} win rate over {v['played']:,} rounds")
        if data["matchups"]:
            con.print(f"  + {len(data['matchups'])} buy-type matchups")
        return 0

    return 2


if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()   # post-match worker processes in the frozen --onefile exe (Phase 8)
    sys.exit(main())

"""Post-game pipeline: match data -> bad rounds -> clips/frames -> packet -> coach -> report."""

from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path

import httpx
from rich.console import Console

from .analysis.scoring import highlights, select_bad_rounds
from .analysis.timeline import MatchView, ScoreEvent, Segment, choose_offset, fmt_ms, to_video_time
from .coach.calllog import ApiCallLog
from .coach.client import CoachClient, CoachError, estimate_cost
from .coach.packet import FrameRef, RoundMedia, build_packet
from .config import Config
from .media.clips import cut_clip, extract_frame, find_ffmpeg, probe_duration
from .reference.benchmarks import load_benchmarks
from .report.html import render_report
from .riot.assets import Assets
from .riot.models import MatchDetails
from .sessions import Session, sessions_for_match
from .sources import RiotClientSource
from .storage import Store

OBS_NAME_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})[ _](\d{2})-(\d{2})-(\d{2})")


class PipelineError(RuntimeError):
    pass


def video_start_from_file(path: Path) -> int:
    """OBS names files '2026-11-28 22-41-03.mkv' (local time); else use file creation time."""
    m = OBS_NAME_RE.search(path.stem)
    if m:
        return int(datetime(*map(int, m.groups())).timestamp() * 1000)
    return int(path.stat().st_ctime * 1000)


class Pipeline:
    def __init__(self, cfg: Config, console: Console | None = None):
        self.cfg = cfg
        self.console = console or Console()
        self._source: RiotClientSource | None = None

    @property
    def source(self) -> RiotClientSource:
        if self._source is None:
            self._source = RiotClientSource(self.cfg)
        return self._source

    def resolve_match_id(self, match_id: str | None) -> str:
        if match_id and match_id != "latest":
            return match_id
        hist = self.source.recent_matches(10)
        queues = {q.lower() for q in self.cfg.watcher.queues}
        for h in hist:  # skip Deathmatch/TDM etc., which have no rounds to coach
            if (h.get("QueueID") or "").lower() in queues:
                return h["MatchID"]
        raise PipelineError(f"No round-based match ({', '.join(sorted(queues))}) in your last {len(hist)} games.")

    def fetch(self, match_id: str) -> tuple[dict, str]:
        """Returns (raw match details, your puuid); cached in the match folder."""
        mdir = self.cfg.match_dir(match_id)
        raw_p, meta_p = mdir / "match.json", mdir / "meta.json"
        if raw_p.exists() and meta_p.exists():
            return json.loads(raw_p.read_text(encoding="utf-8")), json.loads(meta_p.read_text(encoding="utf-8"))["puuid"]
        raw = self.source.match_details(match_id)
        mdir.mkdir(parents=True, exist_ok=True)
        raw_p.write_text(json.dumps(raw), encoding="utf-8")
        meta_p.write_text(json.dumps({"puuid": self.source.my_puuid()}), encoding="utf-8")
        return raw, self.source.my_puuid()

    # ------------------------------------------------------------------------------
    def analyze(
        self,
        match_id: str | None = None,
        video: Path | None = None,
        video_start_ms: int | None = None,
        offset_ms: int | None = None,
        dry_run: bool = False,
        no_coach: bool = False,
    ) -> Path:
        cfg, con = self.cfg, self.console
        match_id = self.resolve_match_id(match_id)
        raw, puuid = self.fetch(match_id)
        details = MatchDetails.model_validate(raw)
        if not details.match_info.is_completed:
            raise PipelineError("Match isn't completed yet.")
        if not details.round_results:
            raise PipelineError("This match has no rounds (deathmatch?). Nothing to coach.")

        mdir = cfg.match_dir(match_id)
        mv = MatchView(details, puuid, Assets.load(cfg.cache_dir), cfg.economy)
        selected, all_flags = select_bad_rounds(mv, cfg.scoring)
        highs = highlights(mv)
        a, b = mv.score
        con.print(f"[bold]{mv.map.name}[/] {mv.result} {a}-{b} as {mv.agent(mv.me)} - {len(selected)} round(s) flagged")
        for f in selected:
            con.print(f"  R{f.round_num + 1} (score {f.score:.1f}): " + "; ".join(f.reasons))

        media, managed = self._media(mv, selected, mdir, video, video_start_ms, offset_ms)
        packet = build_packet(mv, selected, all_flags, highs, media)
        (mdir / "packet.json").write_text(json.dumps(packet, indent=2, ensure_ascii=False), encoding="utf-8")
        (mdir / "media.json").write_text(json.dumps(_media_json(media, mdir), indent=2), encoding="utf-8")
        self._store(mv, match_id, all_flags, {f.round_num for f in selected})

        benchmarks = load_benchmarks(cfg.benchmarks_path)
        coach = CoachClient(cfg.coach, ApiCallLog(cfg.db_path, cfg.data_dir / "logs" / "api_calls.jsonl"))
        if dry_run:
            n, how = coach.count_input_tokens(packet, media, benchmarks)
            cost = estimate_cost(n, coach.model)
            cost_s = f", ~${cost:.2f} with ~8k output tokens, no caching" if cost is not None else ""
            con.print(f"Dry run: {n:,} input tokens ({how}){cost_s}. Packet: {mdir / 'packet.json'}")
        elif not no_coach and selected:
            try:
                con.print(f"Coaching with {coach.model} ({coach.provider_name})...")
                res = coach.report(packet, media, benchmarks, match_id=match_id)
            except CoachError as e:
                con.print(f"[red]Coaching failed:[/] {e}")
            else:
                (mdir / "report.json").write_text(res.report.model_dump_json(indent=2), encoding="utf-8")
                store = Store(cfg.db_path)
                store.save_report(match_id, res.model, res.input_tokens, res.output_tokens, mdir / "report.json")
                store.close()
                u = res.usage
                cost_s = f", ~${res.cost_usd:.3f}" if res.cost_usd is not None else ""
                con.print(f"Report done: {res.input_tokens:,} in ({u.cache_read_tokens:,} cached) / "
                          f"{res.output_tokens:,} out tokens{cost_s}")

        html = render_report(mdir)
        clips_ok = selected and all(media.get(f.round_num) and media[f.round_num].clip for f in selected)
        if clips_ok and not cfg.media.keep_full_recording:
            for p in managed:
                p.unlink(missing_ok=True)
                con.print(f"Deleted full recording {p.name}")
        con.print(f"Report: {html}")
        return html

    # ------------------------------------------------------------------------------
    def _recordings(
        self, mv: MatchView, video: Path | None, video_start_ms: int | None
    ) -> tuple[list[Segment], list[ScoreEvent], list[Path], int | None]:
        """Video segments, the watcher's score log, recordings safe to delete, and
        when the watcher saw the match start (None if no watcher session matches).

        The score log and start time are used for alignment even with --video, e.g.
        when the watcher ran with manage_recording = false."""
        info = mv.details.match_info
        sessions = sessions_for_match(self.cfg.sessions_dir, info.game_start_millis, info.game_length_millis)
        events = [e for s in sessions for e in s.score_events()]
        ingame_start = min((s.started_epoch_ms for s in sessions), default=None)
        if video:
            if not video.exists():
                raise PipelineError(f"Video not found: {video}")
            start = video_start_ms if video_start_ms is not None else video_start_from_file(video)
            return [Segment(video, start)], events, [], ingame_start
        segments, managed = [], []
        for s in sessions:
            for seg, is_managed in s.video_segments():
                segments.append(seg)
                if is_managed:
                    managed.append(seg.path)
        return segments, events, managed, ingame_start

    def _media(
        self,
        mv: MatchView,
        selected,
        mdir: Path,
        video: Path | None,
        video_start_ms: int | None,
        offset_ms: int | None,
    ) -> tuple[dict[int, RoundMedia], list[Path]]:
        cfg, con = self.cfg, self.console
        segments, events, managed, ingame_start = self._recordings(mv, video, video_start_ms)
        if not segments:
            con.print("[yellow]No recording found for this match; coaching from match data only.[/]")
            return {}, []
        ffmpeg, ffprobe = find_ffmpeg(cfg.media.ffmpeg)
        for seg in segments:
            seg.duration_s = probe_duration(ffprobe, seg.path)

        if offset_ms is None:
            offset_ms, how = choose_offset(mv, events, ingame_start, int(cfg.watcher.poll_seconds * 1000))
            con.print(f"Alignment: {how}")
        else:
            con.print(f"Alignment: offset {offset_ms / 1000:.1f}s (from --offset-ms)")
        offset_ms += cfg.media.extra_offset_ms

        media: dict[int, RoundMedia] = {}
        mc = cfg.media
        for f in selected:
            if f.focus_game_ms is None:
                continue
            hit = to_video_time(f.focus_game_ms, mv.game_start_ms, offset_ms, segments)
            if hit is None:
                con.print(f"  R{f.round_num + 1}: {fmt_ms(f.focus_game_ms)} game time isn't inside any recording")
                continue
            seg, t = hit
            n = f.round_num + 1
            rm = RoundMedia()
            clip = mdir / "clips" / f"round_{n:02d}.mp4"
            if cut_clip(ffmpeg, seg.path, t - mc.clip_pre_seconds, mc.clip_pre_seconds + mc.clip_post_seconds, clip):
                rm.clip = clip
            for o in mc.keyframe_offsets:
                fp = mdir / "frames" / f"round_{n:02d}_{o:+.1f}s.jpg"
                if extract_frame(ffmpeg, seg.path, t + o, fp, mc.frame_width, mc.jpeg_quality):
                    rm.frames.append(FrameRef(fp, o))
            media[f.round_num] = rm
        return media, managed

    def _store(self, mv: MatchView, match_id: str, flags, selected_nums: set[int]) -> None:
        store = Store(self.cfg.db_path)
        a, b = mv.score
        store.save_match(match_id, mv.game_start_ms, mv.map.name, mv.queue, mv.agent(mv.me), mv.result, f"{a}-{b}")
        flag_by = {f.round_num: f for f in flags}
        rows = []
        for r in mv.rounds:
            f = flag_by[r.num]
            rows.append(
                {
                    "round_num": r.num, "side": r.my_side, "won": int(r.won), "kills": len(r.my_kills),
                    "damage": r.my_damage, "died": int(r.my_death is not None),
                    "first_death": int("first_death" in f.codes),
                    "traded": None if f.traded is None else int(f.traded),
                    "my_buy": r.my_buy, "team_buy": r.team_buy, "enemy_buy": r.enemy_buy,
                    "bad_score": f.score, "flagged": int(r.num in selected_nums), "reasons": f.reasons,
                }
            )
        store.save_rounds(match_id, rows)
        store.close()

    # ------------------------------------------------------------------------------
    def postgame(self, session_dir: Path) -> Path | None:
        """Run by the watcher (as a low-priority subprocess) after a match ends."""
        cfg, con = self.cfg, self.console
        session = Session.load(session_dir)
        time.sleep(cfg.watcher.postgame_delay_seconds)
        deadline = time.time() + cfg.watcher.postgame_timeout_seconds
        ended = session.ended_epoch_ms or int(time.time() * 1000)
        while time.time() < deadline:
            try:
                for h in self.source.recent_matches(3):
                    start = h.get("GameStartTime", 0)
                    if not (session.started_epoch_ms - 15 * 60_000 <= start <= ended):
                        continue
                    mdir = cfg.match_dir(h["MatchID"])
                    marker = mdir / ".analyzing"
                    if (mdir / "report.json").exists() or marker.exists():
                        con.print("Already analyzed / in progress; skipping.")
                        return None
                    mdir.mkdir(parents=True, exist_ok=True)
                    marker.touch()
                    try:
                        return self.analyze(h["MatchID"])
                    finally:
                        marker.unlink(missing_ok=True)
            except (httpx.HTTPError, PipelineError) as e:
                con.print(f"Match data not ready yet ({e}); retrying...")
            time.sleep(30)
        con.print("[red]Gave up waiting for match data.[/] Run `python -m valcoach analyze latest` later.")
        return None


def _media_json(media: dict[int, RoundMedia], mdir: Path) -> dict:
    def rel(p: Path) -> str:
        return p.relative_to(mdir).as_posix()

    return {
        str(n): {
            "clip": rel(rm.clip) if rm.clip else None,
            "frames": [{"path": rel(f.path), "offset_s": f.offset_s} for f in rm.frames],
        }
        for n, rm in media.items()
    }

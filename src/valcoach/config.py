"""Configuration: defaults overridden by config.toml (or the file in $VALCOACH_CONFIG)."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

from pydantic import BaseModel, Field

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class OBSConfig(BaseModel):
    host: str = "localhost"
    port: int = 4455
    password: str = ""
    # If false, ValCoach never starts/stops OBS; pass --video to `analyze` instead.
    manage_recording: bool = True


class WatcherConfig(BaseModel):
    poll_seconds: float = 2.0
    offline_poll_seconds: float = 10.0
    # Seconds to wait after a match ends before asking Riot for match details.
    postgame_delay_seconds: float = 20.0
    postgame_timeout_seconds: float = 600.0
    # Queue IDs to record. Deathmatch/TDM/etc. have no rounds worth coaching.
    queues: list[str] = Field(
        default_factory=lambda: ["competitive", "unrated", "swiftplay", "premier", "spikerush"]
    )
    record_custom_games: bool = False
    auto_analyze: bool = True


class EconomyConfig(BaseModel):
    # Per-player loadout value thresholds (credits) -> eco / half / light / full.
    player_eco_max: int = 1499
    player_half_max: int = 2899
    player_light_max: int = 3899
    # Team loadout thresholds, matching vlr.gg / VCT dataset buy types.
    team_eco_max: int = 4999
    team_semi_eco_max: int = 9999
    team_semi_buy_max: int = 19999


class ScoringConfig(BaseModel):
    max_flagged_rounds: int = 4
    min_score: float = 2.0
    trade_window_ms: int = 3000
    early_death_ms: int = 20000
    low_damage: int = 20
    expensive_loadout: int = 3900
    lost_advantage_margin: int = 2
    won_round_multiplier: float = 0.5
    weights: dict[str, float] = Field(
        default_factory=lambda: {
            "first_death": 2.0,
            "untraded_death": 1.5,
            "low_damage_death": 1.0,
            "early_death": 1.0,
            "expensive_death": 1.0,
            "lost_advantage": 1.5,
            "bought_alone": 1.0,
            "saved_while_team_bought": 1.0,
        }
    )


class MediaConfig(BaseModel):
    ffmpeg: str = ""  # empty = auto-detect
    clip_pre_seconds: float = 20.0
    clip_post_seconds: float = 4.0
    keyframe_offsets: list[float] = Field(default_factory=lambda: [-8.0, -4.0, -2.0, -1.0, 0.0])
    frame_width: int = 1280
    jpeg_quality: int = 3  # ffmpeg -q:v, 2 (best) .. 31 (worst)
    # Deletes the full OBS recording once clips are cut. Keep it until you've
    # confirmed clips line up with your deaths.
    keep_full_recording: bool = True
    # Manual nudge if clips are consistently early/late (ms, + = later in video).
    extra_offset_ms: int = 0


class CoachConfig(BaseModel):
    provider: str = "openai"  # "openai" (OPENAI_API_KEY) or "anthropic" (ANTHROPIC_API_KEY)
    model: str = ""  # empty = provider default: gpt-6.2-sol / claude-opus-5-5
    effort: str = "high"  # reasoning effort; empty = model default
    max_tokens: int = 32000
    use_fallbacks: bool = True  # anthropic only: server-side refusal fallback
    send_frames: bool = True
    # "inline": keyframes go in the first request (v0.1). "tool": text first, the model fetches frames via get_frames.
    frames_mode: str = "inline"
    max_tool_frames: int = 12  # frames the model may fetch per match in "tool" mode
    # "short": OpenAI 30m / Anthropic 5m for the match context; "long": 12h / 1h (costs more to write).
    cache_ttl: str = "short"


class RecorderConfig(BaseModel):
    """Overrides for the screen recorder; every key left out uses recorder.settings.DEFAULT."""

    backend: str | None = None        # dda (Desktop Duplication) | wgc (Windows Graphics Capture)
    monitor: int | None = None
    fps: int | None = None
    height: int | None = None         # 0 = native; 1080 = downscale on the GPU (wgc)
    cq: int | None = None             # higher = smaller files, lower quality
    encoder: str | None = None        # auto | h264_nvenc | h264_amf | h264_qsv | libx264
    buffer_seconds: float | None = None

    def to_settings(self):
        from .recorder.settings import DEFAULT

        kw = {k: v for k, v in self.model_dump().items() if v is not None}
        if kw.get("backend") == "dda":
            kw["hud_capture"] = "full"  # Desktop Duplication can't crop inside the capture
        return DEFAULT.with_(**kw)


class RiotConfig(BaseModel):
    # Leave empty to auto-detect from ShooterGame.log.
    shard: str = ""
    region: str = ""
    client_version: str = ""


class Config(BaseModel):
    data_dir: Path = PROJECT_ROOT / "data"
    obs: OBSConfig = Field(default_factory=OBSConfig)
    watcher: WatcherConfig = Field(default_factory=WatcherConfig)
    economy: EconomyConfig = Field(default_factory=EconomyConfig)
    scoring: ScoringConfig = Field(default_factory=ScoringConfig)
    media: MediaConfig = Field(default_factory=MediaConfig)
    coach: CoachConfig = Field(default_factory=CoachConfig)
    riot: RiotConfig = Field(default_factory=RiotConfig)
    recorder: RecorderConfig = Field(default_factory=RecorderConfig)

    @property
    def matches_dir(self) -> Path:
        return self.data_dir / "matches"

    @property
    def sessions_dir(self) -> Path:
        return self.data_dir / "sessions"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "valcoach.db"

    @property
    def benchmarks_path(self) -> Path:
        return self.data_dir / "benchmarks.json"

    def match_dir(self, match_id: str) -> Path:
        return self.matches_dir / match_id


def load_config(path: Path | None = None) -> Config:
    if path is None:
        env = os.environ.get("VALCOACH_CONFIG")
        path = Path(env) if env else PROJECT_ROOT / "config.toml"
    data: dict = {}
    if path.exists():
        with path.open("rb") as f:
            data = tomllib.load(f)
    cfg = Config.model_validate(data)
    if not cfg.data_dir.is_absolute():
        cfg.data_dir = (PROJECT_ROOT / cfg.data_dir).resolve()
    return cfg

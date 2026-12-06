"""Recorder settings, HUD crop regions and the named presets the in-game A/B compares.

Capture backends:
- `dda`: Desktop Duplication (`ddagrab`). Records at native resolution: this ffmpeg build has
  no working GPU scaler for its frames (`scale_d3d11` fails to create its output texture).
- `wgc`: Windows Graphics Capture (`gfxcapture`) of a monitor (never a window, so nothing ever
  touches the game process). It can downscale inside the capture, on the GPU. When it
  downscales, a second native-resolution WGC capture at the HUD rate feeds the HUD tap.
- `synthetic`: an ffmpeg test pattern, paced to real time. Used by the tests (no screen, no GPU).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

# HUD crop boxes as fractions of a 16:9 screen: x0, y0, x1, y1. Starting guesses only:
# automatic layout detection (Phase 3) refines them. The same boxes as tools/record_matches.py.
HUD_REGIONS: dict[str, tuple[float, float, float, float]] = {
    "top": (390 / 1920, 0.0, 1530 / 1920, 110 / 1080),        # timer, scores, portraits
    "killfeed": (1380 / 1920, 80 / 1080, 1.0, 700 / 1080),    # kill feed, death recap, combat report
    "minimap": (0.0, 0.0, 480 / 1920, 720 / 1080),            # minimap, region name, buy-menu team panel
    "bottom": (0.0, 940 / 1080, 1.0, 1.0),                    # chat, health, abilities, credits
}
LIVE_TAP_REGIONS = ("top", "killfeed")  # what the live readers need (kills, deaths, rounds)


@dataclass(frozen=True)
class RecorderSettings:
    backend: str = "dda"            # dda | wgc | synthetic
    monitor: int = 0                # DDA output index / WGC monitor index
    fps: int = 60
    height: int = 0                 # 0 = native; e.g. 1080 = downscale before encoding (wgc only)
    cq: int = 23                    # constant-quality level (NVENC CQ; mapped for AMF/QSV/x264)
    encoder: str = "auto"           # auto = probe h264_nvenc > h264_amf > h264_qsv > libx264
    segment_seconds: float = 2.0
    buffer_seconds: float = 240.0   # the ring: ~4 minutes
    hud_fps: int = 4
    hud_tap: bool = True            # native-resolution crops to the live readers, over a pipe
    tap_regions: tuple[str, ...] = LIVE_TAP_REGIONS
    hud_archive: bool = True        # native crops saved near-lossless for post-match readers
    archive_regions: tuple[str, ...] = tuple(HUD_REGIONS)
    archive_segment_seconds: float = 60.0
    archive_keep_seconds: float = 3 * 3600.0
    encode: bool = True             # False = capture only (the A/B uses it to isolate capture cost)
    synthetic_size: tuple[int, int] = (256, 144)
    synthetic_pattern: str = "testsrc2"   # testsrc2 | coords (pixel = (x, y) for crop checks)
    regions: dict[str, tuple[float, float, float, float]] = field(default_factory=lambda: dict(HUD_REGIONS))

    def __post_init__(self) -> None:
        if self.backend not in ("dda", "wgc", "synthetic"):
            raise ValueError(f"unknown capture backend: {self.backend}")
        if self.fps <= 0 or self.hud_fps <= 0 or self.fps < self.hud_fps:
            raise ValueError("fps must be positive and at least the HUD rate")
        if self.segment_seconds <= 0 or self.buffer_seconds < 2 * self.segment_seconds:
            raise ValueError("the ring must hold at least two segments")
        for name in (*self.tap_regions, *self.archive_regions):
            if name not in self.regions:
                raise ValueError(f"unknown HUD region: {name}")

    def with_(self, **kw) -> RecorderSettings:
        return replace(self, **kw)

    @property
    def gop(self) -> int:
        """Frames between keyframes: one per second, so clips can start on any second."""
        return max(1, round(self.fps))


# Named configurations for tools/recorder_ab.py. Each isolates one candidate cause of the S1
# FPS loss (capture API, capture alone, HUD tap, resolution, frame rate, quality).
PRESETS: dict[str, RecorderSettings] = {
    "dda-capture-only": RecorderSettings(backend="dda", encode=False, hud_tap=False, hud_archive=False),
    "wgc-capture-only": RecorderSettings(backend="wgc", encode=False, hud_tap=False, hud_archive=False),
    "dda-1440p60-cq23-nohud": RecorderSettings(backend="dda", hud_tap=False, hud_archive=False),
    "dda-1440p60-cq23": RecorderSettings(backend="dda"),
    "dda-1440p30-cq28": RecorderSettings(backend="dda", fps=30, cq=28),
    "wgc-1440p60-cq23": RecorderSettings(backend="wgc"),
    "wgc-1080p60-cq23": RecorderSettings(backend="wgc", height=1080),
    "wgc-1080p30-cq28": RecorderSettings(backend="wgc", height=1080, fps=30, cq=28),
    "wgc-1080p30-cq28-nohud": RecorderSettings(backend="wgc", height=1080, fps=30, cq=28,
                                               hud_tap=False, hud_archive=False),
}
# Picked by the in-game A/B (MIGRATION.md, Phase 2 results, 2026-12-06): WGC downscaling to 1080p inside the
# capture, 30 fps, CQ 28. Uncapped -4.3% median FPS (DDA at 1440p60: -15.5%), median unchanged at a 144 cap,
# present mode unchanged, 12.5 MB/min video + 30 MB/min HUD archive. 60 fps measured the same but writes
# twice the video.
DEFAULT = PRESETS["wgc-1080p30-cq28"]

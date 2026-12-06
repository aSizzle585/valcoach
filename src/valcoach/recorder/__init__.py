"""Screen recorder: one ffmpeg capture -> a ~4 minute ring of short segments + native HUD crops.

See docs/ARCHITECTURE.md §5.1. Screen capture only (R1); runs below normal priority (R3).
"""

from .export import export_window
from .ring import Protection, Ring, Segment, read_manifest
from .settings import DEFAULT, HUD_REGIONS, PRESETS, RecorderSettings
from .supervisor import Recorder
from .tap import HudFrame

__all__ = ["DEFAULT", "HUD_REGIONS", "PRESETS", "HudFrame", "Protection", "Recorder", "RecorderSettings",
           "Ring", "Segment", "export_window", "read_manifest"]

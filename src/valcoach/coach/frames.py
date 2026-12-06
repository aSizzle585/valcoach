"""The `get_frames` tool: the model asks for specific frames instead of receiving them all up front."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from .packet import RoundMedia
from .types import ToolSpec

GET_FRAMES = ToolSpec(
    name="get_frames",
    description=(
        "Look at the student's screen at specific moments. clip_id is a flagged round's id from the packet "
        "(for example 'round_03'). t_s lists seconds relative to the student's death in that round "
        "(0 = the death, negative = before it). You get the nearest available frame for each. "
        "Ask only for the moments you need; the number of frames per match is limited."
    ),
    parameters={
        "type": "object",
        "properties": {
            "clip_id": {"type": "string"},
            "t_s": {"type": "array", "items": {"type": "number"}},
        },
        "required": ["clip_id", "t_s"],
        "additionalProperties": False,
    },
)


class FrameSource(Protocol):
    def get_frames(self, clip_id: str, t_s: list[float]) -> list[tuple[float, Path]]:
        """(actual offset, jpeg path) per requested time; empty if the clip is unknown."""
        ...


def clip_id(round_number: int) -> str:
    return f"round_{round_number:02d}"


class MediaFrameSource:
    """v0.1 keyframes (fixed offsets around each death), served nearest-first."""

    def __init__(self, media: dict[int, RoundMedia]):
        self.by_clip = {clip_id(i + 1): rm for i, rm in media.items() if rm and rm.frames}

    def get_frames(self, clip: str, t_s: list[float]) -> list[tuple[float, Path]]:
        rm = self.by_clip.get(clip)
        if rm is None:
            return []
        out: list[tuple[float, Path]] = []
        for t in t_s:
            f = min(rm.frames, key=lambda fr: abs(fr.offset_s - t))
            if all(f.path != p for _, p in out):
                out.append((f.offset_s, f.path))
        return out

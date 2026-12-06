"""Encoder choice: probe, then fall back h264_nvenc > h264_amf > h264_qsv > libx264.

Being listed by `ffmpeg -encoders` doesn't mean the hardware is there, so the probe really
encodes a few frames of a tiny test pattern with each one. The supervisor also falls back at
run time if an encoder that passed the probe can't take the captured GPU frames.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

from ..core import ffmpeg as ffm

ORDER = ("h264_nvenc", "h264_amf", "h264_qsv", "libx264")
SOFTWARE = "libx264"
# libx264 is a CPU fallback: it caps the recording at 1080p30 so it can't eat the game's cores.
SOFTWARE_MAX_FPS = 30
SOFTWARE_MAX_HEIGHT = 1080
SOFTWARE_THREADS = 2


def takes_d3d11_frames(encoder: str) -> bool:
    """NVENC and AMF accept captured D3D11 textures directly (no copy to system memory)."""
    return encoder in ("h264_nvenc", "h264_amf")


def video_args(encoder: str, cq: int, gop: int) -> list[str]:
    """Quality/latency arguments for the ring video. `cq` is on the 0-51 H.264 scale."""
    common = ["-g", str(gop), "-bf", "0"]
    if encoder == "h264_nvenc":
        return ["-c:v", encoder, "-preset", "p4", "-rc", "vbr", "-cq", str(cq), "-b:v", "0", *common]
    if encoder == "h264_amf":
        return ["-c:v", encoder, "-usage", "lowlatency", "-quality", "speed", "-rc", "cqp",
                "-qp_i", str(cq), "-qp_p", str(cq), *common]
    if encoder == "h264_qsv":
        return ["-c:v", encoder, "-preset", "veryfast", "-global_quality", str(cq), *common]
    if encoder == SOFTWARE:
        return ["-c:v", encoder, "-preset", "veryfast", "-tune", "zerolatency", "-crf", str(cq),
                "-threads", str(SOFTWARE_THREADS), "-pix_fmt", "yuv420p", *common]
    raise ValueError(f"unsupported encoder: {encoder}")


def archive_args(encoder: str, stream: int, gop: int) -> list[str]:
    """Near-lossless arguments for one HUD-crop stream (4 fps, small, read by post-match readers)."""
    s = f":v:{stream}"
    if encoder == "h264_nvenc":
        q = [f"-preset{s}", "p4", f"-rc{s}", "constqp", f"-qp{s}", "12"]
    elif encoder == "h264_amf":
        q = [f"-rc{s}", "cqp", f"-qp_i{s}", "12", f"-qp_p{s}", "12"]
    elif encoder == "h264_qsv":
        q = [f"-global_quality{s}", "12"]
    elif encoder == SOFTWARE:
        q = [f"-preset{s}", "ultrafast", f"-crf{s}", "10", f"-threads{s}", "1"]
    else:
        raise ValueError(f"unsupported encoder: {encoder}")
    return [f"-c{s}", encoder, *q, f"-g{s}", str(gop), f"-bf{s}", "0"]


Runner = Callable[[list[str]], int]


def _default_runner(args: list[str]) -> int:
    try:
        return ffm.run(args, timeout=20).returncode
    except Exception:  # timeout, missing binary
        return 1


def probe(ffmpeg: Path | str, order: Sequence[str] = ORDER, runner: Runner = _default_runner) -> list[str]:
    """Encoders from `order` that can really encode on this machine, in order."""
    ok = []
    for enc in order:
        args = [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                "-i", "color=c=black:s=256x144:r=30", "-frames:v", "5", "-pix_fmt", "yuv420p",
                "-c:v", enc, "-f", "null", "-"]
        if runner(args) == 0:
            ok.append(enc)
    return ok


def candidates(requested: str, available: Sequence[str]) -> list[str]:
    """The encoders to try, in order. An explicit choice goes first, then the usual fallbacks."""
    if requested and requested != "auto":
        rest = [e for e in available if e != requested]
        return [requested, *rest]
    return list(available)

"""Builds the one ffmpeg command line the recorder runs. Pure: no processes start here.

One process, one capture clock, up to three outputs:
1. the ring video: 2 s MPEG-TS segments with monotonically increasing names, plus a CSV
   segment list that ffmpeg appends to as each segment completes
2. the HUD tap: native-resolution crops at 4 fps, packed into one raw BGR frame, on stdout
3. the HUD archive: the same native crops, near-lossless, one stream per region, in 60 s MKV
   segments, for the post-match readers (minimap tracking, credits, combat report)

The HUD crops come either from one native capture cropped on the CPU (`hud_capture = "full"`)
or from one capture per region cropped inside the capture (`"crop"`); see settings.py.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from ..core import ffmpeg as ffm
from ..core.priority import FFMPEG_GLOBAL_THREAD_ARGS
from . import encoders
from .settings import RecorderSettings
from .tap import Box, TapLayout, crop_boxes, pack

VIDEO_PATTERN = "seg_%09d.ts"
ARCHIVE_PATTERN = "hud_%06d.mkv"


@dataclass(frozen=True)
class Plan:
    argv: list[str]
    encoder: str | None
    fps: int                    # effective frame rate (the libx264 fallback caps it)
    out_size: tuple[int, int]   # recorded video size
    tap: TapLayout | None
    archive_boxes: tuple[Box, ...]
    video_list: Path
    archive_list: Path | None


def _even(n: float) -> int:
    return int(n) // 2 * 2


def _source(s: RecorderSettings, fps: int, size: tuple[int, int] | None = None,
            crop: Box | None = None, screen: tuple[int, int] | None = None) -> str:
    """A capture source filter. `size` asks WGC to scale inside the capture (on the GPU); `crop`
    (with the native `screen` size) asks it to crop inside the capture, so only that box is copied."""
    if s.backend == "dda":
        if crop:
            raise ValueError("in-capture HUD crops need the wgc backend")
        return f"ddagrab=output_idx={s.monitor}:framerate={fps}:draw_mouse=0"
    if s.backend == "wgc":
        src = f"gfxcapture=monitor_idx={s.monitor}:capture_cursor=0:max_framerate={fps}"
        if size:
            src += f":width={size[0]}:height={size[1]}:resize_mode=scale"
        if crop:
            W, H = screen
            src += (f":crop_left={crop.x}:crop_top={crop.y}"
                    f":crop_right={W - crop.x - crop.w}:crop_bottom={H - crop.y - crop.h}")
        return src + f",fps={fps}"  # WGC delivers frames on screen changes: make it constant-rate
    w, h = size or s.synthetic_size
    if s.synthetic_pattern == "coords":
        # Pixel (x, y) of source frame N is R=x, G=y, B=N (all mod 256): crops and timing are checkable.
        pat = f"nullsrc=s={w}x{h}:r={fps},format=gbrp,geq=r='mod(X,256)':g='mod(Y,256)':b='mod(N,256)'"
    else:
        pat = f"testsrc2=s={w}x{h}:r={fps}"
    if crop:  # stands in for WGC's in-capture crop
        pat += f",crop={crop.w}:{crop.h}:{crop.x}:{crop.y}"
    return pat + ",realtime"  # pace the pattern like a live capture


def out_size(s: RecorderSettings, screen: tuple[int, int], encoder: str | None) -> tuple[int, int]:
    w, h = screen
    target = s.height or h
    if encoder == encoders.SOFTWARE:
        target = min(target, encoders.SOFTWARE_MAX_HEIGHT)
    if target >= h:
        return w, h
    return _even(w * target / h), _even(target)


def build(ffmpeg: Path | str, s: RecorderSettings, screen: tuple[int, int], encoder: str | None,
          video_dir: Path, archive_dir: Path | None, video_start: int = 0, archive_start: int = 0,
          list_suffix: str = "") -> Plan:
    """`list_suffix` names this run's segment lists (ffmpeg truncates a list file when it starts)."""
    W, H = screen
    hw = s.backend in ("dda", "wgc")
    if s.encode and encoder is None:
        raise ValueError("an encoder is required when encoding")
    fps = min(s.fps, encoders.SOFTWARE_MAX_FPS) if encoder == encoders.SOFTWARE else s.fps
    osize = out_size(s, screen, encoder if s.encode else None)
    scaled = osize != (W, H)
    if scaled and s.backend == "dda" and encoder != encoders.SOFTWARE:
        raise ValueError("DDA can't downscale on the GPU with this ffmpeg build; use the wgc backend")

    tap_boxes = crop_boxes(s.regions, s.tap_regions, W, H) if s.hud_tap else []
    arc_boxes = crop_boxes(s.regions, s.archive_regions, W, H) if s.hud_archive and archive_dir else []
    layout = pack(tap_boxes) if tap_boxes else None
    need_hud = bool(tap_boxes or arc_boxes)

    chains: list[str] = []
    in_capture = need_hud and s.hud_capture == "crop"
    # WGC can scale inside the capture; the HUD then needs its own native capture(s).
    gpu_scaled = scaled and s.backend == "wgc"
    if need_hud and not gpu_scaled and not in_capture:
        chains.append(f"{_source(s, fps)},split=2[rec0][hud0]")
    else:
        chains.append(f"{_source(s, fps, osize if gpu_scaled else None)}[rec0]")
        if need_hud and not in_capture:
            chains.append(f"{_source(s, s.hud_fps)}[hud0]")

    # Tap frame n is the source frame at exactly n / hud_fps (round=up takes the frame at the
    # slot's end; the default would hand frame n the image from up to half a slot later).
    rate = f"fps={s.hud_fps}:round=up"

    # Video branch.
    if s.encode:
        vf = []
        if hw and not encoders.takes_d3d11_frames(encoder):
            if encoder == "h264_qsv":
                vf.append("hwmap=derive_device=qsv,format=qsv")
            else:  # software encoder: copy the frames to system memory
                vf.append("hwdownload,format=bgra")
        if not hw or encoder == encoders.SOFTWARE:
            if scaled and not gpu_scaled:
                vf.append(f"scale={osize[0]}:{osize[1]}:flags=bilinear")
            vf.append("format=yuv420p")
        chains.append(f"[rec0]{','.join(vf) or 'null'}[rec]")
    else:
        chains.append("[rec0]null[rec]")

    arc_enc = encoder or encoders.SOFTWARE
    dl = "hwdownload,format=bgra," if hw else ""
    if in_capture:
        # One capture per region, cropped on the GPU. Archive crops stay GPU textures when the
        # encoder takes them; only the tap's crops are downloaded.
        arc_gpu = hw and encoders.takes_d3d11_frames(arc_enc)
        tap_of = {b.name: i for i, b in enumerate(tap_boxes)}
        arc_of = {b.name: k for k, b in enumerate(arc_boxes)}
        boxes = {b.name: b for b in (*tap_boxes, *arc_boxes)}
        for j, name in enumerate(boxes):
            # A synthetic pattern runs at the main rate so its frame numbers match the video's.
            src = f"{_source(s, fps if not hw else s.hud_fps, crop=boxes[name], screen=screen)},{rate}"
            ins = []
            if name in tap_of:
                ins.append((f"[c{j}t]", f"{dl}format=bgr24[t{tap_of[name]}]"))
            if name in arc_of:
                ins.append((f"[c{j}a]", f"{'null' if arc_gpu else dl + 'format=yuv420p'}[a{arc_of[name]}]"))
            if len(ins) == 2:
                chains.append(f"{src},split=2{ins[0][0]}{ins[1][0]}")
                chains += [f"{lab}{chain}" for lab, chain in ins]
            else:
                chains.append(f"{src},{ins[0][1]}")
    elif need_hud:
        # One download at the HUD rate, then CPU crops (a crop on GPU frames is ignored).
        n = len(tap_boxes) + len(arc_boxes)
        outs = "".join(f"[h{i}]" for i in range(n))
        dl_ = f",{dl[:-1]}" if hw else ""
        chains.append(f"[hud0]{rate}{dl_},split={n}{outs}" if n > 1 else f"[hud0]{rate}{dl_}[h0]")
        for i, b in enumerate(tap_boxes):
            chains.append(f"[h{i}]crop={b.w}:{b.h}:{b.x}:{b.y},format=bgr24[t{i}]")
        for k, b in enumerate(arc_boxes):
            i = len(tap_boxes) + k
            chains.append(f"[h{i}]crop={b.w}:{b.h}:{b.x}:{b.y},format=yuv420p[a{k}]")
    if len(tap_boxes) > 1:
        ins_ = "".join(f"[t{i}]" for i in range(len(tap_boxes)))
        chains.append(f"{ins_}xstack=inputs={len(tap_boxes)}:layout={layout.xstack_layout()}:fill=black[tap]")
    elif tap_boxes:
        chains.append("[t0]null[tap]")

    argv = [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-nostats", "-y",
            *FFMPEG_GLOBAL_THREAD_ARGS, "-filter_complex", ";".join(chains)]

    video_list = video_dir / f"video{list_suffix}.csv"
    argv += ["-map", "[rec]"]
    if s.encode:
        argv += encoders.video_args(encoder, s.cq, max(1, fps))
        # A keyframe one second after the previous one, whatever timestamp the capture starts at.
        argv += ["-force_key_frames", "expr:if(isnan(prev_forced_t),1,gte(t,prev_forced_t+1))"]
        if encoder == "h264_nvenc":
            argv += ["-forced-idr", "1"]
        argv += ["-f", "segment", "-segment_time", f"{s.segment_seconds:g}", "-segment_format", "mpegts",
                 "-segment_list", str(video_list), "-segment_list_type", "csv",
                 "-segment_start_number", str(video_start), "-reset_timestamps", "0",
                 str(video_dir / VIDEO_PATTERN)]
    else:
        # Capture only (A/B): frames are consumed and discarded, keeping their own timestamps.
        argv += ["-c:v", "wrapped_avframe", "-fps_mode", "passthrough", "-f", "null", "-"]

    if layout is not None:
        argv += ["-map", "[tap]", "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1"]

    archive_list = None
    if arc_boxes:
        archive_list = archive_dir / f"hud{list_suffix}.csv"
        for k, b in enumerate(arc_boxes):
            argv += ["-map", f"[a{k}]", *encoders.archive_args(arc_enc, k, s.hud_fps),
                     f"-metadata:s:v:{k}", f"title={b.name}"]
        argv += ["-f", "segment", "-segment_time", f"{s.archive_segment_seconds:g}",
                 "-segment_format", "matroska", "-segment_list", str(archive_list),
                 "-segment_list_type", "csv", "-segment_start_number", str(archive_start),
                 "-reset_timestamps", "0", str(archive_dir / ARCHIVE_PATTERN)]

    return Plan(argv, encoder if s.encode else None, fps, osize, layout, tuple(arc_boxes),
                video_list, archive_list)


_SIZE_RE = re.compile(r"(\d{3,5})x(\d{3,5})")


def probe_screen(ffmpeg: Path | str, s: RecorderSettings) -> tuple[int, int]:
    """Native size of the captured monitor, from one captured frame."""
    if s.backend == "synthetic":
        return s.synthetic_size
    src = _source(s.with_(height=0), 1)
    r = ffm.run([str(ffmpeg), "-hide_banner", "-filter_complex", src, "-frames:v", "1", "-f", "null", "-"],
                timeout=20)
    tail = r.stderr.split("Stream #0:0", 1)[-1]
    m = _SIZE_RE.search(tail)
    if r.returncode != 0 or not m:
        raise RuntimeError(f"could not read the screen size ({s.backend}): {r.stderr[-400:]}")
    return int(m.group(1)), int(m.group(2))

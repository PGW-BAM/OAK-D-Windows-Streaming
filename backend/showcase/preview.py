"""Small H.264 copies of the recordings.

The rig records MJPEG in MP4, which no browser plays. PyAV brings its own x264, so
nothing has to be installed on the Windows machine.
"""
from __future__ import annotations

import logging
import os
from fractions import Fraction
from pathlib import Path

import av

from .config import PreviewConfig

logger = logging.getLogger(__name__)

_THREADS = 2  # stay small next to the running recording
MILLISECONDS = Fraction(1, 1000)

# Decoding the JPEGs is what costs CPU time, ~30 ms per MB, and a 4K frame has several MB.
# This allows 1080p at 60 fps and 4K at 15 fps; PreviewConfig.max_fps limits further.
_MAX_PIXELS_PER_S = 1920 * 1080 * 60


def make_preview(source: Path, target: Path, cfg: PreviewConfig) -> None:
    """Transcode ``source``. Raises if the file is unfinished or has no usable frame."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.stem + ".part.mp4")
    try:
        with av.open(str(source)) as src, av.open(
            str(tmp), "w", options={"movflags": "+faststart"}
        ) as dst:
            frames = _transcode(src, dst, cfg)
        if frames == 0:
            raise ValueError(f"no usable frame in {source.name}")
        logger.info(
            "Preview of %s: %d frames, %d kB", source.name, frames, tmp.stat().st_size // 1024
        )
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def _transcode(
    src: av.container.InputContainer, dst: av.container.OutputContainer, cfg: PreviewConfig
) -> int:
    in_stream = src.streams.video[0]
    in_stream.codec_context.thread_count = _THREADS
    # Every JPEG stands alone, so surplus frames can be dropped before decoding them.
    # Other formats (an annotated video) need all frames decoded.
    skip_early = in_stream.codec_context.name == "mjpeg"
    fps = min(cfg.max_fps, _MAX_PIXELS_PER_S / (in_stream.width * in_stream.height))
    # Timestamps are rounded to 1 ms and jitter a little: 90 % of the gap is "on time".
    min_gap = 0.9 / fps

    out_stream = None
    first: float | None = None
    last = float("-inf")
    frames = 0
    for packet in src.demux(in_stream):
        if skip_early and packet.pts is not None:
            if float(packet.pts * packet.time_base) - last < min_gap:
                continue
        try:
            decoded = packet.decode()
        except av.error.InvalidDataError:
            continue  # one broken JPEG should not cost the whole clip
        for frame in decoded:
            if frame.time is None or frame.time - last < min_gap:
                continue
            last = frame.time
            if first is None:
                first = frame.time
            if out_stream is None:
                out_stream = add_h264(dst, frame.width, frame.height, fps, cfg)
            picture = frame.reformat(out_stream.width, out_stream.height, format="yuv420p")
            picture.pts = round((frame.time - first) * 1000)
            picture.time_base = MILLISECONDS
            dst.mux(out_stream.encode(picture))
            frames += 1
    if out_stream is not None:
        dst.mux(out_stream.encode())
    return frames


def add_h264(
    dst: av.container.OutputContainer, width: int, height: int, fps: float, cfg: PreviewConfig
) -> av.VideoStream:
    """Stream that every browser plays. Its time base is one millisecond."""
    out_width = min(cfg.width, width) // 2 * 2
    stream = dst.add_stream("libx264", rate=max(1, round(fps)))
    stream.width = out_width
    stream.height = round(height * out_width / width / 2) * 2
    stream.pix_fmt = "yuv420p"
    stream.time_base = MILLISECONDS
    stream.codec_context.time_base = MILLISECONDS
    stream.codec_context.thread_count = _THREADS
    stream.options = {
        "crf": str(cfg.crf),
        "preset": "veryfast",
        "maxrate": "8M",  # noisy pictures must not choke a display on WiFi
        "bufsize": "16M",
    }
    return stream

"""Helpers for H.264 / H.265 recording streams from the OAK-D hardware encoder.

The camera delivers an Annex-B elementary stream (NAL units separated by
``00 00 01`` start codes). The host never decodes it — packets are passed
straight into the MP4 muxer — but it has to know two things per packet:

* is this a keyframe?  A recording may only start on one, and the muxer
  needs the flag for seeking.
* does it carry the parameter sets (VPS/SPS/PPS)?  Encoders are free to send
  them only once at stream start; a recording that begins later would be
  undecodable without them, so the camera worker caches the latest set and
  re-attaches it to the first keyframe of each recording.
"""
from __future__ import annotations

from dataclasses import dataclass

from .config import settings
from .models import RecordCodec

_START_CODE = b"\x00\x00\x01"
_START_CODE_4 = b"\x00\x00\x00\x01"

# Only the head of a packet is scanned: parameter sets and the first slice
# header always sit at the very beginning, and scanning megabytes of 4K slice
# data for start codes on every frame would be wasted work.
_SCAN_LIMIT_NALS = 16

MIN_BITRATE_KBPS = 500
MAX_BITRATE_KBPS = 200_000

# PyAV / FFmpeg codec names for the MP4 muxer.
AV_CODEC_NAMES: dict[RecordCodec, str] = {
    RecordCodec.mjpeg: "mjpeg",
    RecordCodec.h264: "h264",
    RecordCodec.h265: "hevc",
}


@dataclass(frozen=True)
class PacketInfo:
    """What the head of one encoded packet contains."""
    is_keyframe: bool
    has_vcl: bool        # carries picture data (False for header-only packets)
    param_sets: bytes    # VPS/SPS/PPS NAL units incl. start codes, b"" if none


def _nal_kind(codec: RecordCodec, header_byte: int) -> tuple[bool, bool, bool]:
    """Classify a NAL unit: (is_param_set, is_vcl, is_keyframe_slice)."""
    if codec == RecordCodec.h265:
        nal_type = (header_byte >> 1) & 0x3F
        # 32 = VPS, 33 = SPS, 34 = PPS; 0..31 = VCL, of which 16..23 are IRAP.
        return 32 <= nal_type <= 34, nal_type < 32, 16 <= nal_type <= 23
    nal_type = header_byte & 0x1F
    # 7 = SPS, 8 = PPS; 1..5 = VCL, of which 5 is IDR.
    return nal_type in (7, 8), 1 <= nal_type <= 5, nal_type == 5


def inspect_packet(data: bytes, codec: RecordCodec) -> PacketInfo:
    """Inspect the leading NAL units of an Annex-B packet."""
    param_sets: list[bytes] = []
    pos = data.find(_START_CODE)
    for _ in range(_SCAN_LIMIT_NALS):
        if pos < 0 or pos + 3 >= len(data):
            break
        is_param, is_vcl, is_key = _nal_kind(codec, data[pos + 3])
        if is_vcl:
            return PacketInfo(is_key, True, b"".join(param_sets))
        nxt = data.find(_START_CODE, pos + 3)
        if is_param:
            end = len(data) if nxt < 0 else nxt
            # A 4-byte start code's leading zero belongs to the next NAL.
            if nxt > 0 and data[nxt - 1] == 0:
                end = nxt - 1
            param_sets.append(_START_CODE_4 + data[pos + 3:end])
        pos = nxt
    return PacketInfo(False, False, b"".join(param_sets))


_PIXELS: dict[str, int] = {
    "4k": 3840 * 2160,
    "1080p": 1920 * 1080,
    "720p": 1280 * 720,
    "480p": 640 * 480,
}


def preview_format(
    resolution: str, fps: int, codec: RecordCodec,
) -> tuple[str, int]:
    """(resolution preset, fps) of the live MJPEG stream.

    With MJPEG recording the preview *is* the recording stream. With
    H.264/H.265 it is capped to the configured preview size and rate.
    """
    if codec == RecordCodec.mjpeg:
        return resolution, fps
    cap = settings.record_preview_resolution
    if cap not in _PIXELS:
        cap = "720p"
    if _PIXELS[cap] < _PIXELS.get(resolution, _PIXELS["720p"]):
        resolution = cap
    if settings.record_preview_fps > 0:
        fps = min(fps, settings.record_preview_fps)
    return resolution, fps


def default_bitrate_kbps(resolution: str, fps: int) -> int:
    """Configured target bitrate for a resolution, scaled up above 30 fps."""
    table = settings.record_bitrate_kbps
    base = table.get(resolution) or table.get("720p") or 8000
    return clamp_bitrate_kbps(int(base * max(1.0, fps / 30)))


def clamp_bitrate_kbps(kbps: int) -> int:
    return max(MIN_BITRATE_KBPS, min(MAX_BITRATE_KBPS, kbps))

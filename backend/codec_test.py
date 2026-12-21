#!/usr/bin/env python3
"""Codec comparison — record the same scene as MJPEG and H.265/H.264.

Runs one camera through the real app pipeline (CameraWorker + RecordingWorker)
once per configuration, records a short clip each time and reports file size,
effective bitrate, frame rate and frame-timing gaps. A still from the middle
of every clip is saved next to it so the picture quality can be compared by
eye at 100 % zoom.

Stop the dashboard first — a camera can only be opened by one process.

Usage:
    python -m uv run python -m backend.codec_test
    python -m uv run python -m backend.codec_test --resolution 1080p --fps 59
    python -m uv run python -m backend.codec_test --bitrates 20,35,50,80 --seconds 10
    python -m uv run python -m backend.codec_test --codecs mjpeg,h265,h264
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
)
logger = logging.getLogger(__name__)

try:
    import depthai as dai
except ImportError:
    logger.error("depthai not installed — cannot run hardware codec test")
    sys.exit(1)

from backend.camera_manager import RESOLUTION_PRESETS, CameraWorker
from backend.models import RecordCodec, RecordingMode, StreamSettingsRequest
from backend.recording import RecordingWorker
from backend.video_codec import default_bitrate_kbps

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

DEFAULT_SECONDS = 8.0
READY_TIMEOUT_S = 30.0
SETTLE_SECONDS = 3.0  # let auto-exposure/focus converge after each rebuild

# Bitrates (Mbit/s) tried per resolution when --bitrates is not given: the
# configured default plus one step either side.
_BITRATE_STEPS = (0.5, 1.0, 1.6)


# ---------------------------------------------------------------------------
# One test configuration
# ---------------------------------------------------------------------------

@dataclass
class ClipResult:
    label: str
    codec: str
    target_mbps: float | None
    ok: bool
    error: str | None = None
    file: str | None = None
    still: str | None = None
    size_mb: float = 0.0
    duration_s: float = 0.0
    frames: int = 0
    keyframes: int = 0
    fps: float = 0.0
    actual_mbps: float = 0.0
    max_frame_gap_ms: float = 0.0
    mb_per_minute: float = 0.0


def _analyse(path: Path, save_still: bool) -> dict:
    """Read a finished clip back: frame count, timing, and a middle still."""
    import av

    pts_ms: list[float] = []
    keyframes = 0
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        for packet in container.demux(stream):
            if packet.size == 0 or packet.pts is None:
                continue
            pts_ms.append(float(packet.pts * packet.time_base) * 1000)
            keyframes += int(packet.is_keyframe)

        still: Path | None = None
        if save_still and pts_ms:
            container.seek(0)
            target = len(pts_ms) // 2
            for i, frame in enumerate(container.decode(stream)):
                if i == target:
                    import cv2
                    still = path.with_suffix(".png")
                    cv2.imwrite(str(still), frame.to_ndarray(format="bgr24"))
                    break

    pts_ms.sort()
    gaps = [b - a for a, b in zip(pts_ms, pts_ms[1:])]
    duration_s = (pts_ms[-1] - pts_ms[0]) / 1000 if len(pts_ms) > 1 else 0.0
    size = path.stat().st_size
    return {
        "frames": len(pts_ms),
        "keyframes": keyframes,
        "duration_s": round(duration_s, 2),
        "fps": round((len(pts_ms) - 1) / duration_s, 2) if duration_s > 0 else 0.0,
        "max_frame_gap_ms": round(max(gaps), 1) if gaps else 0.0,
        "size_mb": round(size / 1e6, 2),
        "actual_mbps": round(size * 8 / duration_s / 1e6, 2) if duration_s > 0 else 0.0,
        "mb_per_minute": round(size / duration_s * 60 / 1e6, 1) if duration_s > 0 else 0.0,
        "still": str(still) if still else None,
    }


def _run_config(
    worker: CameraWorker,
    codec: RecordCodec,
    bitrate_kbps: int,
    resolution: str,
    fps: int,
    seconds: float,
    out_dir: Path,
    save_still: bool,
) -> ClipResult:
    is_video_codec = codec != RecordCodec.mjpeg
    label = f"{codec.value}_{bitrate_kbps // 1000}mbps" if is_video_codec else "mjpeg"
    result = ClipResult(
        label=label, codec=codec.value,
        target_mbps=bitrate_kbps / 1000 if is_video_codec else None, ok=False,
    )
    logger.info("=== %s: %s @ %d fps ===", label, resolution, fps)

    worker.update_stream_settings(StreamSettingsRequest(
        resolution=resolution, fps=fps,
        record_codec=codec, record_bitrate_kbps=bitrate_kbps,
    ))
    if not worker.wait_for_ready(READY_TIMEOUT_S):
        result.error = f"no frame within {READY_TIMEOUT_S:.0f}s"
        return result
    if worker.record_codec != codec:
        result.error = worker.status.record_codec_error or "codec fell back to MJPEG"
        return result
    time.sleep(SETTLE_SECONDS)

    rec = RecordingWorker(worker.id)
    path = rec.start(
        RecordingMode.video, output_dir=out_dir, filename_prefix=label,
        fps=fps, codec=codec,
    )
    worker.recording_worker = rec
    worker._recording = True
    try:
        time.sleep(seconds)
    finally:
        worker._recording = False
        worker.recording_worker = None
        rec.stop()

    if not path.exists() or path.stat().st_size == 0:
        result.error = "no video data received from the camera"
        return result
    try:
        stats = _analyse(path, save_still)
    except Exception as exc:  # noqa: BLE001
        result.error = f"clip unreadable: {exc}"
        return result

    result.file = str(path)
    for key, value in stats.items():
        setattr(result, key, value)
    result.ok = True
    return result


# ---------------------------------------------------------------------------
# Test run + report
# ---------------------------------------------------------------------------

def run_test(
    device_id: str | None,
    resolution: str,
    fps: int,
    seconds: float,
    codecs: list[RecordCodec],
    bitrates_kbps: list[int],
    out_dir: Path,
    save_stills: bool,
) -> list[ClipResult]:
    infos = dai.Device.getAllAvailableDevices()
    if not infos:
        logger.error("No OAK devices found. Is the dashboard still running?")
        return []
    info = next(
        (i for i in infos if device_id and i.getDeviceId().startswith(device_id)),
        None if device_id else infos[0],
    )
    if info is None:
        logger.error(
            "Camera %r not found. Available: %s",
            device_id, [i.getDeviceId() for i in infos],
        )
        return []

    configs: list[tuple[RecordCodec, int]] = []
    for codec in codecs:
        if codec == RecordCodec.mjpeg:
            configs.append((codec, 0))
        else:
            configs.extend((codec, kbps) for kbps in bitrates_kbps)

    out_dir.mkdir(parents=True, exist_ok=True)
    worker = CameraWorker(info)
    # Start directly in the first configuration to save one pipeline rebuild.
    worker._resolution, worker._stream_fps = resolution, fps
    worker._record_codec, worker._record_bitrate_kbps = configs[0]
    logger.info("Testing camera %s — clips go to %s", worker.id, out_dir)
    worker.start()
    results: list[ClipResult] = []
    try:
        for codec, kbps in configs:
            try:
                results.append(_run_config(
                    worker, codec, kbps, resolution, fps, seconds, out_dir, save_stills,
                ))
            except Exception as exc:  # noqa: BLE001
                logger.exception("Configuration %s failed", codec.value)
                results.append(ClipResult(
                    label=codec.value, codec=codec.value,
                    target_mbps=kbps / 1000 or None, ok=False, error=str(exc),
                ))
            if results[-1].error:
                logger.error("%s: %s", results[-1].label, results[-1].error)
    finally:
        worker.stop()
    return results


def print_summary(results: list[ClipResult], resolution: str, fps: int) -> None:
    print()
    print("=" * 96)
    print(f"  CODEC COMPARISON — {resolution} @ {fps} fps")
    print("=" * 96)
    header = (
        f"{'Config':<16} {'Target':>8} {'Actual':>9} {'MB/min':>9} "
        f"{'vs MJPEG':>9} {'FPS':>7} {'Frames':>7} {'Keyfr.':>7} {'Max gap':>9}"
    )
    print(header)
    print("-" * len(header))
    baseline = next((r for r in results if r.ok and r.codec == "mjpeg"), None)
    for r in results:
        if not r.ok:
            print(f"{r.label:<16} FAILED: {r.error}")
            continue
        target = f"{r.target_mbps:.0f} Mb" if r.target_mbps else "—"
        ratio = (
            f"{baseline.mb_per_minute / r.mb_per_minute:.1f}x"
            if baseline and r.mb_per_minute > 0 and r is not baseline else "—"
        )
        print(
            f"{r.label:<16} {target:>8} {r.actual_mbps:>6.1f} Mb {r.mb_per_minute:>9.0f} "
            f"{ratio:>9} {r.fps:>7.1f} {r.frames:>7d} {r.keyframes:>7d} "
            f"{r.max_frame_gap_ms:>6.0f} ms"
        )
    print()
    print("Legend: Actual  = measured bitrate of the recorded file (Mbit/s)")
    print("        vs MJPEG = how many times smaller than the MJPEG clip")
    print(f"        Max gap = longest pause between two frames (ideal: {1000 / fps:.0f} ms);")
    print("                  large values mean dropped or stalled frames")
    print("Compare the saved .png stills at 100 % zoom to judge picture quality.")
    print()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="OAK-D codec test — compare MJPEG and H.265/H.264 recordings"
    )
    parser.add_argument("--camera", type=str, default=None,
                        help="Device ID (prefix) of the camera (default: first found)")
    parser.add_argument("--resolution", type=str, default="4k",
                        choices=list(RESOLUTION_PRESETS))
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument("--seconds", type=float, default=DEFAULT_SECONDS,
                        help=f"Clip length per configuration (default: {DEFAULT_SECONDS})")
    parser.add_argument("--codecs", type=str, default="mjpeg,h265",
                        help="Comma-separated: mjpeg,h265,h264 (default: mjpeg,h265)")
    parser.add_argument("--bitrates", type=str, default=None,
                        help="Comma-separated H.26x bitrates in Mbit/s "
                             "(default: 0.5x / 1x / 1.6x of the configured bitrate)")
    parser.add_argument("--output", type=str, default=None,
                        help="Output directory (default: recordings/codec_test/<timestamp>)")
    parser.add_argument("--no-stills", action="store_true",
                        help="Don't save a PNG still per clip")
    args = parser.parse_args()

    try:
        codecs = [RecordCodec(c.strip()) for c in args.codecs.split(",") if c.strip()]
    except ValueError as exc:
        parser.error(str(exc))
    if args.bitrates:
        bitrates = [int(float(b) * 1000) for b in args.bitrates.split(",")]
    else:
        base = default_bitrate_kbps(args.resolution, args.fps)
        bitrates = [int(base * step) for step in _BITRATE_STEPS]

    out_dir = Path(args.output) if args.output else (
        Path("recordings") / "codec_test" / datetime.now().strftime("%Y%m%dT%H%M%S")
    )
    results = run_test(
        device_id=args.camera, resolution=args.resolution, fps=args.fps,
        seconds=args.seconds, codecs=codecs, bitrates_kbps=bitrates,
        out_dir=out_dir, save_stills=not args.no_stills,
    )
    if not results:
        logger.error("Test produced no results. Are cameras connected?")
        sys.exit(1)

    print_summary(results, args.resolution, args.fps)
    report = out_dir / "codec_test_results.json"
    report.write_text(json.dumps({
        "timestamp": datetime.now().isoformat(),
        "resolution": args.resolution,
        "fps": args.fps,
        "seconds": args.seconds,
        "results": [asdict(r) for r in results],
    }, indent=2))
    logger.info("Results saved to %s", report)


if __name__ == "__main__":
    main()

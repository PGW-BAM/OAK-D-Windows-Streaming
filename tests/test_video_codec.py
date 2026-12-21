"""H.264/H.265 recording path (no camera hardware).

A software encoder stands in for the OAK-D: it produces the same kind of
Annex-B stream (no B-frames, fixed keyframe interval), which is then pushed
through packet inspection and VideoRecorder exactly like camera packets.
"""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import av
import numpy as np
import pytest

from datetime import timedelta

from backend.bandwidth import check_feasibility, estimate_stream_bps
from backend.camera_manager import CameraWorker
from backend.models import RecordCodec, RecordingMode, StreamSettingsRequest
from backend.recording import RecordingWorker, VideoRecorder
from backend.video_codec import default_bitrate_kbps, inspect_packet, preview_format

WIDTH, HEIGHT, FPS, GOP = 320, 240, 30, 10

_ENCODERS = {
    RecordCodec.h265: ("libx265", "x265-params"),
    RecordCodec.h264: ("libx264", "x264-params"),
}


def _encode(codec: RecordCodec, frames: int, repeat_headers: bool = True) -> list[bytes]:
    """Return one Annex-B packet per frame."""
    encoder, params_key = _ENCODERS[codec]
    ctx = av.CodecContext.create(encoder, "w")
    ctx.width, ctx.height, ctx.pix_fmt = WIDTH, HEIGHT, "yuv420p"
    ctx.time_base = Fraction(1, FPS)
    ctx.framerate = Fraction(FPS, 1)
    params = f"bframes=0:keyint={GOP}:min-keyint={GOP}:scenecut=0"
    params += f":repeat-headers={1 if repeat_headers else 0}"
    if codec == RecordCodec.h265:
        params += ":log-level=none"
    ctx.options = {params_key: params}
    packets: list[bytes] = []
    for i in range(frames):
        img = np.zeros((HEIGHT, WIDTH, 3), np.uint8)
        img[:, (i * 8) % WIDTH:(i * 8) % WIDTH + 30] = 255
        frame = av.VideoFrame.from_ndarray(img, "rgb24").reformat(format="yuv420p")
        frame.pts = i
        packets += [bytes(p) for p in ctx.encode(frame)]
    packets += [bytes(p) for p in ctx.encode(None)]
    assert len(packets) == frames
    return packets


def _record(
    tmp_path: Path, codec: RecordCodec, packets: list[bytes], first: int = 0,
) -> Path:
    rec = VideoRecorder("camtest", fps=FPS, output_dir=tmp_path, codec=codec)
    path = rec.start()
    for i, data in enumerate(packets[first:], start=first):
        info = inspect_packet(data, codec)
        rec.feed_encoded(
            data, codec=codec, is_keyframe=info.is_keyframe,
            capture_ts_s=100.0 + i / FPS, seq_num=i,
        )
    rec.stop()
    return path


def _is_empty(path: Path) -> bool:
    return not path.exists() or path.stat().st_size == 0


def _read_back(path: Path) -> tuple[int, int, av.VideoStream]:
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        keyframes = sum(1 for p in container.demux(stream) if p.size and p.is_keyframe)
        container.seek(0)
        decoded = sum(1 for _ in container.decode(stream))
        return decoded, keyframes, stream


@pytest.mark.parametrize("codec", [RecordCodec.h265, RecordCodec.h264])
def test_inspect_packet_finds_keyframes_and_headers(codec: RecordCodec) -> None:
    packets = _encode(codec, GOP * 2)
    infos = [inspect_packet(p, codec) for p in packets]
    assert [i.is_keyframe for i in infos] == [n % GOP == 0 for n in range(GOP * 2)]
    assert all(i.has_vcl for i in infos)
    assert infos[0].param_sets and infos[GOP].param_sets
    assert not infos[1].param_sets
    # The extracted headers alone are a header-only packet.
    head = inspect_packet(infos[0].param_sets, codec)
    assert not head.has_vcl and head.param_sets == infos[0].param_sets


@pytest.mark.parametrize("codec", [RecordCodec.h265, RecordCodec.h264])
def test_recording_is_playable(tmp_path: Path, codec: RecordCodec) -> None:
    packets = _encode(codec, GOP * 3)
    decoded, keyframes, stream = _read_back(_record(tmp_path, codec, packets))
    assert decoded == GOP * 3
    assert keyframes == 3
    assert (stream.codec_context.width, stream.codec_context.height) == (WIDTH, HEIGHT)
    assert stream.codec_context.name == ("hevc" if codec == RecordCodec.h265 else "h264")
    assert float(stream.duration * stream.time_base) == pytest.approx(1.0, abs=0.05)


def test_recording_started_mid_gop_begins_at_next_keyframe(tmp_path: Path) -> None:
    packets = _encode(RecordCodec.h265, GOP * 3)
    decoded, keyframes, _ = _read_back(
        _record(tmp_path, RecordCodec.h265, packets, first=3)
    )
    # Packets 3..9 depend on a keyframe the recording never saw.
    assert decoded == GOP * 2
    assert keyframes == 2


def _strip_h265_headers(data: bytes) -> bytes:
    """Drop everything before the first slice NAL (VPS/SPS/PPS/SEI)."""
    pos = data.find(b"\x00\x00\x01")
    while pos >= 0:
        if (data[pos + 3] >> 1) & 0x3F < 32:
            return b"\x00\x00\x00\x01" + data[pos + 3:]
        pos = data.find(b"\x00\x00\x01", pos + 3)
    raise AssertionError("no slice NAL found")


def test_cached_headers_make_late_recording_decodable(tmp_path: Path) -> None:
    """Encoder sends VPS/SPS/PPS once; the worker re-attaches its cached copy."""
    codec = RecordCodec.h265
    packets = _encode(codec, GOP * 3)
    cached = inspect_packet(packets[0], codec).param_sets
    # Simulate an encoder that only sends headers with the very first frame.
    bare = [packets[0]] + [
        _strip_h265_headers(p) if i % GOP == 0 else p
        for i, p in enumerate(packets[1:], start=1)
    ]
    info = inspect_packet(bare[GOP], codec)
    assert info.is_keyframe and not info.param_sets

    # Without the headers a recording that starts late stays empty ...
    assert _is_empty(_record(tmp_path / "bare", codec, bare, first=GOP))

    # ... re-attaching the cached copy (CameraWorker._process_video) fixes it.
    late = list(bare)
    late[GOP] = cached + late[GOP]
    decoded, _, _ = _read_back(_record(tmp_path / "fixed", codec, late, first=GOP))
    assert decoded == GOP * 2


def test_recorder_ignores_the_other_stream(tmp_path: Path) -> None:
    packets = _encode(RecordCodec.h265, GOP)
    rec = VideoRecorder(
        "camtest", fps=FPS, output_dir=tmp_path, codec=RecordCodec.h265,
    )
    path = rec.start()
    rec.feed(b"\xff\xd8 not for this recording \xff\xd9")
    rec.feed_encoded(packets[0], codec=RecordCodec.h264, is_keyframe=True)
    for i, data in enumerate(packets):
        rec.feed_encoded(
            data, codec=RecordCodec.h265,
            is_keyframe=inspect_packet(data, RecordCodec.h265).is_keyframe,
            capture_ts_s=i / FPS, seq_num=i,
        )
    rec.stop()
    assert _read_back(path)[0] == GOP


def test_file_headers_come_from_the_camera_stream(tmp_path: Path) -> None:
    """The MP4 must describe the recorded stream, not a host-side encoder."""
    codec = RecordCodec.h265
    packets = _encode(codec, GOP)
    path = _record(tmp_path, codec, packets)
    with av.open(str(path)) as container:
        ctx = container.streams.video[0].codec_context
        # x265's own global header is ~2.4 kB (it embeds its settings as SEI);
        # the bare VPS/SPS/PPS wrapped into an hvcC box are ~100 bytes.
        assert 0 < len(ctx.extradata) < 300
        assert ctx.codec_tag == "hvc1"


def test_recording_without_keyframe_leaves_no_broken_stream(tmp_path: Path) -> None:
    packets = _encode(RecordCodec.h265, GOP)
    path = _record(tmp_path, RecordCodec.h265, packets, first=1)  # no keyframe
    assert _is_empty(path)


class _FakeDeviceInfo:
    def getDeviceId(self) -> str:
        return "FAKE0000"


class _FakePacket:
    def __init__(self, data: bytes, seq: int) -> None:
        self._data, self._seq = data, seq

    def getData(self) -> bytes:
        return self._data

    def getTimestampDevice(self) -> timedelta:
        return timedelta(seconds=50 + self._seq / FPS)

    def getSequenceNum(self) -> int:
        return self._seq


class _FakeQueue:
    def __init__(self, packets: list[_FakePacket]) -> None:
        self._packets = packets

    def tryGet(self) -> _FakePacket | None:
        return self._packets.pop(0) if self._packets else None


def test_worker_routes_camera_packets_into_a_playable_file(tmp_path: Path) -> None:
    """CameraWorker._process_video → RecordingWorker, headers sent only once."""
    codec = RecordCodec.h265
    packets = _encode(codec, GOP * 3)
    stream = [packets[0]] + [
        _strip_h265_headers(p) if i % GOP == 0 else p
        for i, p in enumerate(packets[1:], start=1)
    ]

    worker = CameraWorker(_FakeDeviceInfo())  # type: ignore[arg-type]
    worker.stop = worker.start = lambda: None  # type: ignore[method-assign]
    worker.update_stream_settings(StreamSettingsRequest(record_codec=codec))
    rest = _FakeQueue([_FakePacket(d, i) for i, d in enumerate(stream)])

    # First 4 packets arrive before the recording starts.
    worker._video_queue = _FakeQueue(rest._packets[:4])  # type: ignore[assignment]
    del rest._packets[:4]
    worker._process_video()
    assert worker._video_param_sets  # cached while idle

    rec = RecordingWorker("camtest")
    path = rec.start(RecordingMode.video, output_dir=tmp_path, fps=FPS, codec=codec)
    worker.recording_worker = rec
    worker._recording = True
    worker._video_queue = rest
    while rest._packets:
        worker._process_video()
    rec.stop()

    decoded, keyframes, _ = _read_back(path)
    assert decoded == GOP * 2  # from the first keyframe after start
    assert keyframes == 2


def test_preview_is_reduced_only_for_h26x() -> None:
    assert preview_format("4k", 30, RecordCodec.mjpeg) == ("4k", 30)
    assert preview_format("4k", 30, RecordCodec.h265) == ("720p", 15)
    # Never upscale the preview above the recording resolution.
    assert preview_format("480p", 10, RecordCodec.h265) == ("480p", 10)


def test_bandwidth_estimate_uses_bitrate_plus_preview() -> None:
    mjpeg = estimate_stream_bps("4k", 85, 30)
    h265 = estimate_stream_bps("4k", 85, 30, record_codec="h265")
    preview = estimate_stream_bps("720p", 85, 15)
    assert h265 == pytest.approx(default_bitrate_kbps("4k", 30) * 1000 + preview)
    assert h265 < mjpeg / 5
    explicit = estimate_stream_bps(
        "4k", 85, 30, record_codec="h265", record_bitrate_kbps=20_000,
    )
    assert explicit == pytest.approx(20_000_000 + preview)
    # Two cameras at 4K/30 only fit with H.265.
    assert check_feasibility("4k", 85, 30, 4).feasible is False
    est = check_feasibility("4k", 85, 30, 4, record_codec="h265")
    assert est.feasible is True
    assert est.record_bitrate_kbps == default_bitrate_kbps("4k", 30)

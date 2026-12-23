"""Previews of real recorder files: playable format, timing, colours, robustness."""

from __future__ import annotations

from pathlib import Path

import av
import cv2
import numpy as np
import pytest

from backend.recording import VideoRecorder
from backend.showcase.config import PreviewConfig
from backend.showcase.preview import make_preview


def _record(tmp_path: Path, fps: int, seconds: float, size: tuple[int, int]) -> Path:
    """Left half white, right half black, written by the recorder of the camera app."""
    image = np.zeros((size[1], size[0], 3), np.uint8)
    image[:, : size[0] // 2] = 255
    jpeg = cv2.imencode(".jpg", image)[1].tobytes()
    rec = VideoRecorder("cam1", fps=fps, output_dir=tmp_path)
    path = rec.start()
    for i in range(round(fps * seconds)):
        rec.feed(jpeg, capture_ts_s=50 + i / fps, seq_num=i)
    rec.stop()
    return path


def _probe(path: Path) -> tuple[str, int, int, list[float], np.ndarray]:
    with av.open(str(path)) as f:
        stream = f.streams.video[0]
        frames = list(f.decode(video=0))
        return (
            stream.codec_context.name, stream.width, stream.height,
            [fr.time for fr in frames], frames[0].to_ndarray(format="rgb24"),
        )


def test_browser_playable_and_same_duration(tmp_path: Path) -> None:
    source = _record(tmp_path, fps=59, seconds=1.5, size=(1920, 1080))
    target = tmp_path / "cache" / "p.mp4"
    make_preview(source, target, PreviewConfig(width=1280, max_fps=30))

    codec, width, height, times, picture = _probe(target)
    assert (codec, width, height) == ("h264", 1280, 720)
    assert times[0] == 0 and times[-1] == pytest.approx(1.5, abs=0.05)
    assert len(times) == pytest.approx(45, abs=2)  # every second frame of 59 fps
    assert picture[360, 100].min() > 250 and picture[360, 1200].max() < 5
    data = target.read_bytes()
    assert data.find(b"moov") < data.find(b"mdat")  # starts before it is fully loaded
    assert [p.name for p in target.parent.iterdir()] == ["p.mp4"]


def test_4k_is_thinned_out_to_save_cpu(tmp_path: Path) -> None:
    source = _record(tmp_path, fps=29, seconds=1.0, size=(3840, 2160))
    target = tmp_path / "p.mp4"
    make_preview(source, target, PreviewConfig())
    codec, width, height, times, _ = _probe(target)
    assert (width, height) == (1280, 720)
    assert len(times) == pytest.approx(15, abs=1)


def test_small_recordings_are_not_enlarged(tmp_path: Path) -> None:
    source = _record(tmp_path, fps=20, seconds=0.5, size=(640, 480))
    target = tmp_path / "p.mp4"
    make_preview(source, target, PreviewConfig())
    assert _probe(target)[1:3] == (640, 480)


def test_unfinished_file_fails_and_leaves_nothing(tmp_path: Path) -> None:
    source = _record(tmp_path, fps=20, seconds=0.5, size=(640, 480))
    cut = tmp_path / "cut.mp4"
    cut.write_bytes(source.read_bytes()[:-2000])  # the index at the end is missing
    with pytest.raises(av.error.FFmpegError):
        make_preview(cut, tmp_path / "cache" / "p.mp4", PreviewConfig())
    assert list((tmp_path / "cache").iterdir()) == []

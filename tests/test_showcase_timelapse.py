"""Time-lapse: choice of the clips, stills that outlive their videos, alignment, video."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import av
import cv2
import numpy as np
import pytest

from backend.recording import VideoRecorder
from backend.showcase import timelapse
from backend.showcase.clips import Clip, ClipAnalysis, Crack, Recorded
from backend.showcase.config import PreviewConfig
from backend.showcase.timelapse import (
    TimelapseMaker, choose, make_still, render, still_folder, still_name,
)

START = datetime(2026, 5, 4, 8, 0, tzinfo=timezone.utc)
CFG = PreviewConfig(width=640)
CRACK = ClipAnalysis(cracks=[Crack(length_mm=4.0, path=[(0.2, 0.5), (0.4, 0.5)])])


def _recorded(
    i: int, root: Path = Path("P02"), *, cycles: int | None = -1, video: bool = True,
    analysis: ClipAnalysis | None = None,
) -> Recorded:
    clip = Clip(
        video=root / "cam1" / f"clip_{i:05d}.mp4", cam_id="cam1", position_id="front_top",
        recorded_at=START + timedelta(minutes=5 * i),
        load_cycles=1000 * i if cycles == -1 else cycles,
    )
    return Recorded(clip, analysis, video)


def _picture() -> np.ndarray:
    """A surface with enough marks to recognise it again."""
    noise = np.random.default_rng(5).normal(0, 1, (480, 640)).astype(np.float32)
    return np.clip(90 + 200 * cv2.GaussianBlur(noise, (0, 0), 2), 0, 200).astype(np.uint8)


def _record(path: Path, pictures: list[np.ndarray]) -> None:
    recorder = VideoRecorder(
        path.parent.name, fps=20, output_dir=path.parent.parent, filename_override=path.name
    )
    recorder.start()
    for i, picture in enumerate(pictures):
        recorder.feed(cv2.imencode(".jpg", picture)[1].tobytes(), capture_ts_s=i / 20, seq_num=i)
    recorder.stop()


# ---------------------- choice ----------------------

def test_few_clips_are_all_used() -> None:
    history = [_recorded(i) for i in range(30)]
    assert choose(history, set(), limit=100) == history


def test_a_long_test_keeps_even_steps_although_its_videos_are_deleted() -> None:
    """Only the 20 newest videos exist at any time, like on a rig with a full disk."""
    stills: set[str] = set()
    for n in range(20, 2000, 20):
        history = [_recorded(i, video=i >= n - 20) for i in range(n)]
        chosen = choose(history, stills, limit=64)
        assert all(r.has_video or still_name(r) in stills for r in chosen)
        stills |= {still_name(r) for r in chosen}
        steps = np.diff([r.clip.load_cycles for r in chosen])
        assert len(chosen) <= 64 and steps.max() <= 2 * steps.mean()
        assert n < 128 or len(chosen) > 30
        assert chosen[0] == history[0]


def test_a_standing_machine_takes_no_time() -> None:
    history = [_recorded(i) for i in range(40)]
    history += [_recorded(i, cycles=39_000) for i in range(40, 500)]
    assert len(choose(history, set(), limit=100)) == 40


def test_without_a_counter_the_time_decides() -> None:
    history = [_recorded(i, cycles=None) for i in range(300)]
    chosen = choose(history, set(), limit=100)
    assert 50 < len(chosen) <= 100 and chosen[0] == history[0]


def test_analysed_clips_come_first() -> None:
    history = [_recorded(i, analysis=CRACK if i % 4 == 3 else None) for i in range(256)]
    assert all(r.analysis for r in choose(history, set(), limit=64))


# ---------------------- stills ----------------------

def test_still_shows_the_moment_of_the_brightest_crack(tmp_path: Path) -> None:
    source = tmp_path / "cam1" / "clip.mp4"
    pictures = []
    for i in range(60):
        picture = _picture()
        picture[200:206, 100:400] = round(150 + 100 * np.sin(2 * np.pi * i / 20))
        pictures.append(picture)
    _record(source, pictures)
    target = tmp_path / "stills" / "Prüfung.jpg"
    make_still(source, target, width=320)
    picture = timelapse._read(target)
    assert picture.shape == (240, 320, 3)
    assert picture[101, 60:190].mean() > 200  # goes up and down between 50 and 250 in the clip


def test_no_still_of_a_damaged_clip(tmp_path: Path) -> None:
    source = tmp_path / "cam1" / "clip.mp4"
    _record(source, [_picture()] * 5)
    source.write_bytes(source.read_bytes()[:-300])
    with pytest.raises(av.error.FFmpegError):
        make_still(source, tmp_path / "s.jpg", width=320)
    assert not (tmp_path / "s.jpg").exists()


# ---------------------- alignment and video ----------------------

def _write_stills(folder: Path, moves: list[tuple[float, float]]) -> list[Path]:
    folder.mkdir()
    paths = []
    for i, (dx, dy) in enumerate(moves):
        move = np.float32([[1, 0, dx], [0, 1, dy]])
        picture = cv2.warpAffine(_picture(), move, (640, 480), borderMode=cv2.BORDER_REFLECT)
        paths.append(folder / f"{i}.jpg")
        paths[-1].write_bytes(cv2.imencode(".jpg", picture)[1].tobytes())
    return paths


def test_positioning_errors_are_removed(tmp_path: Path) -> None:
    moves = [(9.0, -7.0), (-12.0, 4.0), (0.0, 9.0), (0.0, 0.0)]
    stills = _write_stills(tmp_path / "stills", moves)
    lamp_off = np.random.default_rng(1).integers(0, 6, (480, 640), np.uint8)
    stills[2].write_bytes(cv2.imencode(".jpg", lamp_off)[1].tobytes())

    shifts = render(stills, tmp_path / "t.mp4", seconds=2, cfg=CFG) * [640, 480]
    assert shifts[[0, 1, 3]] == pytest.approx(-np.array(moves)[[0, 1, 3]], abs=1)
    assert tuple(shifts[2]) == (0, 0)
    with av.open(str(tmp_path / "t.mp4")) as video:
        assert video.streams.video[0].codec_context.name == "h264"
        frames = [(f.time, f.to_ndarray(format="gray")) for f in video.decode(video=0)]
    assert [t for t, _ in frames] == [0, 0.5, 1, 1.5]
    middle = np.s_[20:-20, 20:-20]
    assert np.abs(frames[1][1][middle].astype(float) - frames[3][1][middle]).mean() < 5


# ---------------------- keeping it up to date ----------------------

@pytest.fixture
def maker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TimelapseMaker:
    monkeypatch.setattr(timelapse, "MIN_FRAMES", 4)
    return _new_maker(tmp_path)


def _new_maker(tmp_path: Path) -> TimelapseMaker:
    return TimelapseMaker(tmp_path / "stills", tmp_path / "previews", 12, CFG)


def _clips(tmp_path: Path, n: int, analysis: ClipAnalysis | None = CRACK) -> list[Recorded]:
    history = [_recorded(i, tmp_path / "P02", analysis=analysis) for i in range(n)]
    for r in history:
        if not r.clip.video.exists():
            _record(r.clip.video, [_picture()])
    return history


def _finish(maker: TimelapseMaker, history: list[Recorded]) -> None:
    for _ in range(2):  # passes of the display
        while maker.step(history):
            pass


def test_from_clips_to_the_finished_time_lapse(tmp_path: Path, maker: TimelapseMaker) -> None:
    _finish(maker, _clips(tmp_path, 3))
    assert maker.current is None  # too few

    history = _clips(tmp_path, 10)
    _finish(maker, history)
    assert maker.current is not None
    data = json.loads(maker.current.data.read_text())
    assert data["seconds"] == 2  # 10 frames at the lowest frame rate
    assert [f["load_cycles"] for f in data["frames"]] == [1000 * i for i in range(10)]
    assert data["frames"][3]["length_mm"] == 4 and len(data["frames"][3]["cracks"]) == 1

    before = maker.current
    _finish(maker, list(history))
    assert maker.current is before  # nothing new
    after_restart = _new_maker(tmp_path)
    written = before.video.stat().st_ino
    _finish(after_restart, history)
    assert after_restart.current == before and before.video.stat().st_ino == written


def test_deleted_videos_stay_in_the_time_lapse(tmp_path: Path, maker: TimelapseMaker) -> None:
    history = _clips(tmp_path, 6)
    _finish(maker, history)
    for r in history:
        r.clip.video.unlink()
    more = [_recorded(i, tmp_path / "P02", analysis=CRACK, video=False) for i in range(6)]
    more += _clips(tmp_path, 12)[6:]
    _finish(maker, more)
    assert maker.current is not None
    assert len(json.loads(maker.current.data.read_text())["frames"]) == 12


def test_a_single_new_clip_does_not_start_a_new_video(
    tmp_path: Path, maker: TimelapseMaker
) -> None:
    _finish(maker, _clips(tmp_path, 20))
    before = maker.current
    _finish(maker, _clips(tmp_path, 21))
    assert maker.current is before
    _finish(maker, _clips(tmp_path, 22))
    assert maker.current is not before


def test_nothing_to_show_as_long_as_there_is_no_crack(
    tmp_path: Path, maker: TimelapseMaker
) -> None:
    history = _clips(tmp_path, 6, analysis=ClipAnalysis(cracks=[]))
    _finish(maker, history)
    assert maker.current is None and len(list((tmp_path / "stills").iterdir())) == 6
    _finish(maker, [*history[:-1], _recorded(5, tmp_path / "P02", analysis=CRACK)])
    assert maker.current is not None


def test_a_damaged_clip_is_left_out(tmp_path: Path, maker: TimelapseMaker) -> None:
    history = _clips(tmp_path, 6)
    history[2].clip.video.write_bytes(b"broken")
    for _ in range(timelapse._MAX_ATTEMPTS + 1):
        _finish(maker, history)
    assert maker.current is not None
    assert len(json.loads(maker.current.data.read_text())["frames"]) == 5


def test_specimens_do_not_share_their_stills(tmp_path: Path) -> None:
    folders = {still_folder(tmp_path, Path(p)) for p in ("a/P01", "b/P01", "a/P02")}
    assert len(folders) == 3
